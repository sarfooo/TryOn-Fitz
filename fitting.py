"""Anatomical 2D-to-mannequin garment warping and dual-foot shoe fitting engine.

Produces a 720x1240 (exact 2x of web/mannequin.svg's 360x620 viewBox) transparent
RGBA PNG layer registered 1:1 with the studio mannequin so:
- Outerwear & long-sleeve tops seat funnel/fold collars naturally around the neck
  and wrap sleeves down to tapered wrist cuffs so mannequin hands emerge cleanly.
- Short-sleeve tees follow a smooth rounded deltoid shoulder curve with crisp
  bicep cuffs and forearms hanging cleanly below.
- Bottoms (jeans/pants/shorts) tailor waist, hips, crotch fork, and each leg onto
  the mannequin's two legs, draping naturally over sneaker collars.
- Footwear isolates a clean single shoe (overlapping staggered pairs, vertical
  stacks, side-by-side pairs, or single-shoe photos) and seats a left shoe onto
  the left foot and a mirrored right shoe onto the right foot with ankle-in-collar
  depth shading and individual studio floor contact shadows.
"""

import io
import math
import re

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

try:
    from scipy.interpolate import RBFInterpolator
except ImportError:
    RBFInterpolator = None

CANVAS_W = 720
CANVAS_H = 1240
BODY_SCALES = {"S": 0.90, "M": 1.00, "L": 1.09}

# Sprint 03: mannequin body measurements (cm) -> per-zone scale factors relative to the size-M mannequin
MEASUREMENT_BASES = {"height": 175.0, "chest": 100.0, "waist": 82.0, "hip": 102.0}
MEASUREMENT_CLAMPS = {"height": (0.95, 1.06), "chest": (0.86, 1.18), "waist": (0.88, 1.18), "hip": (0.88, 1.16)}
SIZE_MEASUREMENT_PRESETS = {
    "S": {"height": 160.0, "chest": 88.0, "waist": 72.0, "hip": 92.0},
    "M": {"height": 175.0, "chest": 100.0, "waist": 82.0, "hip": 102.0},
    "L": {"height": 185.0, "chest": 110.0, "waist": 92.0, "hip": 112.0},
}


def measurement_factors(measurements=None):
    """Map custom body measurements to clamped scale factors (1.0 == size-M mannequin proportions)."""
    factors = {k: 1.0 for k in MEASUREMENT_BASES}
    if not isinstance(measurements, dict):
        return factors
    for key, base in MEASUREMENT_BASES.items():
        try:
            val = float(measurements.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if val <= 0:
            continue
        lo, hi = MEASUREMENT_CLAMPS[key]
        factors[key] = max(lo, min(hi, val / base))
    return factors


def effective_measurements(measurements, body_size="M"):
    """Explicit measurements override the S/M/L preset point by point."""
    preset = SIZE_MEASUREMENT_PRESETS.get(str(body_size or "M").strip().upper(), SIZE_MEASUREMENT_PRESETS["M"])
    merged = dict(preset)
    if isinstance(measurements, dict):
        for key in MEASUREMENT_BASES:
            if measurements.get(key) is not None:
                merged[key] = measurements[key]
    return merged


def _map_dst(pts, factors):
    """Resize the mannequin landmark grid from body measurements, exactly mirroring the web SVG:
    x scales around the centerline (360) with the chest factor above y=700 and the hip factor below,
    y scales around the floor baseline (1240) with the height factor (feet stay planted)."""
    hf = factors["height"]
    out = []
    for x, y in pts:
        zf = factors["chest"] if y <= 700.0 else factors["hip"]
        out.append((360.0 + (x - 360.0) * zf, 1240.0 - (1240.0 - y) * hf))
    return out


def _sx(x, scale_x):
    """Scale x coordinate horizontally around mannequin centerline x=360."""
    return 360.0 + (x - 360.0) * scale_x


def _add_rigid_torso_grid(src_pts, dst_pts, cx, torso_half, y_top, y_hem, s_x, s_y, y_dst_top, scale_x=1.0):
    """Pin a dense isotropic affine grid across the entire front torso & collar panel.

    Because every torso control point satisfies an exact uniform similarity transform
    (dx = 360 + s_x*(sx - cx), dy = y_dst_top + s_y*(sy - y_top) with s_y ~= s_x),
    Thin-Plate Spline bending energy inside the chest graphic, logos, collar, and
    center zipper is virtually zero — eliminating funhouse stretching and skewing
    while still allowing outer sleeves to align naturally with the mannequin's arms.
    """
    span_y = max(20.0, y_hem - y_top)
    for t in (0.02, 0.11, 0.22, 0.35, 0.49, 0.64, 0.79, 0.94):
        sy = y_top + t * span_y
        dy = y_dst_top + s_y * (sy - y_top)
        for fx in (-0.94, -0.63, -0.31, 0.0, 0.31, 0.63, 0.94):
            sx = cx + fx * torso_half
            dx = _sx(360.0 + s_x * (sx - cx), scale_x)
            src_pts.append((sx, sy))
            dst_pts.append((dx, dy))


def _rot(x, y, cx, cy, deg):
    """Rotate (x, y) clockwise by deg around (cx, cy) in y-down screen coordinates."""
    if abs(deg) < 1e-4:
        return x, y
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    dx, dy = x - cx, y - cy
    return cx + dx * c - dy * s, cy + dx * s + dy * c


def _arm_pt_left(x, y, deg, scale_x):
    """Transform an unrotated left-arm coordinate by shoulder rotation + S/M/L scaleX (matches SVG 1:1)."""
    rx, ry = _rot(x, y, 248.0, 288.0, deg)
    return _sx(rx, scale_x), ry


def _arm_pt_right(x, y, deg, scale_x):
    """Transform an unrotated right-arm coordinate symmetrically by -deg + S/M/L scaleX."""
    rx, ry = _rot(x, y, 472.0, 288.0, -deg)
    return _sx(rx, scale_x), ry


def _encode_png(rgba_array):
    buf = io.BytesIO()
    Image.fromarray(rgba_array, "RGBA").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _tight_rgba(cutout_bytes):
    img = Image.open(io.BytesIO(cutout_bytes)).convert("RGBA")
    arr = np.array(img)
    ys, xs = np.where(arr[:, :, 3] > 24)
    if len(xs) == 0 or len(ys) == 0:
        return arr
    pad = 4
    y0 = max(0, int(ys.min()) - pad)
    y1 = min(arr.shape[0], int(ys.max()) + pad + 1)
    x0 = max(0, int(xs.min()) - pad)
    x1 = min(arr.shape[1], int(xs.max()) + pad + 1)
    return arr[y0:y1, x0:x1].copy()


def _trim_top_hanger(src_rgba):
    """Trim narrow clothes-hanger hooks sticking up from the top center of flat-lay photos."""
    h, w = src_rgba.shape[:2]
    mask = (src_rgba[:, :, 3] > 80).astype(np.uint8)
    widths = np.zeros(h, dtype=np.float32)
    for y in range(min(h, int(0.22 * h))):
        xs = np.where(mask[y] > 0)[0]
        if len(xs) >= 2:
            widths[y] = float(xs[-1] - xs[0])
    # A hanger hook starts narrow (< 12% of width) for at least 3% of height before the garment collar begins
    hook_end = 0
    for y in range(min(h, int(0.16 * h))):
        if widths[y] <= 0.12 * w:
            hook_end = y + 1
        else:
            break
    if hook_end >= max(6, int(0.03 * h)):
        # Verify there is a wider garment right beneath
        below_w = float(widths[min(h - 1, hook_end + int(0.04 * h))])
        if below_w > 0.24 * w:
            trimmed = src_rgba[hook_end:, :, :].copy()
            ys, xs = np.where(trimmed[:, :, 3] > 24)
            if len(xs) > 10 and len(ys) > 10:
                return trimmed[ys.min():ys.max() + 1, xs.min():xs.max() + 1].copy()
    return src_rgba


def _row_bounds(mask, y_frac, band=4):
    """Return (x_left, x_right) of mask around fractional row y_frac."""
    h, w = mask.shape
    yc = max(0, min(h - 1, int(round(y_frac * (h - 1)))))
    y0 = max(0, yc - band)
    y1 = min(h, yc + band + 1)
    proj = mask[y0:y1, :].max(axis=0)
    xs = np.where(proj > 0)[0]
    if len(xs) < 2:
        return 0.0, float(w - 1)
    return float(xs[0]), float(xs[-1])


def _row_runs(mask, y, min_len=4):
    xs = np.where(mask[y] > 0)[0]
    if len(xs) < min_len:
        return []
    splits = np.where(np.diff(xs) > 3)[0] + 1
    return [(int(r[0]), int(r[-1])) for r in np.split(xs, splits) if len(r) >= min_len]


def _hull_mask(dst_pts, out_w, out_h, grace=10):
    """Convex hull of the destination control points, dilated by `grace` px.

    TPS/RBF inverse mapping extrapolates wildly outside the hull of its control
    points, which produced giant 'bat-wing' sleeves reaching the canvas edges.
    Clamping the warped layer to the hull (+grace) keeps the garment inside its
    intended body zone for every garment shape.
    """
    pts = np.asarray(dst_pts, dtype=np.float32).reshape(-1, 1, 2)
    if len(pts) < 3:
        return np.ones((out_h, out_w), dtype=bool)
    hull = cv2.convexHull(pts)
    mask = np.zeros((out_h, out_w), dtype=np.uint8)
    cv2.fillPoly(mask, [hull.reshape(-1, 2).astype(np.int32)], 255)
    if grace > 0:
        mask = cv2.dilate(mask, np.ones((2 * int(grace) + 1, 2 * int(grace) + 1), np.uint8))
    return mask > 0


def _tps_warp_rgba(src_rgba, src_pts, dst_pts, out_w=CANVAS_W, out_h=CANVAS_H, smoothing=16.0):
    """Warp src_rgba onto (out_w, out_h) via Thin-Plate Spline inverse mapping."""
    src_pts = np.asarray(src_pts, dtype=np.float64)
    dst_pts = np.asarray(dst_pts, dtype=np.float64)

    keep = []
    for i in range(len(dst_pts)):
        if all(np.hypot(dst_pts[i, 0] - dst_pts[j, 0], dst_pts[i, 1] - dst_pts[j, 1]) > 3.5 for j in keep):
            keep.append(i)
    src_pts = src_pts[keep]
    dst_pts = dst_pts[keep]
    hull = _hull_mask(dst_pts, out_w, out_h)

    if RBFInterpolator is None or len(src_pts) < 4:
        x0, y0 = dst_pts.min(axis=0)
        x1, y1 = dst_pts.max(axis=0)
        tw = max(8, int(round(x1 - x0)))
        th = max(8, int(round(y1 - y0)))
        resized = cv2.resize(src_rgba, (tw, th), interpolation=cv2.INTER_AREA)
        out = np.zeros((out_h, out_w, 4), dtype=np.uint8)
        ox, oy = max(0, int(round(x0))), max(0, int(round(y0)))
        ew, eh = min(out_w - ox, tw), min(out_h - oy, th)
        if ew > 0 and eh > 0:
            out[oy:oy + eh, ox:ox + ew] = resized[:eh, :ew]
        out[:, :, 3] = np.where(hull, out[:, :, 3], 0)
        return out

    step = 4
    gw = out_w // step
    gh = out_h // step
    gx = np.linspace(0.0, out_w - 1.0, gw)
    gy = np.linspace(0.0, out_h - 1.0, gh)
    grid_x, grid_y = np.meshgrid(gx, gy)
    query = np.column_stack([grid_x.ravel(), grid_y.ravel()])

    rbf = RBFInterpolator(dst_pts, src_pts, kernel="thin_plate_spline", smoothing=smoothing)
    mapped = rbf(query)
    map_x_small = mapped[:, 0].reshape(gh, gw).astype(np.float32)
    map_y_small = mapped[:, 1].reshape(gh, gw).astype(np.float32)

    map_x = cv2.resize(map_x_small, (out_w, out_h), interpolation=cv2.INTER_CUBIC)
    map_y = cv2.resize(map_y_small, (out_w, out_h), interpolation=cv2.INTER_CUBIC)

    padded = cv2.copyMakeBorder(src_rgba, 2, 2, 2, 2, cv2.BORDER_CONSTANT, value=(0, 0, 0, 0))
    out = cv2.remap(
        padded,
        map_x + 2.0,
        map_y + 2.0,
        interpolation=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0, 0),
    )
    out[:, :, 3] = np.where(hull, out[:, :, 3], 0)
    return out


def _apply_3d_studio_shading(layer_rgba, cast_shadow=True, shadow_shift=(3, 7)):
    """Apply subtle cylindrical studio lighting + soft body-contact shadow."""
    out = layer_rgba.copy()
    alpha = out[:, :, 3].astype(np.float32) / 255.0
    if alpha.max() < 0.05:
        return out

    h, w = alpha.shape
    mask_bin = (alpha > 0.15).astype(np.uint8)

    dist = cv2.distanceTransform(mask_bin, cv2.DIST_L2, 5)
    max_d = max(12.0, float(np.percentile(dist[mask_bin > 0], 92)) if mask_bin.any() else 20.0)
    norm_d = np.clip(dist / max_d, 0.0, 1.0)
    cyl = 0.88 + 0.15 * np.sqrt(norm_d)

    xs = np.linspace(-1.0, 1.0, w, dtype=np.float32)[None, :]
    ys = np.linspace(-1.0, 1.0, h, dtype=np.float32)[:, None]
    key = 1.0 - 0.042 * xs - 0.022 * ys

    shade = np.clip(cyl * key, 0.82, 1.05)[:, :, None]
    rgb = np.clip(out[:, :, :3].astype(np.float32) * shade, 0, 255).astype(np.uint8)
    out[:, :, :3] = rgb

    if not cast_shadow:
        return out

    shadow_alpha = cv2.GaussianBlur((alpha * 0.40).astype(np.float32), (0, 0), sigmaX=6.5, sigmaY=8.0)
    M = np.float32([[1, 0, shadow_shift[0]], [0, 1, shadow_shift[1]]])
    shadow_alpha = cv2.warpAffine(shadow_alpha, M, (w, h), borderMode=cv2.BORDER_CONSTANT, borderValue=0)

    src_a = alpha
    dst_a = shadow_alpha
    out_a = src_a + dst_a * (1.0 - src_a)
    safe_a = np.where(out_a > 1e-4, out_a, 1.0)
    out_rgb = (rgb.astype(np.float32) * src_a[:, :, None]) / safe_a[:, :, None]

    res = np.zeros_like(out)
    res[:, :, :3] = np.clip(out_rgb, 0, 255).astype(np.uint8)
    res[:, :, 3] = np.clip(out_a * 255.0, 0, 255).astype(np.uint8)
    return res


def _detect_upper_collar_and_sleeve_type(mask, is_outerwear):
    """Detect collar notch, funnel-neck height, and long-sleeve vs short-sleeve geometry."""
    h, w = mask.shape
    widths = np.zeros(h, dtype=np.float32)
    x_lefts = np.full(h, float(w), dtype=np.float32)
    x_rights = np.full(h, 0.0, dtype=np.float32)
    for y in range(h):
        xs = np.where(mask[y] > 0)[0]
        if len(xs) >= 4:
            x_lefts[y] = xs[0]
            x_rights[y] = xs[-1]
            widths[y] = xs[-1] - xs[0]

    max_w = max(1.0, float(widths.max()))
    upper_w = float(np.percentile(widths[int(0.22 * h):int(0.40 * h)], 85))
    lower_w = float(np.percentile(widths[int(0.55 * h):int(0.84 * h)], 75))
    mid_ratio = lower_w / max(1.0, upper_w)
    torso_w = float(np.median(widths[int(0.58 * h):int(0.86 * h)]))
    is_long_sleeve = bool(is_outerwear or mid_ratio > 0.83)

    cx = w // 2
    neck_ys = np.where(mask[:int(0.30 * h), max(0, cx - 12):min(w, cx + 13)].max(axis=1) > 0)[0]
    y_neck_dip = float(neck_ys[0]) if len(neck_ys) else 0.06 * h

    # Detect collar base (where silhouette widens into actual shoulders >= 42% max_w)
    sh_rows = np.where(widths > 0.42 * max_w)[0]
    y_collar_base = float(sh_rows[0]) if len(sh_rows) else 0.10 * h
    top_rows = np.where(widths > 0.16 * max_w)[0]
    y_collar_top = float(top_rows[0]) if len(top_rows) else 0.03 * h
    has_funnel_collar = (y_collar_base - y_collar_top) > 0.055 * h

    y_pit = int(0.42 * h)
    if not is_long_sleeve:
        peak_y = int(0.18 * h) + int(np.argmax(widths[int(0.18 * h):int(0.44 * h)]))
        thresh = torso_w * 1.12
        for y in range(peak_y, int(0.62 * h)):
            if widths[y] <= thresh:
                y_pit = y
                break
    else:
        y_pit = int(0.40 * h)

    return {
        "is_long_sleeve": is_long_sleeve,
        "has_funnel_collar": has_funnel_collar,
        "widths": widths,
        "x_lefts": x_lefts,
        "x_rights": x_rights,
        "y_neck_dip": y_neck_dip,
        "y_collar_top": y_collar_top,
        "y_collar_base": y_collar_base,
        "y_pit": y_pit,
        "torso_w": torso_w,
        "max_w": max_w,
    }


def _measure_natural_arm_angle(mask, info, arm_override=None):
    """Measure the garment's natural outward sleeve angle (degrees) so mannequin arms pass
    dead-center through both short-sleeve holes without distorting the shirt."""
    if arm_override is not None:
        return float(arm_override)
    h, w = mask.shape
    if not info["is_long_sleeve"]:
        y_pit_f = info["y_pit"] / float(h)
        y_slv_f = min(y_pit_f * 0.74, 0.30)
        xl_sh, xr_sh = _row_bounds(mask, 0.12)
        xl_sl, xr_sl = _row_bounds(mask, y_slv_f)
        dx_l = max(1.0, xl_sh - xl_sl)
        dx_r = max(1.0, xr_sl - xr_sh)
        dy = max(12.0, (y_slv_f - 0.12) * h)
        raw_deg = math.degrees(math.atan2(0.5 * (dx_l + dx_r), dy))
        # Natural 17..22 deg stance aligns the mannequin's arms directly through the unwarped
        # short-sleeve openings so neither the chest graphic nor the sleeves distort.
        return round(max(17.0, min(22.0, raw_deg * 0.56)), 1)
    # Long-sleeve jackets / hoodies drape sleekest along the relaxed 0-deg runway arm line
    return 0.0


def _fit_upper_garment(src_rgba, is_outerwear=False, body_size="M", factors=None, arm_override=None):
    """Fit a Top or Outerwear cutout onto the articulated sculpted mannequin with an
    isotropic rigid-torso mapping so chest graphics, circular prints, logos, zippers,
    and collars preserve their exact original proportions with zero skew or stretching.

    Returns (rgba_array, arm_angle_deg) where arm_angle_deg is the exact shoulder rotation
    applied to web/mannequin.svg's left (+deg) and right (-deg) arms.
    """
    factors = factors or measurement_factors(effective_measurements(None, body_size))
    scale_x = 1.0
    src_rgba = _trim_top_hanger(src_rgba)
    h, w = src_rgba.shape[:2]
    mask = (src_rgba[:, :, 3] > 80).astype(np.uint8)
    info = _detect_upper_collar_and_sleeve_type(mask, is_outerwear)
    arm_deg = _measure_natural_arm_angle(mask, info, arm_override=arm_override)
    cx = w * 0.5
    y_top = max(2.0, float(info["y_collar_top"]))
    y_hem = float(int(0.96 * h))
    span_y = max(20.0, y_hem - y_top)

    if info["is_long_sleeve"]:
        # Estimate true jacket torso width (excluding the hanging outer sleeves)
        hl_all, hr_all = _row_bounds(mask, 0.90)
        hem_span = max(1.0, hr_all - hl_all)
        src_torso_w = max(0.56 * info["max_w"], min(0.67 * info["max_w"], hem_span * 0.88))
        torso_half = 0.5 * src_torso_w

        # Pure isotropic scale so logos (FTP, Arc'teryx, chest scripts) & collars never distort
        dst_torso_w = 258.0 if is_outerwear else 250.0
        s = dst_torso_w / src_torso_w
        nat_h = span_y * s
        if nat_h < 372.0:
            s = min(276.0 / src_torso_w, 372.0 / span_y)
        elif nat_h > 426.0:
            s = max(238.0 / src_torso_w, 426.0 / span_y)
        s_x = s
        # Keep vertical scale locked within +-4% of horizontal scale (virtually 1:1 isotropic!)
        s_y = max(s_x * 0.96, min(s_x * 1.04, s))

        # Seat collar base cleanly at the mannequin neck/clavicle line (y=252) so stand-up
        # funnel collars rise naturally around the neck and fold-down collars sit flat with
        # zero shoulder-pad humps.
        y_cb = max(y_top + 4.0, min(y_top + 0.18 * h, float(info["y_collar_base"])))
        y_dst_collar_base = 254.0 if info["has_funnel_collar"] else 258.0
        y_dst_top = max(214.0, min(250.0, y_dst_collar_base - s_y * (y_cb - y_top)))

        src_pts = []
        dst_pts = []
        _add_rigid_torso_grid(src_pts, dst_pts, cx, torso_half, y_top, y_hem, s_x, s_y, y_dst_top, scale_x=scale_x)

        # Gently guide ONLY the outer sleeve contour onto the mannequin's arms while keeping
        # each sleeve anchor at its natural isotropic y-height so shoulders slope cleanly
        # instead of ballooning upward.
        sleeve_rows = [
            (0.24, 212.0, 508.0),
            (0.38, 186.0, 534.0),
            (0.55, 182.0, 538.0),
            (0.72, 184.0, 536.0),
            (0.88, 190.0, 530.0),
        ]
        for yf, target_xl, target_xr in sleeve_rows:
            sy = yf * h
            xl, xr = _row_bounds(mask, yf)
            # Only anchor sleeve points that truly lie outside the rigid torso panel
            if xl < cx - torso_half - 10.0:
                iso_x = 360.0 + s_x * (xl - cx)
                iso_y = y_dst_top + s_y * (sy - y_top)
                # Blend gently toward the arm contour; clamp cuff y so mannequin hands emerge cleanly
                blend = 0.72 if yf >= 0.38 else 0.45
                dx = iso_x * (1.0 - blend) + target_xl * blend
                dy = min(624.0, iso_y) if yf >= 0.85 else iso_y
                src_pts.append((xl, sy))
                dst_pts.append((_sx(dx, scale_x), dy))
            if xr > cx + torso_half + 10.0:
                iso_x = 360.0 + s_x * (xr - cx)
                iso_y = y_dst_top + s_y * (sy - y_top)
                blend = 0.72 if yf >= 0.38 else 0.45
                dx = iso_x * (1.0 - blend) + target_xr * blend
                dy = min(624.0, iso_y) if yf >= 0.85 else iso_y
                src_pts.append((xr, sy))
                dst_pts.append((_sx(dx, scale_x), dy))

        dst_pts = _map_dst(dst_pts, factors)
        warped = _tps_warp_rgba(src_rgba, src_pts, dst_pts, smoothing=3.0)
    else:
        # Short-sleeve Tee / Polo:
        # Map the ENTIRE torso + collar + graphic at a pure 1:1 isotropic scale so circular
        # prints, chest logos, and typography match the original shirt pixel-for-pixel.
        src_torso_w = max(0.50 * w, float(info["torso_w"]))
        torso_half = 0.5 * src_torso_w

        # Relaxed streetwear tee width (274..288px over 224px mannequin body) scaled uniformly
        # so even boxy tees cover the jeans waistband (y=592) with ZERO vertical stretch!
        dst_torso_w = 274.0
        s = dst_torso_w / src_torso_w
        nat_h = span_y * s
        if nat_h < 354.0:
            s = min(290.0 / src_torso_w, 354.0 / span_y)
        elif nat_h > 406.0:
            s = max(254.0 / src_torso_w, 406.0 / span_y)
        s_x = s
        s_y = max(s_x * 0.96, min(s_x * 1.04, s))

        # Seat the back collar top cleanly at the mannequin neck base (y=246)
        y_dst_top = 246.0

        src_pts = []
        dst_pts = []
        _add_rigid_torso_grid(src_pts, dst_pts, cx, torso_half, y_top, y_hem, s_x, s_y, y_dst_top, scale_x=scale_x)

        # Locate the natural short-sleeve cuffs outside the torso panel
        y_pit_f = info["y_pit"] / float(h)
        hi_r = int(0.16 * h)
        lo_r = max(hi_r + 1, int(min(0.42, y_pit_f) * h))
        peak_y = hi_r + int(np.argmax(info["widths"][hi_r:lo_r]))
        y_slv_f = max(0.19, min(y_pit_f * 0.78, peak_y / float(h)))
        y_cuff_f = min(0.44, max(y_slv_f + 0.06, y_pit_f * 0.94))

        xl_sl, xr_sl = _row_bounds(mask, y_slv_f)
        xl_bot, xr_bot = _row_bounds(mask, y_cuff_f)

        # Compute exact rotated arm centerline near the short-sleeve cuff
        def _arm_cuff_pair(pt_fn, pivot, bicep, wrist, half_cuff=32.0):
            p_sh = pt_fn(pivot[0], pivot[1], arm_deg, scale_x)
            p_bi = pt_fn(bicep[0], bicep[1], arm_deg, scale_x)
            p_wr = pt_fn(wrist[0], wrist[1], arm_deg, scale_x)
            dx, dy = p_wr[0] - p_sh[0], p_wr[1] - p_sh[1]
            norm = math.hypot(dx, dy) or 1.0
            nx, ny = -dy / norm, dx / norm
            c_out = (p_bi[0] - nx * half_cuff, p_bi[1] - ny * half_cuff)
            c_in = (p_bi[0] + nx * half_cuff, p_bi[1] + ny * half_cuff)
            if abs(c_in[0] - 360.0) > abs(c_out[0] - 360.0):
                c_out, c_in = c_in, c_out
            return c_out, c_in

        cuff_out_l, cuff_in_l = _arm_cuff_pair(_arm_pt_left, (248.0, 288.0), (226.0, 372.0), (200.0, 608.0))
        cuff_out_r, cuff_in_r = _arm_cuff_pair(_arm_pt_right, (472.0, 288.0), (494.0, 372.0), (520.0, 608.0))

        # Blend sleeve cuffs gently toward the rotated arm opening (stronger when arm_override==0
        # for a tee tucked underneath a jacket so sleeves never poke out of jacket arms!)
        slv_blend = 0.85 if arm_deg < 4.0 else 0.42
        for (sx, sy, target) in [
            (xl_sl, y_slv_f * h, cuff_out_l),
            (xr_sl, y_slv_f * h, cuff_out_r),
            (xl_bot, y_cuff_f * h, cuff_in_l),
            (xr_bot, y_cuff_f * h, cuff_in_r),
        ]:
            if abs(sx - cx) <= torso_half + 8.0:
                continue
            iso_x = 360.0 + s_x * (sx - cx)
            iso_y = y_dst_top + s_y * (sy - y_top)
            dx = iso_x * (1.0 - slv_blend) + target[0] * slv_blend
            dy = iso_y * (1.0 - slv_blend) + target[1] * slv_blend
            src_pts.append((sx, sy))
            dst_pts.append((_sx(dx, scale_x), dy))

        dst_pts = _map_dst(dst_pts, factors)
        warped = _tps_warp_rgba(src_rgba, src_pts, dst_pts, smoothing=3.0)

    return _apply_3d_studio_shading(warped, cast_shadow=True), arm_deg


def _fit_bottom(src_rgba, body_size="M", factors=None):
    """Anatomically TPS-warp jeans/trousers/shorts onto the mannequin's waist & both legs."""
    factors = factors or measurement_factors(effective_measurements(None, body_size))
    scale_x = 1.0
    src_rgba = _trim_top_hanger(src_rgba)
    h, w = src_rgba.shape[:2]
    mask = (src_rgba[:, :, 3] > 80).astype(np.uint8)
    cx = w * 0.5

    y_crotch = int(0.35 * h)
    for y in range(int(0.18 * h), int(0.68 * h)):
        runs = _row_runs(mask, y, min_len=max(8, int(0.08 * w)))
        if len(runs) >= 2 and (runs[-1][0] - runs[0][1]) >= 4:
            y_crotch = y
            break

    is_shorts = (h / float(max(1, w))) < 1.25

    wl, wr = _row_bounds(mask, 0.04)
    y_hip_f = min(0.32, (y_crotch / float(h)) * 0.72)
    hl, hr = _row_bounds(mask, y_hip_f)
    y_hip = y_hip_f * h

    leg_fracs = [
        min(0.92, (y_crotch / float(h)) + 0.08),
        min(0.94, (y_crotch / float(h)) + (0.94 - y_crotch / float(h)) * 0.40),
        min(0.95, (y_crotch / float(h)) + (0.94 - y_crotch / float(h)) * 0.72),
        0.94,
    ]

    src_pts = [
        (wl, 0.04 * h),
        (0.5 * (wl + wr), 0.04 * h),
        (wr, 0.04 * h),
        (hl, y_hip),
        (0.5 * (hl + hr), y_hip),
        (hr, y_hip),
        (cx, float(y_crotch)),
    ]

    if is_shorts:
        dst_leg_rows = [
            (724.0, 266.0, 354.0, 366.0, 454.0),
            (762.0, 268.0, 353.0, 367.0, 452.0),
            (802.0, 270.0, 352.0, 368.0, 450.0),
            (838.0, 272.0, 351.0, 369.0, 448.0),
        ]
    else:
        # Ankle cuff rests cleanly at y=1134 so straight-leg denim drapes naturally over sneaker collars!
        dst_leg_rows = [
            (748.0, 264.0, 354.0, 366.0, 456.0),
            (890.0, 275.0, 352.0, 368.0, 445.0),
            (1014.0, 281.0, 350.0, 370.0, 439.0),
            (1134.0, 283.0, 348.0, 372.0, 437.0),
        ]

    dst_pts = [
        (_sx(268.0, scale_x), 592.0),
        (_sx(360.0, scale_x), 596.0),
        (_sx(452.0, scale_x), 592.0),
        (_sx(262.0, scale_x), 648.0),
        (_sx(360.0, scale_x), 654.0),
        (_sx(458.0, scale_x), 648.0),
        (_sx(360.0, scale_x), 688.0),
    ]

    for frac, (dy, d_lo, d_li, d_ri, d_ro) in zip(leg_fracs, dst_leg_rows):
        y_px = max(0, min(h - 1, int(round(frac * (h - 1)))))
        runs = _row_runs(mask, y_px, min_len=6)
        if len(runs) >= 2:
            l_out, l_in = float(runs[0][0]), float(runs[0][1])
            r_in, r_out = float(runs[-1][0]), float(runs[-1][1])
        else:
            xl, xr = _row_bounds(mask, frac)
            l_out, l_in = xl, cx - 4.0
            r_in, r_out = cx + 4.0, xr
        src_pts.extend([
            (l_out, float(y_px)),
            (l_in, float(y_px)),
            (r_in, float(y_px)),
            (r_out, float(y_px)),
        ])
        dst_pts.extend([
            (_sx(d_lo, scale_x), dy),
            (_sx(d_li, scale_x), dy),
            (_sx(d_ri, scale_x), dy),
            (_sx(d_ro, scale_x), dy),
        ])

    dst_pts = _map_dst(dst_pts, factors)
    warped = _tps_warp_rgba(src_rgba, src_pts, dst_pts, smoothing=16.0)
    return _apply_3d_studio_shading(warped, cast_shadow=True, shadow_shift=(2, 5))


def _extract_single_hero_shoe(src_rgba):
    """Isolate one clean unobstructed shoe from a pair or single-shoe cutout.

    Handles:
    1. Side-by-side disconnected pair -> returns (left_shoe, right_shoe).
    2. Vertically stacked disconnected pair -> returns (lower_shoe, None).
    3. Overlapping staggered pair (e.g. Puma Speedcat OG, Nike Field General) ->
       notch-anchored lower-hugging DP seam extraction of the unobstructed foreground shoe.
    4. Single shoe photo -> returns (shoe, None).
    """
    h, w = src_rgba.shape[:2]
    mask = (src_rgba[:, :, 3] > 80).astype(np.uint8)

    # Case 1 & 2: Disconnected components
    num_lbl, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    blobs = []
    total_area = max(1, int(mask.sum()))
    for idx in range(1, num_lbl):
        area = int(stats[idx, cv2.CC_STAT_AREA])
        if area >= 0.14 * total_area:
            blobs.append((idx, area, centroids[idx], stats[idx]))

    if len(blobs) >= 2:
        blobs.sort(key=lambda b: b[1], reverse=True)
        b1, b2 = blobs[0], blobs[1]
        dx = abs(b1[2][0] - b2[2][0])
        dy = abs(b1[2][1] - b2[2][1])

        def _crop_blob(lbl_id):
            sub = src_rgba.copy()
            sub[labels != lbl_id, 3] = 0
            ys, xs = np.where(sub[:, :, 3] > 24)
            return sub[ys.min():ys.max() + 1, xs.min():xs.max() + 1].copy()

        if dx > 1.2 * dy:
            left_b, right_b = (b1, b2) if b1[2][0] < b2[2][0] else (b2, b1)
            return _crop_blob(left_b[0]), _crop_blob(right_b[0])
        # Vertically stacked pair: pick whichever shoe has cleaner aspect (wider horizontal profile, preferring lower)
        hero = b1 if b1[2][1] >= b2[2][1] else b2
        return _crop_blob(hero[0]), None

    # Case 3: Single connected blob — check if it's a side-by-side top-down pair touching in the middle
    aspect = w / float(max(1, h))
    if aspect < 1.05:
        # Check for vertical split valley near center x = 0.40..0.60 (touching top-down pair like Golden Goose)
        col_heights = mask.sum(axis=0).astype(np.float32)
        mid_l, mid_r = int(0.38 * w), int(0.62 * w)
        valley_x = mid_l + int(np.argmin(col_heights[mid_l:mid_r]))
        peak_l = float(col_heights[:mid_l].max()) if mid_l > 0 else 0.0
        peak_r = float(col_heights[mid_r:].max()) if mid_r < w else 0.0
        if col_heights[valley_x] < 0.35 * min(peak_l, peak_r):
            left_s = src_rgba[:, :valley_x].copy()
            right_s = src_rgba[:, valley_x:].copy()
            yl, xl = np.where(left_s[:, :, 3] > 24)
            yr, xr = np.where(right_s[:, :, 3] > 24)
            if len(xl) > 10 and len(xr) > 10:
                return left_s[yl.min():yl.max() + 1, xl.min():xl.max() + 1], right_s[yr.min():yr.max() + 1, xr.min():xr.max() + 1]

    if aspect >= 1.92:
        return src_rgba, None

    x_left = np.full(h, float(w), dtype=np.float32)
    x_right = np.full(h, -1.0, dtype=np.float32)
    for y in range(h):
        xs = np.where(mask[y] > 0)[0]
        if len(xs) > 5:
            x_left[y] = xs[0]
            x_right[y] = xs[-1]

    y_ul = int(0.16 * h) + int(np.argmin(x_left[int(0.16 * h):int(0.50 * h)]))
    y_ll = int(0.52 * h) + int(np.argmin(x_left[int(0.52 * h):int(0.88 * h)]))
    y_left_notch = y_ul + int(np.argmax(x_left[y_ul:y_ll + 1]))
    left_indent = float(x_left[y_left_notch] - max(x_left[y_ul], x_left[y_ll]))

    y_ur = int(0.16 * h) + int(np.argmax(x_right[int(0.16 * h):int(0.48 * h)]))
    y_lr = int(0.52 * h) + int(np.argmax(x_right[int(0.52 * h):int(0.88 * h)]))
    y_right_notch = y_ur + int(np.argmin(x_right[y_ur:y_lr + 1]))
    right_indent = float(min(x_right[y_ur], x_right[y_lr]) - x_right[y_right_notch])

    if left_indent < 0.025 * w and right_indent < 0.015 * w and aspect > 1.68:
        return src_rgba, None

    rgb = src_rgba[:, :, :3]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab_gy = np.sqrt(sum(cv2.Sobel(lab[:, :, c], cv2.CV_32F, 0, 1, ksize=3) ** 2 for c in range(3)))
    fg_vals = lab_gy[mask > 0]
    lab_gy = np.clip(lab_gy / (float(np.percentile(fg_vals, 98)) + 1e-6 if len(fg_vals) else 1.0), 0.0, 1.5)

    gy_signed = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=5)
    fg_g = np.abs(gy_signed[mask > 0])
    gy_pos = np.clip(gy_signed / (float(np.percentile(fg_g, 95)) + 1e-6 if len(fg_g) else 1.0), 0.0, 1.5)

    lower_m = mask[int(0.54 * h):, :]
    toe_on_left = x_left[y_left_notch] < (w - x_right[y_right_notch]) or lower_m[:, :w // 2].mean() <= lower_m[:, w // 2:].mean()

    xs_norm = np.linspace(0.0, 1.0, w)
    if toe_on_left:
        y_prior = np.interp(
            xs_norm,
            [0.0, 0.14, 0.34, 0.57, 0.72, 0.85, 1.0],
            [y_left_notch, y_left_notch, 0.44 * h, 0.31 * h, 0.50 * h, 0.55 * h, y_right_notch],
        )
    else:
        y_prior = np.interp(
            xs_norm,
            [0.0, 0.15, 0.28, 0.43, 0.66, 0.86, 1.0],
            [y_left_notch, 0.55 * h, 0.50 * h, 0.31 * h, 0.44 * h, y_right_notch, y_right_notch],
        )

    ys = np.arange(h, dtype=np.float32)
    down_bias = 0.55 * (ys / float(h))

    cost = np.zeros((h, w), dtype=np.float32)
    for x in range(w):
        yp = float(y_prior[x])
        dist_pen = ((ys - yp) / (0.11 * h)) ** 2
        inside = mask[:, x].astype(np.float32)
        edge_reward = inside * (1.55 * lab_gy[:, x] + 1.25 * (1.0 - gray[:, x]) + 1.05 * gy_pos[:, x])
        out_pen = (1.0 - inside) * (0.25 if (x < x_left[y_left_notch] + 14 or x > x_right[y_right_notch] - 14) else 3.2)
        cost[:, x] = 3.2 + 2.4 * dist_pen + out_pen - edge_reward - down_bias
        cost[int(0.68 * h):, x] += 18.0
        cost[:int(0.24 * h), x] += 18.0

    dp = np.full((h, w), 1e9, dtype=np.float32)
    back = np.zeros((h, w), dtype=np.int32)
    dp[:, 0] = cost[:, 0] + ((ys - y_left_notch) / 4.5) ** 2

    max_step = 4
    row_idx = np.arange(h)
    for x in range(1, w):
        prev = dp[:, x - 1]
        for dy in range(-max_step, max_step + 1):
            shifted = np.full(h, 1e9, dtype=np.float32)
            if dy == 0:
                shifted[:] = prev
            elif dy > 0:
                shifted[dy:] = prev[:-dy]
            else:
                shifted[:dy] = prev[-dy:]
            cand = shifted + 0.09 * (dy * dy)
            better = cand < dp[:, x]
            dp[better, x] = cand[better]
            back[better, x] = row_idx[better] - dy
        dp[:, x] += cost[:, x]

    end_scores = dp[:, w - 1] + ((ys - y_right_notch) / 4.5) ** 2
    seam = np.zeros(w, dtype=np.int32)
    seam[w - 1] = int(np.argmin(end_scores))
    for x in range(w - 2, -1, -1):
        seam[x] = back[seam[x + 1], x + 1]

    seam_s = np.round(cv2.GaussianBlur(seam.astype(np.float32).reshape(1, -1), (9, 1), 0).ravel()).astype(np.int32)

    shoe = src_rgba.copy()
    for x in range(w):
        sy = max(0, min(h, int(seam_s[x])))
        shoe[:sy, x, 3] = 0
        if sy < h:
            shoe[sy, x, 3] = int(shoe[sy, x, 3] * 0.45)
        if sy + 1 < h:
            shoe[sy + 1, x, 3] = int(shoe[sy + 1, x, 3] * 0.85)

    m2 = (shoe[:, :, 3] > 40).astype(np.uint8)
    n2, lbl2, st2, _ = cv2.connectedComponentsWithStats(m2)
    if n2 > 1:
        best = 1 + int(np.argmax(st2[1:, cv2.CC_STAT_AREA]))
        shoe[lbl2 != best, 3] = 0

    ys2, xs2 = np.where(shoe[:, :, 3] > 20)
    if len(xs2) < 10 or len(ys2) < 10:
        return src_rgba, None
    return shoe[ys2.min():ys2.max() + 1, xs2.min():xs2.max() + 1].copy(), None


def _shoe_points_left(shoe_rgba):
    """Detect whether a side-profile shoe's toe points left (True) or right (False).

    The outer heel counter rises straight and tall at the rear end (lower min_y, taller
    vertical span in the outermost 14% slice), whereas the toebox tapers low toward the sole.
    """
    h, w = shoe_rgba.shape[:2]
    m = (shoe_rgba[:, :, 3] > 80)
    band = max(4, int(0.14 * w))
    left_slice = m[:, :band]
    right_slice = m[:, w - band:]

    def _slice_top_and_height(sl):
        ys = np.where(sl.any(axis=1))[0]
        if len(ys) == 0:
            return float(h), 0.0
        return float(ys[0]), float(ys[-1] - ys[0])

    l_top, l_h = _slice_top_and_height(left_slice)
    r_top, r_h = _slice_top_and_height(right_slice)
    return (l_top > r_top + 0.02 * h) or (r_h > l_h)


def _fill_collar_dip(shoe_rgba, toe_left):
    """Fill the ankle-entry dip of a side-profile shoe with a dark interior.

    The collar opening connects to the transparent outside, so at render scale the
    hole plus its rim reads as a protruding loop at the heel. Bridging the top
    silhouette across the dip and painting it dark makes the opening read as a
    solid shoe interior instead.
    """
    h, w = shoe_rgba.shape[:2]
    a = shoe_rgba[:, :, 3] > 40
    if int(a.sum()) < 50:
        return shoe_rgba
    y_top = np.full(w, float(h), dtype=np.float32)
    col_has = np.zeros(w, dtype=bool)
    for x in range(w):
        ys = np.where(a[:, x])[0]
        if len(ys):
            y_top[x] = float(ys[0])
            col_has[x] = True
    if not col_has.any():
        return shoe_rgba
    win = max(9, int(0.20 * w)) | 1
    sig = np.where(col_has, y_top, 0.0).reshape(1, -1).astype(np.float32)
    y_bridge = cv2.dilate(cv2.erode(sig, np.ones((1, win), np.float32)), np.ones((1, win), np.float32)).ravel()
    y_bridge = np.where(col_has, y_bridge, y_top)
    if toe_left:
        xs = range(int(0.55 * w), w)
    else:
        xs = range(0, int(0.45 * w) + 1)
    out = shoe_rgba.copy()
    for x in xs:
        if not col_has[x]:
            continue
        yt = int(y_top[x])
        yb = int(round(float(y_bridge[x])))
        if yt - yb > 3 and 0 <= yb < yt:
            rim = shoe_rgba[yt, x, :3].astype(np.float32)
            dark = np.clip(rim * 0.30, 0, 255).astype(np.uint8)
            out[yb:yt, x, :3] = dark
            out[yb:yt, x, 3] = 255
            out[yb, x, 3] = 150
    return out


def _place_shoe_on_foot(canvas, shoe_rgba, foot_box, tilt_deg=0.0):
    """Place one crisp shoe onto a single mannequin foot with floor shadow & ankle-in-collar depth."""
    x_heel_side, y_sole, target_w, max_h, is_left = foot_box
    sh, sw = shoe_rgba.shape[:2]
    if sh < 4 or sw < 4:
        return

    is_topdown = sh > sw * 1.15
    if is_topdown:
        scale = min((target_w * 0.62) / sw, (max_h * 1.28) / sh)
    else:
        scale = min(target_w / float(sw), max_h / float(sh))

    nw = max(16, int(round(sw * scale)))
    nh = max(12, int(round(sh * scale)))
    resized = cv2.resize(shoe_rgba, (nw, nh), interpolation=cv2.INTER_AREA)

    if abs(tilt_deg) > 0.2:
        pad = 16
        padded = cv2.copyMakeBorder(resized, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=(0, 0, 0, 0))
        ph, pw = padded.shape[:2]
        M = cv2.getRotationMatrix2D((pw / 2.0, ph / 2.0), tilt_deg, 1.0)
        rot = cv2.warpAffine(padded, M, (pw, ph), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0, 0))
        ys, xs = np.where(rot[:, :, 3] > 20)
        if len(xs) > 4 and len(ys) > 4:
            resized = rot[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
            nh, nw = resized.shape[:2]

    if is_topdown:
        # Center top-down sneaker directly over the foot footprint
        foot_cx = (x_heel_side - 26.0) if is_left else (x_heel_side + 26.0)
        x0 = int(round(foot_cx - nw / 2.0))
        y0 = int(round(y_sole - nh))
    else:
        x0 = int(round(x_heel_side - nw)) if is_left else int(round(x_heel_side))
        y0 = int(round(y_sole - nh))

    # 1. Individual elliptical floor contact shadow directly beneath this shoe's sole
    shadow = np.zeros((CANVAS_H, CANVAS_W), dtype=np.float32)
    cx = x0 + nw // 2
    cy = int(round(y_sole - 1))
    rx = max(16, int(nw * 0.48))
    ry = max(5, int(nh * 0.14))
    cv2.ellipse(shadow, (cx, cy), (rx, ry), 0, 0, 360, 0.78, -1)
    shadow = cv2.GaussianBlur(shadow, (0, 0), sigmaX=7.5, sigmaY=4.0)

    dst_a = canvas[:, :, 3].astype(np.float32) / 255.0
    dst_rgb = canvas[:, :, :3].astype(np.float32)
    out_a = shadow + dst_a * (1.0 - shadow)
    safe = np.where(out_a > 1e-4, out_a, 1.0)
    canvas[:, :, :3] = np.clip((dst_rgb * dst_a[:, :, None] * (1.0 - shadow[:, :, None])) / safe[:, :, None], 0, 255).astype(np.uint8)
    canvas[:, :, 3] = np.clip(out_a * 255.0, 0, 255).astype(np.uint8)

    # 2. Cylindrical sheen + rich ankle-entry ambient occlusion inside the collar opening
    shoe_shaded = _apply_3d_studio_shading(resized, cast_shadow=False)
    if not is_topdown:
        collar_cx = int(nw * (0.74 if is_left else 0.26))
        collar_cy = int(nh * 0.24)
        yy, xx = np.ogrid[:nh, :nw]
        collar_d = ((xx - collar_cx) / max(6.0, nw * 0.17)) ** 2 + ((yy - collar_cy) / max(4.0, nh * 0.17)) ** 2
        collar_shade = np.clip(1.0 - 0.30 * np.exp(-collar_d * 1.3), 0.70, 1.0)
        shoe_shaded[:, :, :3] = np.clip(shoe_shaded[:, :, :3].astype(np.float32) * collar_shade[:, :, None], 0, 255).astype(np.uint8)

    sx0 = max(0, -x0)
    sy0 = max(0, -y0)
    dx0 = max(0, x0)
    dy0 = max(0, y0)
    cw = min(nw - sx0, CANVAS_W - dx0)
    ch = min(nh - sy0, CANVAS_H - dy0)
    if cw <= 0 or ch <= 0:
        return

    patch = shoe_shaded[sy0:sy0 + ch, sx0:sx0 + cw]
    sa = patch[:, :, 3:4].astype(np.float32) / 255.0
    da = canvas[dy0:dy0 + ch, dx0:dx0 + cw, 3:4].astype(np.float32) / 255.0
    oa = sa + da * (1.0 - sa)
    safe_o = np.where(oa > 1e-4, oa, 1.0)
    blended = (patch[:, :, :3].astype(np.float32) * sa + canvas[dy0:dy0 + ch, dx0:dx0 + cw, :3].astype(np.float32) * da * (1.0 - sa)) / safe_o
    canvas[dy0:dy0 + ch, dx0:dx0 + cw, :3] = np.clip(blended, 0, 255).astype(np.uint8)
    canvas[dy0:dy0 + ch, dx0:dx0 + cw, 3:4] = np.clip(oa * 255.0, 0, 255).astype(np.uint8)


def _fit_footwear(src_rgba, body_size="M", factors=None):
    """Seat one shoe onto the mannequin's left foot and a matching shoe onto the right foot."""
    factors = factors or measurement_factors(effective_measurements(None, body_size))
    scale_x = 1.0
    shoe_a, shoe_b = _extract_single_hero_shoe(src_rgba)

    if shoe_b is not None:
        left_shoe, right_shoe = shoe_a, shoe_b
        sh_l, sw_l = left_shoe.shape[:2]
        if sh_l > sw_l * 1.15:
            left_tilt, right_tilt = 14.0, -14.0
        else:
            if not _shoe_points_left(left_shoe):
                left_shoe = cv2.flip(left_shoe, 1)
            if _shoe_points_left(right_shoe):
                right_shoe = cv2.flip(right_shoe, 1)
            left_tilt, right_tilt = -2.5, 2.5
    else:
        if _shoe_points_left(shoe_a):
            left_shoe = shoe_a
            right_shoe = cv2.flip(shoe_a, 1)
        else:
            right_shoe = shoe_a
            left_shoe = cv2.flip(shoe_a, 1)
        left_tilt, right_tilt = -2.5, 2.5

    if left_shoe.shape[0] <= left_shoe.shape[1] * 1.15:
        left_shoe = _fill_collar_dip(left_shoe, _shoe_points_left(left_shoe))
        right_shoe = _fill_collar_dip(right_shoe, _shoe_points_left(right_shoe))

    canvas = np.zeros((CANVAS_H, CANVAS_W, 4), dtype=np.uint8)

    # Snug ankle seating (left ankle x=292..342, right ankle x=378..428, clean 28px heel separation)
    left_heel_x = 360.0 + (346.0 - 360.0) * factors["hip"]
    right_heel_x = 360.0 + (374.0 - 360.0) * factors["hip"]
    shoe_w = 112.0 * factors["height"]
    shoe_max_h = 70.0 * factors["height"]
    sole_y = 1240.0 - (1240.0 - 1178.0) * factors["height"]

    _place_shoe_on_foot(canvas, left_shoe, (left_heel_x, sole_y, shoe_w, shoe_max_h, True), tilt_deg=left_tilt)
    _place_shoe_on_foot(canvas, right_shoe, (right_heel_x, sole_y, shoe_w, shoe_max_h, False), tilt_deg=right_tilt)
    return canvas


def _fit_dress(src_rgba, body_size="M", factors=None):
    """Fit a dress smoothly from mannequin shoulders/neck down past hips to knee."""
    factors = factors or measurement_factors(effective_measurements(None, body_size))
    scale_x = 1.0
    src_rgba = _trim_top_hanger(src_rgba)
    h, w = src_rgba.shape[:2]
    mask = (src_rgba[:, :, 3] > 80).astype(np.uint8)
    cx = w * 0.5
    xl_sh, xr_sh = _row_bounds(mask, 0.10)
    xl_ch, xr_ch = _row_bounds(mask, 0.25)
    xl_wa, xr_wa = _row_bounds(mask, 0.44)
    xl_hi, xr_hi = _row_bounds(mask, 0.62)
    xl_hm, xr_hm = _row_bounds(mask, 0.92)

    src_pts = [
        (xl_sh, 0.10 * h), (cx, 0.06 * h), (xr_sh, 0.10 * h),
        (xl_ch, 0.25 * h), (cx, 0.25 * h), (xr_ch, 0.25 * h),
        (xl_wa, 0.44 * h), (cx, 0.44 * h), (xr_wa, 0.44 * h),
        (xl_hi, 0.62 * h), (cx, 0.62 * h), (xr_hi, 0.62 * h),
        (xl_hm, 0.92 * h), (cx, 0.92 * h), (xr_hm, 0.92 * h),
    ]
    dst_pts = [
        (_sx(244.0, scale_x), 270.0), (_sx(360.0, scale_x), 252.0), (_sx(476.0, scale_x), 270.0),
        (_sx(256.0, scale_x), 392.0), (_sx(360.0, scale_x), 392.0), (_sx(464.0, scale_x), 392.0),
        (_sx(268.0, scale_x), 538.0), (_sx(360.0, scale_x), 538.0), (_sx(452.0, scale_x), 538.0),
        (_sx(256.0, scale_x), 662.0), (_sx(360.0, scale_x), 662.0), (_sx(464.0, scale_x), 662.0),
        (_sx(236.0, scale_x), 916.0), (_sx(360.0, scale_x), 922.0), (_sx(484.0, scale_x), 916.0),
    ]
    dst_pts = _map_dst(dst_pts, factors)
    warped = _tps_warp_rgba(src_rgba, src_pts, dst_pts, smoothing=20.0)
    return _apply_3d_studio_shading(warped, cast_shadow=True)


def _fit_accessory(src_rgba, item_name="", body_size="M", factors=None):
    """Seat hats/beanies on head, bags at shoulder/hip, or glasses/chains at neck/chest."""
    factors = factors or measurement_factors(effective_measurements(None, body_size))
    scale_extra = factors["chest"]
    scale_x = 1.0
    name = (item_name or "").lower()
    sh, sw = src_rgba.shape[:2]
    canvas = np.zeros((CANVAS_H, CANVAS_W, 4), dtype=np.uint8)

    if any(k in name for k in ("hat", "cap", "beanie", "bucket", "balaclava")):
        box = (_sx(360.0, scale_x), 108.0, 142.0, 110.0)
    elif any(k in name for k in ("belt",)):
        box = (_sx(360.0, scale_x), 584.0, 194.0 * scale_x, 54.0)
    elif any(k in name for k in ("bag", "tote", "crossbody", "backpack", "messenger")):
        box = (_sx(468.0, scale_x), 560.0, 140.0, 170.0)
    else:
        box = (_sx(360.0, scale_x), 346.0, 150.0, 150.0)

    cx, cy, max_w, max_h = box
    cx, cy = _map_dst([(cx, cy)], factors)[0]
    max_w = max_w * scale_extra
    max_h = max_h * factors["height"]
    scale = min(max_w / float(max(1, sw)), max_h / float(max(1, sh)))
    nw, nh = max(12, int(round(sw * scale))), max(12, int(round(sh * scale)))
    resized = _apply_3d_studio_shading(cv2.resize(src_rgba, (nw, nh), interpolation=cv2.INTER_AREA), cast_shadow=True)
    x0 = max(0, min(CANVAS_W - nw, int(round(cx - nw / 2.0))))
    y0 = max(0, min(CANVAS_H - nh, int(round(cy - nh / 2.0))))
    canvas[y0:y0 + nh, x0:x0 + nw] = resized
    return canvas


def fit_garment_with_pose(cutout_png_bytes, category="Top", item_name="", body_size="M", measurements=None, arm_override=None):
    """Return (png_bytes, mime, pose_dict) where pose_dict={'arm_angle': float}.

    measurements: optional body measurements (cm) — tops/outerwear scale with chest,
    bottoms with hip (+ leg length with height), footwear with height.
    """
    if Image is None or cv2 is None or np is None:
        return cutout_png_bytes, "image/png", {"arm_angle": 0.0}

    body = str(body_size or "M").strip().upper()
    if body not in BODY_SCALES:
        body = "M"

    factors = measurement_factors(effective_measurements(measurements, body))

    src_rgba = _tight_rgba(cutout_png_bytes)
    cat = str(category or "").strip().lower()
    name = str(item_name or "").strip().lower()
    arm_angle = 0.0

    if cat.startswith("footwear"):
        fitted = _fit_footwear(src_rgba, body_size=body, factors=factors)
    elif cat.startswith("bottom"):
        fitted = _fit_bottom(src_rgba, body_size=body, factors=factors)
    elif cat.startswith("dress"):
        fitted = _fit_dress(src_rgba, body_size=body, factors=factors)
    elif cat.startswith("accessory"):
        fitted = _fit_accessory(src_rgba, item_name=item_name, body_size=body, factors=factors)
    elif cat.startswith("outerwear"):
        fitted, arm_angle = _fit_upper_garment(src_rgba, is_outerwear=True, body_size=body, factors=factors, arm_override=arm_override)
    elif cat.startswith("top"):
        is_out = bool(re.search(r"\b(jacket|coat|windbreaker|bomber|parka|hoodie|sweatshirt|fleece|cardigan|pullover|crewneck)\b", name))
        fitted, arm_angle = _fit_upper_garment(src_rgba, is_outerwear=is_out, body_size=body, factors=factors, arm_override=arm_override)
    elif re.search(r"\b(sneaker|sneakers|shoe|shoes|boot|boots|loafer|ramones|speedcat|jordan|trainer|air force)\b", name):
        fitted = _fit_footwear(src_rgba, body_size=body, factors=factors)
    elif re.search(r"\b(jean|jeans|pant|pants|trouser|trousers|denim|shorts|cargo|sweatpants|joggers|skirt)\b", name):
        fitted = _fit_bottom(src_rgba, body_size=body, factors=factors)
    elif re.search(r"\b(dress|gown|jumpsuit)\b", name):
        fitted = _fit_dress(src_rgba, body_size=body, factors=factors)
    elif re.search(r"\b(bag|hat|cap|beanie|belt|sunglasses|scarf|tote|backpack)\b", name):
        fitted = _fit_accessory(src_rgba, item_name=item_name, body_size=body, factors=factors)
    elif re.search(r"\b(jacket|coat|windbreaker|bomber|parka|hoodie|sweatshirt|fleece|cardigan)\b", name):
        fitted, arm_angle = _fit_upper_garment(src_rgba, is_outerwear=True, body_size=body, factors=factors, arm_override=arm_override)
    else:
        fitted, arm_angle = _fit_upper_garment(src_rgba, is_outerwear=False, body_size=body, factors=factors, arm_override=arm_override)

    return _encode_png(fitted), "image/png", {"arm_angle": float(arm_angle)}


def fit_garment_to_mannequin(cutout_png_bytes, category="Top", item_name="", body_size="M", measurements=None, arm_override=None):
    """Return (png_bytes, mime) of the garment anatomically fitted to the mannequin."""
    data, mime, _ = fit_garment_with_pose(cutout_png_bytes, category=category, item_name=item_name, body_size=body_size, measurements=measurements, arm_override=arm_override)
    return data, mime
