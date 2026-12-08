"""Server-authoritative garment background removal and cutout engine for TryOn Fitz.

Dual-regime segmentation with edge-snapping Guided Filter alpha matting:
1. Uniform / off-white studio backdrops:
   Edge-guarded LAB border flood-fill (prevents GMM models from eating white garments).
2. Textured / real-world backdrops (hardwood floors, rooms, rugs):
   8-patch border-prior OpenCV GrabCut with connected-component filtering (preserves pairs).
3. Color-aware hole filling (fills fabric highlights, never fills wood floor between jean legs).
4. Guided-filter boundary matting + foreground color decontamination (zero bright edge halos
   against pure #000000 dark canvas).
5. Pure-Pillow fallback when OpenCV is unavailable.
"""

import io
from collections import deque

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

MAX_DECODE_PIXELS = 25_000_000
MAX_PROCESS_SIDE = 820
MAX_OUTPUT_BYTES = 5 * 1024 * 1024


def validate_and_decode_image(raw_bytes):
    """Safely validate actual magic bytes and decode via Pillow (honoring EXIF)."""
    if not raw_bytes or len(raw_bytes) > MAX_OUTPUT_BYTES:
        raise ValueError("Images must be non-empty and under 5 MB")

    if raw_bytes.startswith(b"\xff\xd8\xff"):
        detected_mime = "image/jpeg"
    elif raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        detected_mime = "image/png"
    elif len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        detected_mime = "image/webp"
    else:
        raise ValueError("Images must be valid JPEG, PNG, or WebP files")

    if Image is None:
        return raw_bytes, detected_mime, None

    try:
        Image.MAX_IMAGE_PIXELS = MAX_DECODE_PIXELS
        img = Image.open(io.BytesIO(raw_bytes))
        img.verify()
        img = Image.open(io.BytesIO(raw_bytes))
        img = ImageOps.exif_transpose(img)
    except Exception:
        raise ValueError("Corrupt or unsupported image file")

    w, h = img.size
    if w < 16 or h < 16:
        raise ValueError("Image dimensions are too small (minimum 16x16)")
    return raw_bytes, detected_mime, img


def _crop_to_alpha(rgba_img, pad_ratio=0.018):
    alpha = rgba_img.getchannel("A")
    # Crop tightly to pixels with meaningful opacity (ignoring whisper-faint alpha noise <= 16)
    hard = alpha.point(lambda a: 255 if a > 16 else 0)
    bbox = hard.getbbox() or alpha.getbbox()
    if not bbox:
        return rgba_img
    x0, y0, x1, y1 = bbox
    w, h = rgba_img.size
    if (x1 - x0) < 12 or (y1 - y0) < 12:
        return rgba_img
    pad = max(3, int(max(x1 - x0, y1 - y0) * pad_ratio))
    return rgba_img.crop((max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)))


def _encode_png(rgba_img):
    out = io.BytesIO()
    rgba_img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _guided_filter_gray(guide_01, src_01, radius=4, eps=1.5e-3):
    """Fast He-Sun-Tang Guided Filter in pure OpenCV boxFilters — snaps alpha to color edges."""
    k = (2 * radius + 1, 2 * radius + 1)
    mean_i = cv2.boxFilter(guide_01, cv2.CV_32F, k)
    mean_p = cv2.boxFilter(src_01, cv2.CV_32F, k)
    corr_i = cv2.boxFilter(guide_01 * guide_01, cv2.CV_32F, k)
    corr_ip = cv2.boxFilter(guide_01 * src_01, cv2.CV_32F, k)
    var_i = np.maximum(0.0, corr_i - mean_i * mean_i)
    cov_ip = corr_ip - mean_i * mean_p
    a = cov_ip / (var_i + eps)
    b = mean_p - a * mean_i
    mean_a = cv2.boxFilter(a, cv2.CV_32F, k)
    mean_b = cv2.boxFilter(b, cv2.CV_32F, k)
    return np.clip(mean_a * guide_01 + mean_b, 0.0, 1.0)


def _decontaminate_edge_rgb(img_rgb, alpha_u8, core_mask):
    """Pull true opaque interior garment colors 3px outward into semi-transparent boundary pixels.

    Eliminates white/wood/tan background color bleed halos when rendering dark garments on #000.
    """
    edge_band = (alpha_u8 > 6) & (alpha_u8 < 248) & (~core_mask)
    if not np.any(edge_band):
        return img_rgb

    # Build a foreground-only RGB image and push interior colors outward via normalized box diffusion
    w_core = core_mask.astype(np.float32)
    fg_rgb = img_rgb.astype(np.float32) * w_core[:, :, None]
    k = (7, 7)
    num = cv2.boxFilter(fg_rgb, cv2.CV_32F, k, normalize=False)
    den = cv2.boxFilter(w_core, cv2.CV_32F, k, normalize=False)
    valid = den > 0.5
    pulled = np.where(valid[:, :, None], num / np.maximum(den[:, :, None], 1e-4), img_rgb.astype(np.float32))

    # Blend edge pixels toward interior color proportional to how semi-transparent they are
    out = img_rgb.astype(np.float32)
    a_frac = alpha_u8.astype(np.float32) / 255.0
    replace_w = np.clip((1.0 - a_frac) * 1.15, 0.0, 0.92)
    mask_apply = edge_band & valid
    out[mask_apply] = (
        out[mask_apply] * (1.0 - replace_w[mask_apply, None])
        + pulled[mask_apply] * replace_w[mask_apply, None]
    )
    return np.clip(out, 0, 255).astype(np.uint8)


def _finalize_mask(img_rgb, fg_bin, processor_name, lab=None, bg_medians=None):
    nh, nw = fg_bin.shape[:2]
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(fg_bin, connectivity=8)
    if num_labels <= 1:
        return None

    areas = stats[1:, cv2.CC_STAT_AREA]
    max_area = int(areas.max())
    if max_area < int(nw * nh * 0.025):
        return None

    clean = np.zeros_like(fg_bin)
    cx_mid, cy_mid = nw / 2.0, nh / 2.0
    for idx in range(1, num_labels):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if area == max_area:
            clean[labels == idx] = 255
        elif area >= max_area * 0.14:
            cx, cy = centroids[idx]
            if abs(cx - cx_mid) < nw * 0.44 and abs(cy - cy_mid) < nh * 0.44:
                clean[labels == idx] = 255

    # Gentle morphological cleanup: remove tiny 1-2px background specks without blunting corners
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    clean = cv2.morphologyEx(clean, cv2.MORPH_CLOSE, k_close)
    clean = cv2.morphologyEx(clean, cv2.MORPH_OPEN, k_open)

    # Prune thin background appendages attached to textured-backdrop GrabCut masks (e.g. a white
    # rug corner or carpet fuzz touching a sneaker outsole by a narrow neck). Only removes small
    # protrusions whose LAB color is markedly closer to the immediately exterior background than
    # to the adjacent garment interior, so genuine garment cuffs/corners stay intact.
    if processor_name == "opencv-grabcut" and lab is not None:
        k_neck = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31))
        opened = cv2.morphologyEx(clean, cv2.MORPH_OPEN, k_neck)
        protrusions = ((clean > 128) & (opened == 0)).astype(np.uint8)
        p_num, p_labels, p_stats, _ = cv2.connectedComponentsWithStats(protrusions, connectivity=8)
        k_adj = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (23, 23))
        for p_idx in range(1, p_num):
            p_area = int(p_stats[p_idx, cv2.CC_STAT_AREA])
            if p_area < 12 or p_area > int(max_area * 0.05):
                continue
            p_mask = p_labels == p_idx
            dil = cv2.dilate(p_mask.astype(np.uint8), k_adj, iterations=1) > 0
            adj_bg = dil & (clean < 128)
            adj_fg = dil & (opened > 128)
            if int(adj_bg.sum()) < 20 or int(adj_fg.sum()) < 20:
                continue
            p_med = np.median(lab[p_mask], axis=0)
            bg_med = np.median(lab[adj_bg], axis=0)
            fg_med = np.median(lab[adj_fg], axis=0)
            d_bg = float(np.linalg.norm(p_med - bg_med))
            if bg_medians:
                d_bg = min(d_bg, min(float(np.linalg.norm(p_med - bm)) for bm in bg_medians))
            d_fg = float(np.linalg.norm(p_med - fg_med))
            if d_bg < 26.0 and d_bg < d_fg * 0.45:
                clean[p_mask] = 0

    # Color-aware enclosed hole filling:
    # Fill tiny pinholes unconditionally, and only fill larger holes if their color is closer
    # to the surrounding garment ring than to the border background (prevents filling wood floor
    # trapped between jean legs or wall inside a clothes hanger loop!).
    inv = cv2.bitwise_not(clean)
    h_num, h_labels, h_stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    border_labels = (
        set(np.unique(h_labels[0, :]))
        | set(np.unique(h_labels[-1, :]))
        | set(np.unique(h_labels[:, 0]))
        | set(np.unique(h_labels[:, -1]))
    )
    pinhole_limit = max(60, int(max_area * 0.006))
    hole_limit = max(120, int(max_area * 0.42))
    k_ring = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))

    for h_idx in range(1, h_num):
        if h_idx in border_labels:
            continue
        h_area = int(h_stats[h_idx, cv2.CC_STAT_AREA])
        if h_area <= pinhole_limit:
            clean[h_labels == h_idx] = 255
        elif h_area <= hole_limit:
            if lab is not None and bg_medians:
                h_mask = h_labels == h_idx
                hole_med = np.median(lab[h_mask], axis=0)
                ring = (cv2.dilate(h_mask.astype(np.uint8), k_ring, iterations=1) > 0) & (clean > 128)
                d_bg = min(float(np.linalg.norm(hole_med - bm)) for bm in bg_medians)
                if np.any(ring):
                    fg_med = np.median(lab[ring], axis=0)
                    d_fg = float(np.linalg.norm(hole_med - fg_med))
                    # Only fill if interior looks genuinely closer to garment than to background
                    if d_fg < d_bg * 0.92:
                        clean[h_mask] = 255
                elif d_bg > 22.0:
                    clean[h_mask] = 255
            else:
                clean[h_labels == h_idx] = 255

    fg_ratio = float((clean > 128).mean())
    if fg_ratio < 0.04 or fg_ratio > 0.94:
        return None

    # Guided-filter edge-snapping alpha matte in a tight 4px boundary trimap band!
    k_core = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    k_outer = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    core_fg = cv2.erode(clean, k_core, iterations=1) > 200
    outer_bg = cv2.dilate(clean, k_outer, iterations=1) < 128

    gray_01 = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    src_01 = clean.astype(np.float32) / 255.0
    guided = _guided_filter_gray(gray_01, src_01, radius=4, eps=1.5e-3)
    # Sharpen gentle S-curve slightly so opaque fabric stays 100% solid and faint bg dust drops to 0
    guided = np.clip((guided - 0.14) / 0.72, 0.0, 1.0)
    alpha_f = np.where(core_fg, 1.0, np.where(outer_bg, 0.0, guided))
    alpha = np.clip(alpha_f * 255.0, 0, 255).astype(np.uint8)

    # Decontaminate boundary RGB so dark clothes on #000 never show light background fringe!
    decontam_rgb = _decontaminate_edge_rgb(img_rgb, alpha, core_fg)

    border_touch = float(
        np.concatenate([alpha[0, :], alpha[-1, :], alpha[:, 0], alpha[:, -1]]).mean() / 255.0
    )
    if 0.10 <= fg_ratio <= 0.85 and border_touch < 0.22:
        confidence = "high"
    elif 0.06 <= fg_ratio <= 0.90 and border_touch < 0.42:
        confidence = "medium"
    else:
        confidence = "low"

    rgba = Image.fromarray(np.dstack([decontam_rgb, alpha]), mode="RGBA")
    cropped = _crop_to_alpha(rgba)
    png_bytes = _encode_png(cropped)
    if len(png_bytes) > MAX_OUTPUT_BYTES:
        return None

    return {
        "data": png_bytes,
        "mime": "image/png",
        "cleaned": True,
        "processor": processor_name,
        "confidence": confidence,
        "fg_ratio": round(fg_ratio, 3),
        "width": cropped.width,
        "height": cropped.height,
    }


def _opencv_segment(pil_img, tolerance=40):
    w, h = pil_img.size
    scale = min(1.0, MAX_PROCESS_SIDE / max(w, h))
    nw = max(16, int(round(w * scale)))
    nh = max(16, int(round(h * scale)))

    rgb_img = pil_img.convert("RGB")
    if scale < 1.0:
        rgb_img = rgb_img.resize((nw, nh), Image.LANCZOS)

    img_rgb = np.array(rgb_img)
    img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    lab = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2LAB).astype(np.float32)

    # Sample 4 corners + dense perimeter patches (every ~20% along all 4 sides) so multi-tone
    # backdrops like striped rugs, patterned tiles, or side floor glare are all represented.
    ps = max(6, int(min(nw, nh) * 0.05))
    corners = np.concatenate(
        [
            lab[:ps, :ps].reshape(-1, 3),
            lab[:ps, nw - ps :].reshape(-1, 3),
            lab[nh - ps :, :ps].reshape(-1, 3),
            lab[nh - ps :, nw - ps :].reshape(-1, 3),
        ],
        axis=0,
    )
    corner_med = np.median(corners, axis=0)
    corner_std = float(np.mean(np.std(corners, axis=0)))
    chroma_std = float(np.mean(np.std(corners[:, 1:], axis=0)))

    patches = [
        lab[:ps, :ps],
        lab[:ps, nw - ps :],
        lab[nh - ps :, :ps],
        lab[nh - ps :, nw - ps :],
    ]
    for frac in (0.20, 0.35, 0.50, 0.65, 0.80):
        px = max(ps, min(nw - ps, int(nw * frac)))
        py = max(ps, min(nh - ps, int(nh * frac)))
        patches.append(lab[:ps, px - ps : px + ps])
        patches.append(lab[nh - ps :, px - ps : px + ps])
        patches.append(lab[py - ps : py + ps, :ps])
        patches.append(lab[py - ps : py + ps, nw - ps :])
    bg_medians = [np.median(p.reshape(-1, 3), axis=0) for p in patches if p.size > 0]

    # Multi-channel LAB gradient barrier (catches subtle white-on-offwhite edges better than gray Sobel)
    grad = np.sqrt(
        sum(
            cv2.Sobel(lab[:, :, c], cv2.CV_32F, 1, 0, ksize=3) ** 2
            + cv2.Sobel(lab[:, :, c], cv2.CV_32F, 0, 1, ksize=3) ** 2
            for c in range(3)
        )
    )

    tol_f = max(0.55, min(1.85, float(tolerance) / 40.0))

    # REGIME 1: Clean uniform studio backdrop (e.g. white-on-white e-commerce photos)
    if corner_std < 6.0 and chroma_std < 2.8:
        raw_dist = np.linalg.norm(lab - corner_med, axis=2)
        bg_tol = max(7.0, min(26.0, (11.5 if corner_std < 5.5 else 15.5) * tol_f))
        seam = grad > max(18.0, float(np.percentile(grad, 84)))
        bg_cand = ((raw_dist <= bg_tol) & (~seam)).astype(np.uint8)
        _, cc_labels = cv2.connectedComponents(bg_cand, connectivity=4)
        border_cc = (
            set(np.unique(cc_labels[0, :]))
            | set(np.unique(cc_labels[-1, :]))
            | set(np.unique(cc_labels[:, 0]))
            | set(np.unique(cc_labels[:, -1]))
        )
        border_cc.discard(0)
        bg_mask = np.isin(cc_labels, list(border_cc))
        bg_u8 = cv2.dilate(bg_mask.astype(np.uint8) * 255, np.ones((3, 3), np.uint8), iterations=1)
        fg_bin = np.where(bg_u8 > 0, 0, 255).astype(np.uint8)
        result = _finalize_mask(img_rgb, fg_bin, "opencv-studio-cutout", lab=lab, bg_medians=[corner_med])
        if result is not None and 0.12 <= result["fg_ratio"] <= 0.86:
            return result

    # REGIME 2: Textured / room / wooden-floor backdrop -> 8-patch border-prior GrabCut
    min_dist = np.full((nh, nw), 999.0, dtype=np.float32)
    for patch in patches:
        if patch.size == 0:
            continue
        flat = patch.reshape(-1, 3)
        med = np.median(flat, axis=0)
        mad = np.median(np.abs(flat - med), axis=0) * 1.4826 + 8.0
        d = np.linalg.norm((lab - med) / np.maximum(mad, 12.0), axis=2)
        min_dist = np.minimum(min_dist, d)

    edge_barrier = grad > np.percentile(grad, 82)
    bg_cand = ((min_dist < 1.35 * tol_f) & (~edge_barrier)).astype(np.uint8)
    _, cc_labels = cv2.connectedComponents(bg_cand, connectivity=4)
    border_cc = (
        set(np.unique(cc_labels[0, :]))
        | set(np.unique(cc_labels[-1, :]))
        | set(np.unique(cc_labels[:, 0]))
        | set(np.unique(cc_labels[:, -1]))
    )
    border_cc.discard(0)
    border_connected_bg = np.isin(cc_labels, list(border_cc))

    mask = np.full((nh, nw), cv2.GC_PR_FGD, dtype=np.uint8)
    bx, by = max(4, int(nw * 0.03)), max(4, int(nh * 0.03))
    mask[:by, :] = cv2.GC_BGD
    mask[nh - by :, :] = cv2.GC_BGD
    mask[:, :bx] = cv2.GC_BGD
    mask[:, nw - bx :] = cv2.GC_BGD
    mask[border_connected_bg & (mask != cv2.GC_BGD)] = cv2.GC_PR_BGD

    cx0, cx1 = int(nw * 0.28), int(nw * 0.72)
    cy0, cy1 = int(nh * 0.24), int(nh * 0.76)
    core = np.zeros((nh, nw), dtype=bool)
    core[cy0:cy1, cx0:cx1] = True
    mask[core & (~border_connected_bg) & (min_dist > 1.8)] = cv2.GC_FGD

    if not np.any((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)) or not np.any((mask == cv2.GC_BGD) | (mask == cv2.GC_PR_BGD)):
        return None

    bgd_model = np.zeros((1, 65), np.float64)
    fgd_model = np.zeros((1, 65), np.float64)
    try:
        cv2.setRNGSeed(42)
        cv2.grabCut(img_bgr, mask, None, bgd_model, fgd_model, 6, cv2.GC_INIT_WITH_MASK)
    except cv2.error:
        return None

    fg_bin = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 255, 0).astype(np.uint8)
    fg_bin[border_connected_bg & (min_dist < 0.78)] = 0
    return _finalize_mask(img_rgb, fg_bin, "opencv-grabcut", lab=lab, bg_medians=bg_medians)


def _pillow_flood_fallback(pil_img, tolerance=38):
    img = pil_img.convert("RGBA")
    w, h = img.size
    scale = min(1.0, MAX_PROCESS_SIDE / max(w, h))
    if scale < 1.0:
        img = img.resize((max(16, int(w * scale)), max(16, int(h * scale))), Image.LANCZOS)
        w, h = img.size

    pixels = img.load()
    corners = [pixels[0, 0], pixels[w - 1, 0], pixels[0, h - 1], pixels[w - 1, h - 1]]
    bg_r = sum(c[0] for c in corners) / 4.0
    bg_g = sum(c[1] for c in corners) / 4.0
    bg_b = sum(c[2] for c in corners) / 4.0

    spread = max(((c[0] - bg_r) ** 2 + (c[1] - bg_g) ** 2 + (c[2] - bg_b) ** 2) ** 0.5 for c in corners)
    if spread > max(tolerance * 1.4, 55):
        return None

    tol_sq = float(tolerance) ** 2
    soft_sq = float(tolerance + 18) ** 2
    visited = bytearray(w * h)
    q = deque()

    def seed(x, y):
        idx = y * w + x
        if visited[idx]:
            return
        r, g, b, _ = pixels[x, y]
        if (r - bg_r) ** 2 + (g - bg_g) ** 2 + (b - bg_b) ** 2 <= tol_sq:
            visited[idx] = 1
            q.append((x, y))

    for x in range(w):
        seed(x, 0)
        seed(x, h - 1)
    for y in range(h):
        seed(0, y)
        seed(w - 1, y)

    removed = 0
    while q:
        x, y = q.popleft()
        pixels[x, y] = (0, 0, 0, 0)
        removed += 1
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not visited[idx]:
                    r, g, b, a = pixels[nx, ny]
                    d_sq = (r - bg_r) ** 2 + (g - bg_g) ** 2 + (b - bg_b) ** 2
                    if d_sq <= tol_sq:
                        visited[idx] = 1
                        q.append((nx, ny))
                    elif d_sq <= soft_sq:
                        ratio = (d_sq - tol_sq) / max(1.0, soft_sq - tol_sq)
                        pixels[nx, ny] = (r, g, b, int(a * min(1.0, max(0.0, ratio))))

    fg_ratio = 1.0 - (removed / max(1, w * h))
    if removed == 0 or fg_ratio < 0.05 or fg_ratio > 0.94:
        return None

    cropped = _crop_to_alpha(img)
    png_bytes = _encode_png(cropped)
    if len(png_bytes) > MAX_OUTPUT_BYTES:
        return None
    return {
        "data": png_bytes,
        "mime": "image/png",
        "cleaned": True,
        "processor": "pillow-floodfill",
        "confidence": "medium",
        "fg_ratio": round(fg_ratio, 3),
        "width": cropped.width,
        "height": cropped.height,
    }


def extract_garment_cutout(raw_bytes, tolerance=40):
    """Return dict {data, mime, cleaned, processor, confidence, fg_ratio, width, height}."""
    validated_bytes, mime, pil_img = validate_and_decode_image(raw_bytes)
    if pil_img is None:
        return {
            "data": validated_bytes,
            "mime": mime,
            "cleaned": False,
            "processor": "passthrough",
            "confidence": "low",
            "fg_ratio": 1.0,
            "width": 0,
            "height": 0,
        }

    # Preserve images that already have transparent cutout backgrounds
    if pil_img.mode in ("RGBA", "LA") or "transparency" in pil_img.info:
        rgba = pil_img.convert("RGBA")
        w, h = rgba.size
        px = rgba.load()
        sample_pts = [
            (0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1),
            (w // 2, 0), (w // 2, h - 1), (0, h // 2), (w - 1, h // 2),
        ]
        trans = sum(1 for x, y in sample_pts if px[x, y][3] < 200)
        if trans >= 4:
            cropped = _crop_to_alpha(rgba)
            png_bytes = _encode_png(cropped)
            return {
                "data": png_bytes,
                "mime": "image/png",
                "cleaned": True,
                "processor": "already-transparent",
                "confidence": "high",
                "fg_ratio": 0.5,
                "width": cropped.width,
                "height": cropped.height,
            }

    if cv2 is not None and np is not None:
        result = _opencv_segment(pil_img, tolerance=tolerance)
        if result is not None:
            return result

    fallback = _pillow_flood_fallback(pil_img, tolerance=tolerance)
    if fallback is not None:
        return fallback

    return {
        "data": validated_bytes,
        "mime": mime,
        "cleaned": False,
        "processor": "unchanged",
        "confidence": "low",
        "fg_ratio": 1.0,
        "width": pil_img.width,
        "height": pil_img.height,
    }


def has_opencv():
    return cv2 is not None and np is not None
