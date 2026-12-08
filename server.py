"""Backend API and static server for TryOn Fitz (Issued Error edition)."""

import base64
import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import auth
import cutout
import db
import fitting

try:
    import tls_client
except ImportError:
    tls_client = None

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("FITZ_DATA_DIR", str(ROOT / "data")))
CATALOG_FILE = DATA_DIR / "catalog.json"
CATALOG_SEED_FILE = ROOT / "data" / "catalog.seed.json"
UPLOAD_DIR = Path(os.getenv("FITZ_UPLOAD_DIR", str(ROOT / "web" / "uploads")))
CATALOG_LOCK = threading.RLock()
MODEL = os.getenv("FITZ_IMAGE_MODEL", "gemini-3.1-flash-image")
MAX_BODY = 36 * 1024 * 1024
MAX_IMAGE = 5 * 1024 * 1024
ALLOWED_GARMENT_URLS = set()
VALID_CATEGORIES = ("Top", "Outerwear", "Bottom", "Footwear", "Dress", "Accessory")
TRUSTED_IMAGE_HOSTS = {
    "media-assets.grailed.com",
    "cdn.fs.grailed.com",
    "process.fs.grailed.com",
}

SAMPLES = [
    {
        "listing_id": "sample-shirt",
        "item_name": "Archive shirt",
        "image": "https://raw.githubusercontent.com/sarfooo/-fitz/main/outfits/shirt/2dc5b07853d84dbbb1ac40a5816dd97e.jpg",
        "category": "Top",
        "source": "fitz sample",
        "product_url": None,
    },
    {
        "listing_id": "sample-pants",
        "item_name": "Archive pants",
        "image": "https://raw.githubusercontent.com/sarfooo/-fitz/main/outfits/pants/4479187819f8485689f45a70c05ed6c0.jpg",
        "category": "Bottom",
        "source": "fitz sample",
        "product_url": None,
    },
]
TRUSTED_SAMPLE_URLS = {s["image"] for s in SAMPLES}


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "Redirects blocked for image fetches", headers, fp)


_SAFE_IMAGE_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def canonical_category(raw_category, item_name=""):
    """Normalize dotted Grailed paths or free text into a clean fit category."""
    text = f"{raw_category or ''} {item_name or ''}".lower()
    raw = str(raw_category or "").strip().lower()
    if raw in {"top", "tops"} or raw.startswith("tops.") or re.search(r"\b(t[- ]?shirt|tee|shirt|hoodie|sweater|sweatshirt|polo|tank|jersey|knit)\b", text) and "jacket" not in raw and "outerwear" not in raw:
        return "Top"
    if raw == "outerwear" or raw.startswith("outerwear.") or re.search(r"\b(jacket|coat|parka|windbreaker|bomber|blazer|vest|trench|anorak)\b", text):
        return "Outerwear"
    if raw in {"bottom", "bottoms"} or raw.startswith("bottoms.") or re.search(r"\b(pants|jeans|denim|trouser|shorts|skirt|sweatpants|cargo|chino)\b", text):
        return "Bottom"
    if raw == "footwear" or raw.startswith("footwear.") or re.search(r"\b(sneaker|shoe|boot|loafer|sandal|slipper|mule|trainer|footwear)\b", text):
        return "Footwear"
    if raw == "dress" or re.search(r"\b(dress|gown|jumpsuit|romper)\b", text):
        return "Dress"
    if raw in {"accessory", "accessories"} or raw.startswith("accessories.") or re.search(r"\b(bag|hat|cap|beanie|belt|scarf|glove|sunglasses|watch|jewelry|wallet|accessory)\b", text):
        return "Accessory"
    return "Top"


def subcategory_label(raw_category):
    """Turn raw dotted strings like 'outerwear.light_jackets' into 'Light Jackets'."""
    raw = str(raw_category or "").strip()
    if not raw:
        return ""
    if "." in raw:
        tail = raw.split(".")[-1]
        return tail.replace("_", " ").replace("-", " ").strip().title()
    return raw.replace("_", " ").strip().title()


# Bump on any change to cutout/fitting render output — baked into asset URLs (?v=) so browsers
# never serve a stale cached fitted/cutout PNG (they are served with max-age=86400).
RENDER_VERSION = "r20"


def _asset_version(item):
    cover = str(item.get("image") or "")
    cat = canonical_category(item.get("category"), item.get("item_name"))
    name = str(item.get("item_name") or "")
    return hashlib.sha256(f"{RENDER_VERSION}:{cover}:{cat}:{name}".encode("utf-8")).hexdigest()[:10]


def _with_asset_urls(item):
    copy = dict(item)
    encoded_id = urllib.parse.quote(str(item["listing_id"]), safe="")
    ver = _asset_version(item)
    copy["cutout_url"] = f"/api/cutout/{encoded_id}?v={ver}"
    copy["fitted_url"] = f"/api/fitted/{encoded_id}?v={ver}"
    return copy


def public_catalog_item(item):
    """Whitelist serializer for public endpoints — strips internal owner_id/owner_email."""
    cat_class = canonical_category(item.get("category"), item.get("item_name"))
    sub = subcategory_label(item.get("category"))
    if sub.lower() == cat_class.lower():
        sub = ""
    encoded_id = urllib.parse.quote(str(item["listing_id"]), safe="")
    ver = _asset_version(item)
    return {
        "listing_id": item["listing_id"],
        "item_name": item["item_name"],
        "price": round(float(item.get("price") or 0), 2),
        "image": item["image"],
        "images": list(item.get("images") or [item["image"]]),
        "cutout_url": f"/api/cutout/{encoded_id}?v={ver}",
        "fitted_url": f"/api/fitted/{encoded_id}?v={ver}",
        "category": cat_class,
        "subcategory": sub,
        "brand": item.get("brand") or ("ARCHIVE" if item.get("source") == "Grailed" else "ISSUED ERROR"),
        "color": item.get("color") or "",
        "description": item.get("description") or "",
        "source": item.get("source") or "Brand",
        "size": item.get("size"),
        "sizes": effective_sizes(item),
        "measurements": item.get("measurements") if isinstance(item.get("measurements"), dict) else None,
        "store_url": item.get("store_url"),
        "product_url": item.get("product_url"),
        "visible": bool(item.get("visible")),
        "created_at": item.get("created_at") or "",
    }


def load_catalog():
    source = CATALOG_FILE if CATALOG_FILE.exists() else CATALOG_SEED_FILE
    if not source.exists():
        return []
    with source.open(encoding="utf-8") as file:
        items = json.load(file)
    for item in items:
        ALLOWED_GARMENT_URLS.update(
            url for url in item.get("images", []) if isinstance(url, str) and _is_trusted_remote_url(url)
        )
    return items


def save_catalog(items):
    CATALOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = CATALOG_FILE.with_name(f".{CATALOG_FILE.name}.{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(items, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(str(temporary), str(CATALOG_FILE))


def effective_sizes(item):
    sizes = item.get("sizes")
    if isinstance(sizes, dict) and set(sizes) == {"S", "M", "L"}:
        return {k: int(sizes[k]) for k in ("S", "M", "L")}
    # Map legacy single-size Grailed items conservatively if sizes not yet set
    raw_size = str(item.get("size") or "").strip().upper()
    if raw_size in {"S", "M", "L"}:
        return {k: (1 if k == raw_size else 0) for k in ("S", "M", "L")}
    return {"S": 1, "M": 1, "L": 1}


def _cleanup_orphaned_uploads(candidate_urls, remaining_items):
    still_used = set()
    for row in remaining_items:
        for url in row.get("images") or []:
            still_used.add(url)
        if row.get("image"):
            still_used.add(row["image"])
    for url in candidate_urls:
        if isinstance(url, str) and url not in still_used and re.fullmatch(r"/uploads/[a-f0-9]{32}\.(jpg|png|webp)", url):
            path = UPLOAD_DIR / url.rsplit("/", 1)[-1]
            try:
                if path.exists():
                    path.unlink()
            except OSError:
                pass


def _is_trusted_remote_url(url):
    if not isinstance(url, str):
        return False
    if url in TRUSTED_SAMPLE_URLS:
        return True
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return False
    return parsed.hostname.lower() in TRUSTED_IMAGE_HOSTS


def _fetch_trusted_image_bytes(url, timeout=15):
    if re.fullmatch(r"/uploads/[a-f0-9]{32}\.(jpg|png|webp)", str(url or "")):
        path = UPLOAD_DIR / url.rsplit("/", 1)[-1]
        if not path.exists():
            raise FileNotFoundError("Uploaded file not found")
        return path.read_bytes()
    if not _is_trusted_remote_url(url):
        raise ValueError("Image URL host is not trusted for server-side processing")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*;q=0.8"})
    with _SAFE_IMAGE_OPENER.open(req, timeout=timeout) as resp:
        data = resp.read(MAX_IMAGE + 1)
    if len(data) > MAX_IMAGE:
        raise ValueError("Remote image exceeds 5 MB limit")
    return data


def get_or_build_cutout(item):
    """Return (png_bytes, mime) for item's cover image, cached on disk under UPLOAD_DIR/cutouts."""
    cover = item.get("image") or ""
    if not cover:
        raise ValueError("Item has no cover image")
    cache_dir = UPLOAD_DIR / "cutouts"
    cache_key = hashlib.sha256(f"v5:{cover}".encode("utf-8")).hexdigest()[:32]
    cache_path = cache_dir / f"{cache_key}.png"
    if cache_path.exists():
        return cache_path.read_bytes(), "image/png"

    raw = _fetch_trusted_image_bytes(cover)
    result = cutout.extract_garment_cutout(raw)
    if result["mime"] == "image/png" and result["cleaned"]:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_name(f".{cache_path.name}.{uuid4().hex}.tmp")
            tmp.write_bytes(result["data"])
            os.replace(str(tmp), str(cache_path))
        except OSError:
            pass
    return result["data"], result["mime"]


def get_or_build_fitted(item, body_size="M", measurements=None, arm_override=None):
    """Return (png_bytes, mime, pose_dict) of garment anatomically fitted to the 720x1240 mannequin."""
    cover = item.get("image") or ""
    if not cover:
        raise ValueError("Item has no cover image")
    body = str(body_size or "M").strip().upper()
    if body not in {"S", "M", "L"}:
        body = "M"
    cat = canonical_category(item.get("category"), item.get("item_name"))
    name = str(item.get("item_name") or "")
    m_key = json.dumps({"m": measurements or {}, "arm": arm_override}, sort_keys=True)
    cache_dir = UPLOAD_DIR / "fitted"
    cache_key = hashlib.sha256(f"{RENDER_VERSION}:{cover}:{cat}:{name}:{body}:{m_key}".encode("utf-8")).hexdigest()[:32]
    cache_path = cache_dir / f"{cache_key}.png"
    meta_path = cache_dir / f"{cache_key}.json"
    if cache_path.exists() and meta_path.exists():
        try:
            pose = json.loads(meta_path.read_text(encoding="utf-8"))
            return cache_path.read_bytes(), "image/png", pose
        except Exception:
            pass

    cut_bytes, _ = get_or_build_cutout(item)
    fitted_bytes, mime, pose = fitting.fit_garment_with_pose(
        cut_bytes,
        category=cat,
        item_name=name,
        body_size=body,
        measurements=measurements,
        arm_override=arm_override,
    )
    if mime == "image/png":
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_name(f".{cache_path.name}.{uuid4().hex}.tmp")
            tmp.write_bytes(fitted_bytes)
            os.replace(str(tmp), str(cache_path))
            meta_tmp = meta_path.with_name(f".{meta_path.name}.{uuid4().hex}.tmp")
            meta_tmp.write_text(json.dumps(pose), encoding="utf-8")
            os.replace(str(meta_tmp), str(meta_path))
        except OSError:
            pass
    return fitted_bytes, mime, pose


def catalog_item(listing):
    images = listing.get("images") or [listing["image"]]
    raw_price = listing.get("price") or 0
    if isinstance(raw_price, dict):
        raw_price = raw_price.get("amount") or 0
    try:
        price = round(float(raw_price), 2)
    except (TypeError, ValueError):
        price = 0
    return {
        "listing_id": listing["listing_id"],
        "item_name": listing["item_name"],
        "images": images,
        "image": images[0],
        "price": price,
        "grailed_price": price,
        "size": listing.get("size"),
        "category": listing.get("category"),
        "brand": listing.get("brand") or "",
        "color": listing.get("color") or "",
        "description": listing.get("description") or "",
        "source": "Grailed",
        "product_url": listing.get("product_url"),
        "visible": False,
    }


def import_catalog():
    """Save up to 40 distinct Grailed listings across outfit categories."""
    found = []
    seen = set()
    errors = []
    extras = []
    for query in ("black jacket", "graphic t shirt", "jeans", "sneakers"):
        try:
            results = search_grailed(query)
        except Exception as exc:
            errors.append(query + ": " + str(exc))
            continue
        extras.extend(results[10:])
        for listing in results[:10]:
            if listing["listing_id"] not in seen:
                found.append(catalog_item(listing))
                seen.add(listing["listing_id"])
    for listing in extras:
        if len(found) >= 40:
            break
        if listing["listing_id"] not in seen:
            found.append(catalog_item(listing))
            seen.add(listing["listing_id"])
    if not found:
        raise RuntimeError("Grailed import failed. " + "; ".join(errors))
    with CATALOG_LOCK:
        existing = load_catalog()
        by_id = {item["listing_id"]: item for item in existing}
        for item in found:
            by_id.setdefault(item["listing_id"], item)
        saved = list(by_id.values())
        save_catalog(saved)
    return {"imported": len(found), "total": len(saved), "errors": errors}


def _can_manage_item(item, actor):
    if actor is None or actor.get("role") == "admin":
        return True
    if actor.get("role") != "seller":
        return False
    if item.get("owner_id") is not None and item.get("owner_id") == actor.get("id"):
        return True
    owner_email = (item.get("owner_email") or "").strip().lower()
    return bool(owner_email and owner_email == (actor.get("email") or "").strip().lower())


def update_catalog_item(listing_id, changes, actor=None):
    with CATALOG_LOCK:
        items = load_catalog()
        item = next((row for row in items if row["listing_id"] == listing_id), None)
        if item is None:
            raise ValueError("Listing not found")
        if actor is not None and not _can_manage_item(item, actor):
            raise PermissionError("You can only edit your own brand's products")
        old_images = list(item.get("images") or [])
        if "item_name" in changes:
            name = str(changes["item_name"]).strip()
            if not 1 <= len(name) <= 160:
                raise ValueError("Name must be 1–160 characters")
            item["item_name"] = name
        if "price" in changes:
            try:
                price = round(float(changes["price"]), 2)
            except (TypeError, ValueError):
                raise ValueError("Price must be a number")
            if not 0 < price <= 100000:
                raise ValueError("Price must be between $0.01 and $100,000")
            item["price"] = price
        if "visible" in changes:
            if not isinstance(changes["visible"], bool):
                raise ValueError("Visibility must be true or false")
            item["visible"] = changes["visible"]
        if "category" in changes:
            cat = str(changes["category"] or "").strip()[:80]
            item["category"] = cat or "Top"
        if "brand" in changes:
            item["brand"] = str(changes["brand"] or "").strip()[:80]
        if "color" in changes:
            item["color"] = str(changes["color"] or "").strip()[:40]
        if "description" in changes:
            item["description"] = str(changes["description"] or "").strip()[:600]
        if "measurements" in changes:
            if changes["measurements"] is None or isinstance(changes["measurements"], dict):
                if changes["measurements"] is not None and len(json.dumps(changes["measurements"])) > 500:
                    raise ValueError("Measurements object is too large")
                item["measurements"] = changes["measurements"]
            else:
                raise ValueError("Measurements must be an object")
        if "images" in changes:
            images = changes["images"]
            if not isinstance(images, list) or not 1 <= len(images) <= 12:
                raise ValueError("Use 1–12 images per item")
            for url in images:
                if not isinstance(url, str) or not (
                    url.startswith("https://") or re.fullmatch(r"/uploads/[a-f0-9]{32}\.(jpg|png|webp)", url)
                ):
                    raise ValueError("Images must be HTTPS URLs or uploaded files")
            item["images"] = images
            item["image"] = images[0]
            ALLOWED_GARMENT_URLS.update(url for url in images if _is_trusted_remote_url(url))
        if "store_url" in changes:
            item["store_url"] = validate_store_url(changes["store_url"])
        if "sizes" in changes:
            item["sizes"] = validate_sizes(changes["sizes"])
        item["updated_at"] = db.utc_now()
        save_catalog(items)
        removed_images = [url for url in old_images if url not in (item.get("images") or [])]
        if removed_images:
            _cleanup_orphaned_uploads(removed_images, items)
        return item


def delete_catalog_item(listing_id, actor=None):
    with CATALOG_LOCK:
        items = load_catalog()
        idx = next((i for i, row in enumerate(items) if row["listing_id"] == listing_id), None)
        if idx is None:
            raise ValueError("Listing not found")
        target = items[idx]
        if actor is not None and not _can_manage_item(target, actor):
            raise PermissionError("You can only delete your own brand's products")
        removed = items.pop(idx)
        save_catalog(items)
        _cleanup_orphaned_uploads(removed.get("images") or [], items)
        return removed


def validate_store_url(value):
    if value in (None, ""):
        return None
    parsed = urllib.parse.urlparse(str(value).strip())
    if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("Store link must be an HTTPS URL")
    return str(value).strip()


def validate_sizes(value):
    if not isinstance(value, dict) or set(value) != {"S", "M", "L"}:
        raise ValueError("Set stock for S, M, and L")
    sizes = {}
    for size, stock in value.items():
        if isinstance(stock, bool) or not isinstance(stock, int) or not 0 <= stock <= 100000:
            raise ValueError("Size stock must be a nonnegative whole number")
        sizes[size] = stock
    return sizes


def _parse_bool(val, default=False):
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    raise ValueError("Boolean value expected")


def _store_uploaded_data_url(data_url, remove_bg=False, tolerance=40):
    data, mime = _load_image(data_url)
    if remove_bg:
        res = cutout.extract_garment_cutout(data, tolerance=tolerance)
        data, mime = res["data"], res["mime"]
    suffix = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    url = "/uploads/" + uuid4().hex + "." + suffix
    (UPLOAD_DIR / url.rsplit("/", 1)[-1]).write_bytes(data)
    return url


def create_catalog_item(payload, actor=None):
    name = str(payload.get("item_name") or "").strip()
    if not 1 <= len(name) <= 160:
        raise ValueError("Name is required (1–160 characters)")
    try:
        price = round(float(payload.get("price")), 2)
    except (TypeError, ValueError):
        raise ValueError("Price is required")
    if not 0 < price <= 100000:
        raise ValueError("Price must be greater than $0")
    image = payload.get("image")
    if not isinstance(image, str) or not image:
        raise ValueError("A product picture is required")
    sizes = validate_sizes(payload.get("sizes", {"S": 1, "M": 1, "L": 1}))
    store_url = validate_store_url(payload.get("store_url"))
    visible = _parse_bool(payload.get("visible"), default=False)
    remove_bg = _parse_bool(payload.get("remove_bg"), default=False)

    if image.startswith("data:"):
        image = _store_uploaded_data_url(image, remove_bg=remove_bg)
    elif not image.startswith("https://"):
        raise ValueError("Picture must be an uploaded image or HTTPS URL")

    images = [image]
    for extra in payload.get("extra_images") or []:
        if len(images) >= 12:
            break
        if isinstance(extra, str) and extra.startswith("data:"):
            images.append(_store_uploaded_data_url(extra, remove_bg=remove_bg))
        elif isinstance(extra, str) and extra.startswith("https://") and extra not in images:
            images.append(extra)

    brand = str(payload.get("brand") or "").strip()[:80]
    if not brand and actor:
        brand = actor.get("brand_name") or ""
    source = "Seller" if (actor and actor.get("role") == "seller") else "Admin"
    now = db.utc_now()
    item = {
        "listing_id": "brand-" + uuid4().hex,
        "item_name": name,
        "price": price,
        "image": images[0],
        "images": images,
        "category": canonical_category(payload.get("category"), name),
        "brand": brand or "ISSUED ERROR",
        "color": str(payload.get("color") or "").strip()[:40],
        "description": str(payload.get("description") or "").strip()[:600],
        "source": source,
        "owner_id": actor.get("id") if actor else None,
        "owner_email": actor.get("email") if actor else "",
        "sizes": sizes,
        "measurements": payload.get("measurements") if isinstance(payload.get("measurements"), dict) else None,
        "store_url": store_url,
        "visible": visible,
        "created_at": now,
        "updated_at": now,
    }
    with CATALOG_LOCK:
        items = load_catalog()
        items.insert(0, item)
        save_catalog(items)
    for url in images:
        if _is_trusted_remote_url(url):
            ALLOWED_GARMENT_URLS.add(url)
    return item


def upload_item_image(listing_id, data_url, actor=None, remove_bg=False):
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        raise ValueError("Upload a JPEG, PNG, or WebP image")
    with CATALOG_LOCK:
        items = load_catalog()
        item = next((row for row in items if row["listing_id"] == listing_id), None)
        if item is None:
            raise ValueError("Listing not found")
        if actor is not None and not _can_manage_item(item, actor):
            raise PermissionError("You can only upload photos to your own products")
        if len(item["images"]) >= 12:
            raise ValueError("An item can have at most 12 images")
        url = _store_uploaded_data_url(data_url, remove_bg=remove_bg)
        item["images"].append(url)
        item["updated_at"] = db.utc_now()
        save_catalog(items)
        return item


def bake_clean_cover(listing_id, actor=None, tolerance=40):
    """Run server OpenCV cutout on an existing item's cover and save it as the clean cover photo."""
    with CATALOG_LOCK:
        items = load_catalog()
        item = next((row for row in items if row["listing_id"] == listing_id), None)
        if item is None:
            raise ValueError("Listing not found")
        if actor is not None and not _can_manage_item(item, actor):
            raise PermissionError("You can only edit your own brand's products")
        raw = _fetch_trusted_image_bytes(item["image"])
    res = cutout.extract_garment_cutout(raw, tolerance=tolerance)
    if not res["cleaned"]:
        raise ValueError("Could not cleanly separate the background for this photo")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    url = "/uploads/" + uuid4().hex + ".png"
    (UPLOAD_DIR / url.rsplit("/", 1)[-1]).write_bytes(res["data"])
    with CATALOG_LOCK:
        items = load_catalog()
        item = next((row for row in items if row["listing_id"] == listing_id), None)
        if item is None:
            raise ValueError("Listing not found")
        existing_imgs = [u for u in (item.get("images") or []) if u != url]
        item["images"] = [url] + existing_imgs[:11]
        item["image"] = url
        item["updated_at"] = db.utc_now()
        save_catalog(items)
        return item, res


def fetch_grailed_photos(listing_id, actor=None):
    """Read the public listing detail for its full photo gallery when available."""
    if not re.fullmatch(r"\d+", listing_id):
        raise ValueError("Only numeric Grailed listings can fetch photos")
    with CATALOG_LOCK:
        current = next((item for item in load_catalog() if item["listing_id"] == listing_id), None)
        if current is None:
            raise ValueError("Listing not found")
        if actor is not None and not _can_manage_item(current, actor):
            raise PermissionError("You can only edit your own brand's products")
    url = "https://www.grailed.com/api/listings/" + listing_id
    session = _grailed_session()
    result = session.get(url).json() if session else json.loads(_request(url))
    detail = result.get("data") or result
    detail = detail.get("listing") or detail
    photos = detail.get("photos") or detail.get("images") or []
    images = []
    for photo in photos:
        image = photo if isinstance(photo, str) else (photo.get("image_url") or photo.get("url") if isinstance(photo, dict) else None)
        if isinstance(image, str) and image.startswith("https://") and image not in images:
            images.append(image)
        if len(images) >= 12:
            break
    if not images:
        raise RuntimeError("Grailed did not return additional photos for this listing")
    with CATALOG_LOCK:
        items = load_catalog()
        current = next((item for item in items if item["listing_id"] == listing_id), None)
        if current is None:
            raise ValueError("Listing not found")
        merged = list(current["images"])
        merged.extend(image for image in images if image not in merged)
        return update_catalog_item(listing_id, {"images": merged[:12]}, actor=actor)


def place_order(payload, user=None):
    listing_id = str(payload.get("listing_id") or "").strip()
    size = str(payload.get("size") or "").strip().upper()
    if size not in {"S", "M", "L"}:
        raise ValueError("Choose a valid size: S, M, or L")
    try:
        quantity = int(payload.get("quantity", 1))
    except (TypeError, ValueError):
        raise ValueError("Quantity must be a whole number")
    if not 1 <= quantity <= 10:
        raise ValueError("Quantity must be between 1 and 10")
    buyer_name = str(payload.get("buyer_name") or (user.get("display_name") if user else "") or "").strip()[:120]
    buyer_email = str(payload.get("buyer_email") or (user.get("email") if user else "") or "").strip().lower()[:254]
    shipping_address = str(payload.get("shipping_address") or "").strip()[:300]
    if len(buyer_name) < 2:
        raise ValueError("Full name is required for checkout")
    if not buyer_email or "@" not in buyer_email or "." not in buyer_email.split("@", 1)[-1]:
        raise ValueError("A valid email address is required")
    if len(shipping_address) < 8:
        raise ValueError("Enter a complete shipping address")

    with CATALOG_LOCK:
        items = load_catalog()
        item = next((row for row in items if row["listing_id"] == listing_id), None)
        if item is None or not item.get("visible"):
            raise ValueError("This item is currently unavailable for purchase")
        sizes = effective_sizes(item)
        available = sizes.get(size, 0)
        if available < quantity:
            if available == 0:
                raise ValueError(f"Size {size} is sold out")
            raise ValueError(f"Only {available} left in size {size}")
        previous_sizes = item.get("sizes")
        sizes[size] = available - quantity
        item["sizes"] = sizes
        item["updated_at"] = db.utc_now()
        save_catalog(items)
        try:
            order = db.create_order(
                user_id=user["id"] if user else None,
                buyer_email=buyer_email,
                buyer_name=buyer_name,
                shipping_address=shipping_address,
                item=item,
                size=size,
                quantity=quantity,
            )
        except Exception:
            # Compensate catalog stock if SQLite order creation fails
            if previous_sizes is not None:
                item["sizes"] = previous_sizes
            else:
                sizes[size] = available
                item["sizes"] = sizes
            save_catalog(items)
            raise
        return order, item


def change_order_status(order_id, new_status, actor):
    order = db.get_order(order_id)
    if not order:
        raise ValueError("Order not found")
    if actor["role"] != "admin":
        owned = (
            (order.get("seller_id") is not None and order["seller_id"] == actor["id"])
            or (order.get("seller_email") or "").lower() == actor["email"].lower()
        )
        if not owned:
            items = load_catalog()
            item = next((row for row in items if row["listing_id"] == order["listing_id"]), None)
            owned = bool(item and _can_manage_item(item, actor))
        if not owned:
            raise PermissionError("You can only manage orders for your own products")

    updated, previous = db.update_order_status(order_id, new_status)
    if previous != "cancelled" and new_status == "cancelled":
        try:
            with CATALOG_LOCK:
                items = load_catalog()
                item = next((row for row in items if row["listing_id"] == order["listing_id"]), None)
                if item is not None:
                    sizes = effective_sizes(item)
                    if order["size"] in sizes:
                        sizes[order["size"]] = min(100000, sizes[order["size"]] + int(order["quantity"]))
                        item["sizes"] = sizes
                        item["updated_at"] = db.utc_now()
                        save_catalog(items)
        except Exception:
            # Roll back SQLite order status if catalog restock write failed
            db.update_order_status(order_id, previous, force=True)
            raise
    db.log_audit("order.status", actor, order_id, f"{previous} -> {new_status}")
    return updated


def enrich_catalog_with_analytics(items):
    stats = db.analytics_by_listing([item["listing_id"] for item in items])
    enriched = []
    for item in items:
        copy = _with_asset_urls(item)
        copy["category_class"] = canonical_category(item.get("category"), item.get("item_name"))
        copy["subcategory"] = subcategory_label(item.get("category"))
        copy["analytics"] = stats.get(
            item["listing_id"],
            {"views": 0, "tryons": 0, "saves": 0, "purchase_clicks": 0, "purchases": 0, "units_sold": 0, "revenue": 0.0},
        )
        enriched.append(copy)
    return enriched


def summarize_analytics(items, orders):
    enriched = enrich_catalog_with_analytics(items)
    totals = {
        "products_total": len(items),
        "products_live": sum(1 for item in items if item.get("visible")),
        "products_draft": sum(1 for item in items if not item.get("visible")),
        "low_stock_count": sum(1 for item in items if item.get("visible") and sum(effective_sizes(item).values()) <= 2),
        "total_units_in_stock": sum(sum(effective_sizes(item).values()) for item in items),
        "views": sum(item["analytics"]["views"] for item in enriched),
        "tryons": sum(item["analytics"]["tryons"] for item in enriched),
        "saves": sum(item["analytics"]["saves"] for item in enriched),
        "purchase_clicks": sum(item["analytics"]["purchase_clicks"] for item in enriched),
        "orders_count": sum(1 for o in orders if o["status"] != "cancelled"),
        "units_sold": sum(int(o["quantity"]) for o in orders if o["status"] != "cancelled"),
        "revenue": round(sum(float(o["total_price"]) for o in orders if o["status"] != "cancelled"), 2),
    }
    return totals, enriched


def _request(url, data=None, headers=None, timeout=20):
    req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read()


def _grailed_session():
    if tls_client is None:
        return None
    session = tls_client.Session(client_identifier="chrome112", random_tls_extension_order=True)
    session.headers = {
        "accept": "text/html,application/xhtml+xml,application/json,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
        "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
    }
    return session


def search_grailed(query, page=0):
    if not query.strip():
        return []
    session = _grailed_session()
    shop = session.post("https://www.grailed.com/shop").text if session else _request("https://www.grailed.com/shop", data=b"").decode("utf-8", "replace")
    match = re.search(r'app_id\\?":"([^"]+)', shop)
    if not match:
        raise RuntimeError("Grailed search configuration is unavailable")
    key_response = session.post("https://www.grailed.com/api/algolia/keys").json() if session else json.loads(_request("https://www.grailed.com/api/algolia/keys", data=b""))
    key = key_response["data"]["search_key"]
    params = urllib.parse.urlencode({"query": query, "hitsPerPage": 40, "page": page, "analytics": "false"})
    payload = json.dumps({"requests": [{"indexName": "Listing_by_listing_quality_production", "params": params}]}).encode()
    url = "https://mnrwefss2q-dsn.algolia.net/1/indexes/*/queries"
    if session:
        session.headers["x-algolia-application-id"] = match.group(1)
        session.headers["x-algolia-api-key"] = key
        results = session.post(url, json=json.loads(payload)).json()
    else:
        raw = _request(url, data=payload, headers={"Content-Type": "application/json", "x-algolia-application-id": match.group(1), "x-algolia-api-key": key})
        results = json.loads(raw)
    hits = results.get("results", [{}])[0].get("hits", [])
    items = []
    for hit in hits:
        cover = hit.get("cover_photo") or {}
        image = cover.get("image_url") or cover.get("url")
        if not image:
            continue
        if _is_trusted_remote_url(image):
            ALLOWED_GARMENT_URLS.add(image)
        listing_id = str(hit.get("id") or hit.get("objectID") or "")
        if not listing_id:
            continue
        images = [image]
        for photo in hit.get("photos") or hit.get("images") or []:
            purl = photo if isinstance(photo, str) else (photo.get("image_url") or photo.get("url") if isinstance(photo, dict) else None)
            if isinstance(purl, str) and purl.startswith("https://") and purl not in images:
                images.append(purl)
            if len(images) >= 12:
                break
        ALLOWED_GARMENT_URLS.update(u for u in images if _is_trusted_remote_url(u))
        items.append({
            "listing_id": listing_id,
            "item_name": hit.get("title") or "Untitled listing",
            "image": image,
            "images": images,
            "category": hit.get("category_path") or hit.get("category"),
            "price": hit.get("price"),
            "size": hit.get("size"),
            "source": "Grailed",
            "product_url": hit.get("url") if str(hit.get("url") or "").startswith("https://www.grailed.com/") else "https://www.grailed.com/listings/" + listing_id,
        })
    return items


def _detect_magic_mime(data):
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _load_image(value):
    if not isinstance(value, str):
        raise ValueError("Each image must be a data URL or trusted HTTPS URL")
    if value.startswith("data:image/"):
        _, encoded = value.split(",", 1)
        data = base64.b64decode(encoded, validate=True)
        mime = _detect_magic_mime(data)
    elif re.fullmatch(r"/uploads/[a-f0-9]{32}\.(jpg|png|webp)", value):
        path = UPLOAD_DIR / value.rsplit("/", 1)[-1]
        data = path.read_bytes()
        mime = _detect_magic_mime(data)
    else:
        if not _is_trusted_remote_url(value):
            raise ValueError("Image URL must come from a trusted Grailed CDN or built-in sample")
        data = _fetch_trusted_image_bytes(value)
        mime = _detect_magic_mime(data)
    if mime not in {"image/jpeg", "image/png", "image/webp"} or not data or len(data) > MAX_IMAGE:
        raise ValueError("Images must be valid JPEG, PNG, or WebP files under 5 MB")
    return data, mime


def _image_part(value):
    data, mime = _load_image(value)
    return {"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}}


def _measurement_params(qs):
    """Parse optional body-measurement query params (?height=&chest=&waist=&hip= or short h=) in cm."""
    raw = {}
    for short in ("height", "h"):
        vals = qs.get(short)
        if vals and str(vals[0]).strip():
            raw["height"] = str(vals[0]).strip()
            break
    for key in ("chest", "waist", "hip"):
        vals = qs.get(key)
        if vals and str(vals[0]).strip():
            raw[key] = str(vals[0]).strip()
    if not raw:
        return None
    return auth.validate_measurements(raw)


def render_gemini(avatar, garments, model=MODEL):
    if not os.getenv("GOOGLE_API_KEY"):
        raise RuntimeError("Set GOOGLE_API_KEY on the server to enable real rendering")
    if not isinstance(garments, list) or not 1 <= len(garments) <= 4:
        raise ValueError("Select one to four garments")
    parts = [
        {
            "text": (
                "Create one photorealistic, full-body fashion lookbook image. The first image is the person; "
                "all subsequent images are garments. Dress the same person in every selected garment, preserving "
                "their face, body proportions, garment colors, graphics, and cut. Show the entire person head to shoes, "
                "standing front-facing against a plain white studio background. Do not invent extra garments. "
                "This is a visual styling preview, not an exact fit or size measurement."
            )
        },
        _image_part(avatar),
    ]
    parts.extend(_image_part(value) for value in garments)
    body = json.dumps(
        {"contents": [{"parts": parts}], "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "2:3", "imageSize": "1K"}}}
    ).encode()
    url = "https://generativelanguage.googleapis.com/v1/models/" + urllib.parse.quote(model, safe="") + ":generateContent"
    started = time.monotonic()
    raw = _request(url, body, {"Content-Type": "application/json", "x-goog-api-key": os.environ["GOOGLE_API_KEY"]}, timeout=180)
    elapsed_ms = round((time.monotonic() - started) * 1000)
    result = json.loads(raw)
    for candidate in result.get("candidates", []):
        for part in candidate.get("content", {}).get("parts", []):
            image = part.get("inlineData") or part.get("inline_data")
            if image and image.get("data"):
                return {
                    "image": "data:" + (image.get("mimeType") or image.get("mime_type") or "image/png") + ";base64," + image["data"],
                    "provider": "gemini",
                    "model": model,
                    "elapsed_ms": elapsed_ms,
                    "usage": result.get("usageMetadata", {}),
                }
    raise RuntimeError("Image model returned no render")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "web"), **kwargs)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        # Prevent stale cached HTML/CSS/JS/SVG across local dev server restarts
        if not any(h.lower().startswith(b"cache-control:") for h in getattr(self, "_headers_buffer", [])):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def translate_path(self, path):
        url_path = urllib.parse.urlparse(path).path
        if re.fullmatch(r"/uploads/[a-f0-9]{32}\.(jpg|png|webp)", url_path):
            return str(UPLOAD_DIR / url_path.rsplit("/", 1)[-1])
        return super().translate_path(path)

    def list_directory(self, path):
        self.send_error(403, "Directory listing is disabled")
        return None

    def _is_https(self):
        return (self.headers.get("X-Forwarded-Proto") or "").lower() == "https"

    def send_json(self, status, payload, cookie=None):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(data)

    def send_binary(self, status, data, content_type, cache_control="public, max-age=86400", extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(data)

    def current_user(self):
        return auth.user_from_cookie(self.headers.get("Cookie"))

    def require_auth(self):
        user = self.current_user()
        if user:
            return user
        self.send_json(401, {"error": "Log in required"})
        return None

    def require_seller(self):
        user = self.current_user()
        if user and user["role"] in {"seller", "admin"}:
            return user
        db.log_audit("access.denied", user, self.path, "Seller studio access required")
        self.send_json(403 if user else 401, {"error": "Seller or admin access required"})
        return None

    def require_admin(self):
        user = self.current_user()
        if user and user["role"] == "admin":
            return True
        db.log_audit("access.denied", user, self.path, "Admin panel access required")
        self.send_json(403 if user else 401, {"error": "Admin access required"})
        return False

    def same_origin(self):
        origin = self.headers.get("Origin")
        if origin:
            parsed = urllib.parse.urlparse(origin)
            expected = self.headers.get("Host", "")
            if parsed.scheme in {"http", "https"} and parsed.netloc == expected:
                return True
            self.send_json(403, {"error": "Cross-origin request blocked"})
            return False
        sec_site = (self.headers.get("Sec-Fetch-Site") or "").lower()
        if sec_site in {"cross-site"}:
            self.send_json(403, {"error": "Cross-site request blocked"})
            return False
        return True

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length < 1 or length > MAX_BODY:
            raise ValueError("Request is too large or empty")
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        return payload

    def _path_parts(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed, [urllib.parse.unquote(part) for part in parsed.path.strip("/").split("/") if part]

    def do_GET(self):
        parsed, parts = self._path_parts()
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/me":
            user = self.current_user()
            extra = {}
            if user:
                extra["wardrobe_count"] = len(db.list_wardrobe(user["id"]))
                extra["orders_count"] = len(db.list_orders(user_id=user["id"]))
            return self.send_json(200, {"user": user, **extra})

        if path == "/api/me/orders":
            user = self.require_auth()
            if not user:
                return
            return self.send_json(200, {"orders": db.list_orders(user_id=user["id"])})

        if path == "/api/me/wardrobe":
            user = self.require_auth()
            if not user:
                return
            saved = db.list_wardrobe(user["id"])
            catalog_by_id = {item["listing_id"]: item for item in load_catalog()}
            result = []
            for entry in saved:
                item = catalog_by_id.get(entry["listing_id"])
                available = bool(item and item.get("visible"))
                try:
                    outfit_ids = json.loads(entry.get("outfit") or "null")
                except (TypeError, ValueError):
                    outfit_ids = None
                if not isinstance(outfit_ids, list):
                    outfit_ids = None
                outfit_items = []
                if outfit_ids:
                    for oid in outfit_ids:
                        row = catalog_by_id.get(oid)
                        if row and row.get("visible"):
                            outfit_items.append(public_catalog_item(row))
                result.append({
                    **entry,
                    "outfit": outfit_ids,
                    "outfit_items": outfit_items,
                    "available": available,
                    "item": public_catalog_item(item) if available else None,
                })
            return self.send_json(200, {"items": result})

        if path == "/api/config":
            return self.send_json(
                200,
                {
                    "image_model": {"enabled": bool(os.getenv("GOOGLE_API_KEY")), "model": MODEL, "max_garments": 4},
                    "server_bg_removal": True,
                    "opencv_cutout": cutout.has_opencv(),
                    "demo_mode": auth.demo_accounts_enabled(),
                    "categories": list(VALID_CATEGORIES),
                },
            )

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "cutout":
            listing_id = parts[2]
            item = next((row for row in load_catalog() if row["listing_id"] == listing_id), None)
            user = self.current_user()
            if not item or (not item.get("visible") and not (user and _can_manage_item(item, user))):
                return self.send_json(404, {"error": "Cutout not found"})
            try:
                img_bytes, mime = get_or_build_cutout(item)
                return self.send_binary(200, img_bytes, mime)
            except ValueError as err:
                return self.send_json(400, {"error": str(err)})
            except FileNotFoundError:
                return self.send_json(404, {"error": "Source garment photo not found"})
            except Exception:
                return self.send_json(502, {"error": "Could not build garment cutout"})

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "fitted":
            listing_id = parts[2]
            item = next((row for row in load_catalog() if row["listing_id"] == listing_id), None)
            user = self.current_user()
            if not item or (not item.get("visible") and not (user and _can_manage_item(item, user))):
                return self.send_json(404, {"error": "Fitted preview not found"})
            body_size = str(qs.get("body", ["M"])[0]).strip().upper()
            try:
                measurements = _measurement_params(qs)
                arm_override = None
                if qs.get("arm"):
                    try:
                        arm_override = max(0.0, min(30.0, float(str(qs["arm"][0]))))
                    except (TypeError, ValueError):
                        raise ValueError("arm must be a number between 0 and 30")
                img_bytes, mime, pose = get_or_build_fitted(item, body_size=body_size, measurements=measurements, arm_override=arm_override)
                return self.send_binary(
                    200,
                    img_bytes,
                    mime,
                    extra_headers={"X-Fitz-Arm-Angle": f"{float(pose.get('arm_angle', 0.0)):.1f}"},
                )
            except ValueError as err:
                return self.send_json(400, {"error": str(err)})
            except FileNotFoundError:
                return self.send_json(404, {"error": "Source garment photo not found"})
            except Exception:
                return self.send_json(502, {"error": "Could not fit garment onto mannequin"})

        if path == "/api/catalog":
            items = [public_catalog_item(item) for item in load_catalog() if item.get("visible")]
            query = qs.get("q", [""])[0].strip().lower()
            category = qs.get("category", [""])[0].strip().lower()
            brand = qs.get("brand", [""])[0].strip().lower()
            size = qs.get("size", [""])[0].strip().upper()
            sort = qs.get("sort", ["featured"])[0].strip().lower()
            if query:
                items = [
                    i for i in items
                    if query in (
                        f"{i.get('item_name','')} {i.get('brand','')} {i.get('category','')} {i.get('subcategory','')} {i.get('color','')} {i.get('description','')}"
                    ).lower()
                ]
            if category and category != "all":
                alias = {"tops": "top", "bottoms": "bottom", "accessories": "accessory", "shoes": "footwear"}.get(category, category)
                items = [i for i in items if i["category"].lower() == alias]
            if brand:
                items = [i for i in items if brand in str(i.get("brand") or "").lower()]
            if size in {"S", "M", "L"}:
                items = [i for i in items if i["sizes"].get(size, 0) > 0]
            if sort == "price_asc":
                items.sort(key=lambda i: float(i.get("price") or 0))
            elif sort == "price_desc":
                items.sort(key=lambda i: float(i.get("price") or 0), reverse=True)
            elif sort == "newest":
                items.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
            return self.send_json(200, {"items": items})

        if len(parts) == 3 and parts[0] == "api" and parts[1] == "catalog":
            listing_id = parts[2]
            item = next((row for row in load_catalog() if row["listing_id"] == listing_id), None)
            user = self.current_user()
            if not item or (not item.get("visible") and not (user and _can_manage_item(item, user))):
                return self.send_json(404, {"error": "Product not found"})
            return self.send_json(200, {"item": public_catalog_item(item)})

        if path == "/api/samples":
            return self.send_json(200, {"items": SAMPLES})

        if path == "/api/search":
            query = qs.get("q", [""])[0][:100]
            try:
                page = max(0, min(10, int(qs.get("page", ["0"])[0])))
            except ValueError:
                return self.send_json(400, {"error": "Page must be a number"})
            try:
                return self.send_json(200, {"items": search_grailed(query, page), "page": page, "source": "Grailed"})
            except Exception:
                return self.send_json(502, {"error": "Live Grailed search is temporarily unavailable"})

        # Seller Studio routes (seller or admin)
        if path == "/api/seller/catalog":
            user = self.require_seller()
            if not user:
                return
            all_items = load_catalog()
            mine = all_items if user["role"] == "admin" else [i for i in all_items if _can_manage_item(i, user)]
            return self.send_json(200, {"items": enrich_catalog_with_analytics(mine)})

        if path == "/api/seller/orders":
            user = self.require_seller()
            if not user:
                return
            if user["role"] == "admin":
                orders = db.list_orders()
            else:
                my_ids = [i["listing_id"] for i in load_catalog() if _can_manage_item(i, user)]
                orders = db.list_orders(seller_id=user["id"], seller_email=user["email"], listing_ids=my_ids)
            return self.send_json(200, {"orders": orders})

        if path == "/api/seller/analytics":
            user = self.require_seller()
            if not user:
                return
            all_items = load_catalog()
            mine = all_items if user["role"] == "admin" else [i for i in all_items if _can_manage_item(i, user)]
            if user["role"] == "admin":
                orders = db.list_orders()
            else:
                orders = db.list_orders(
                    seller_id=user["id"],
                    seller_email=user["email"],
                    listing_ids=[i["listing_id"] for i in mine],
                )
            summary, enriched = summarize_analytics(mine, orders)
            return self.send_json(200, {"summary": summary, "items": enriched})

        # Admin Panel routes (admin only)
        if path == "/api/admin/catalog":
            if not self.require_admin():
                return
            return self.send_json(200, {"items": enrich_catalog_with_analytics(load_catalog())})

        if path == "/api/admin/overview":
            if not self.require_admin():
                return
            all_items = load_catalog()
            orders = db.list_orders()
            users = auth.list_users()
            summary, enriched = summarize_analytics(all_items, orders)
            role_counts = {
                "shopper": sum(1 for u in users if u["role"] == "shopper"),
                "seller": sum(1 for u in users if u["role"] == "seller"),
                "admin": sum(1 for u in users if u["role"] == "admin"),
            }
            # Prioritize live items and items with real engagement before inactive drafts
            top_items = sorted(
                enriched,
                key=lambda i: (
                    int(bool(i.get("visible"))),
                    i["analytics"]["purchases"],
                    i["analytics"]["tryons"],
                    i["analytics"]["purchase_clicks"],
                ),
                reverse=True,
            )[:8]
            return self.send_json(
                200,
                {
                    "summary": {**summary, "users_total": len(users), "roles": role_counts},
                    "top_items": top_items,
                    "recent_orders": orders[:8],
                    "recent_audit": db.list_audit_log(10),
                },
            )

        if path == "/api/admin/users":
            if not self.require_admin():
                return
            users = auth.list_users()
            all_items = load_catalog()
            for u in users:
                u["product_count"] = sum(
                    1
                    for i in all_items
                    if i.get("owner_id") == u["id"]
                    or (i.get("owner_email") or "").lower() == u["email"].lower()
                )
            return self.send_json(200, {"users": users})

        if path == "/api/admin/orders":
            if not self.require_admin():
                return
            return self.send_json(200, {"orders": db.list_orders()})

        if path == "/api/admin/audit":
            if not self.require_admin():
                return
            try:
                limit = int(qs.get("limit", ["60"])[0])
            except ValueError:
                limit = 60
            return self.send_json(200, {"entries": db.list_audit_log(limit)})

        if path == "/favicon.ico":
            fav = ROOT / "web" / "favicon.svg"
            if fav.exists():
                return self.send_binary(200, fav.read_bytes(), "image/svg+xml")
        if path.startswith("/api/"):
            return self.send_json(404, {"error": "API route not found"})
        if path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        if not self.same_origin():
            return
        parsed, parts = self._path_parts()
        path = parsed.path
        try:
            if path == "/api/signup":
                payload = self.read_json()
                requested_role = str(payload.get("role") or "shopper").strip().lower()
                if requested_role not in {"shopper", "seller"}:
                    raise ValueError("Public signup supports shopper or seller accounts only")
                user = auth.create_user(
                    payload.get("email"),
                    payload.get("password"),
                    role=requested_role,
                    display_name=payload.get("display_name", ""),
                    brand_name=payload.get("brand_name", ""),
                )
                token, user = auth.login(payload.get("email"), payload.get("password"))
                db.log_audit("user.signup", user, str(user["id"]), f"Signed up as {requested_role}")
                return self.send_json(201, {"user": user}, auth.session_cookie(token, secure=self._is_https()))

            if path == "/api/login":
                payload = self.read_json()
                token, user = auth.login(payload.get("email"), payload.get("password"))
                db.log_audit("user.login", user, str(user["id"]), f"Logged in ({user['role']})")
                return self.send_json(200, {"user": user}, auth.session_cookie(token, secure=self._is_https()))

            if path == "/api/logout":
                user = self.current_user()
                auth.logout(self.headers.get("Cookie"))
                if user:
                    db.log_audit("user.logout", user, str(user["id"]), "Logged out")
                return self.send_json(200, {"ok": True}, auth.clear_cookie(secure=self._is_https()))

            if path == "/api/events":
                payload = self.read_json()
                user = self.current_user()
                event_type = str(payload.get("event_type") or "").strip()
                if event_type not in {"view", "tryon", "save", "purchase_click"}:
                    raise ValueError("Event type must be view, tryon, save, or purchase_click")
                listing_id = str(payload.get("listing_id") or "").strip()
                if not listing_id or len(listing_id) > 100:
                    raise ValueError("Valid listing_id is required")
                if not any(row["listing_id"] == listing_id for row in load_catalog()):
                    raise ValueError("Listing not found")
                size = payload.get("size")
                if size not in (None, "", "S", "M", "L"):
                    raise ValueError("Invalid size value")
                meta = payload.get("metadata")
                if meta is not None and len(json.dumps(meta)) > 2048:
                    raise ValueError("Event metadata too large")
                db.record_event(
                    listing_id,
                    event_type,
                    user_id=user["id"] if user else None,
                    size=size or None,
                    metadata=meta,
                )
                return self.send_json(201, {"ok": True})

            if path == "/api/orders":
                payload = self.read_json()
                user = self.current_user()
                order, item = place_order(payload, user=user)
                db.log_audit(
                    "order.created",
                    user,
                    order["order_code"],
                    f"{order['item_name']} ({order['size']} x{order['quantity']}) ${order['total_price']:.2f}",
                )
                return self.send_json(201, {"order": order, "item": public_catalog_item(item)})

            if path == "/api/me/wardrobe":
                user = self.require_auth()
                if not user:
                    return
                payload = self.read_json()
                listing_id = str(payload.get("listing_id") or "").strip()
                catalog = load_catalog()
                item = next((row for row in catalog if row["listing_id"] == listing_id and row.get("visible")), None)
                if not item:
                    raise ValueError("Item not found in catalog")
                outfit = None
                if payload.get("outfit") is not None:
                    raw_outfit = payload.get("outfit")
                    if not isinstance(raw_outfit, list) or not all(isinstance(x, str) for x in raw_outfit):
                        raise ValueError("Outfit must be a list of listing IDs")
                    seen = []
                    for oid in raw_outfit:
                        oid = oid.strip()
                        if oid and oid not in seen:
                            seen.append(oid)
                    if len(seen) > 6:
                        raise ValueError("An outfit can include at most 6 pieces")
                    for oid in seen:
                        row = next((r for r in catalog if r["listing_id"] == oid), None)
                        if not row or not row.get("visible"):
                            raise ValueError("Every outfit piece must be a live catalog item")
                    outfit = seen or None
                entry, is_new = db.save_wardrobe_item(
                    user["id"],
                    listing_id,
                    size=str(payload.get("size") or "")[:8],
                    mannequin_size=str(payload.get("mannequin_size") or user.get("mannequin") or "M")[:4],
                    note=str(payload.get("note") or ""),
                    outfit=outfit,
                )
                return self.send_json(201 if is_new else 200, {"entry": entry, "created": is_new})

            if path == "/api/render":
                user = self.require_auth()
                if not user:
                    return
                payload = self.read_json()
                return self.send_json(200, render_gemini(payload.get("avatar"), payload.get("garments")))

            # Seller Studio POST routes (seller or admin)
            if path.startswith("/api/seller/"):
                user = self.require_seller()
                if not user:
                    return
                if path == "/api/seller/preview-cutout":
                    payload = self.read_json()
                    img_val = payload.get("image")
                    if not isinstance(img_val, str) or not img_val.startswith("data:image/"):
                        raise ValueError("Upload a JPEG, PNG, or WebP image")
                    tol = max(12, min(90, int(payload.get("tolerance", 40))))
                    raw, _ = _load_image(img_val)
                    res = cutout.extract_garment_cutout(raw, tolerance=tol)
                    encoded = "data:" + res["mime"] + ";base64," + base64.b64encode(res["data"]).decode()
                    return self.send_json(
                        200,
                        {
                            "image": encoded,
                            "cleaned": res["cleaned"],
                            "processor": res["processor"],
                            "confidence": res["confidence"],
                            "fg_ratio": res["fg_ratio"],
                            "width": res["width"],
                            "height": res["height"],
                        },
                    )
                if path == "/api/seller/preview-fitted":
                    payload = self.read_json()
                    img_val = payload.get("image")
                    if not isinstance(img_val, str) or not img_val.startswith("data:image/"):
                        raise ValueError("Upload a JPEG, PNG, or WebP image")
                    tol = max(12, min(90, int(payload.get("tolerance", 40))))
                    remove_bg = _parse_bool(payload.get("remove_bg"), default=True)
                    category = canonical_category(payload.get("category"), payload.get("item_name"))
                    item_name = str(payload.get("item_name") or "")[:160]
                    body_size = str(payload.get("body_size") or "M").strip().upper()
                    measurements = auth.validate_measurements(payload.get("measurements")) if payload.get("measurements") is not None else None
                    raw, _ = _load_image(img_val)
                    if remove_bg:
                        res = cutout.extract_garment_cutout(raw, tolerance=tol)
                        cut_bytes = res["data"]
                    else:
                        cut_bytes = raw
                    fitted_bytes, mime, pose = fitting.fit_garment_with_pose(
                        cut_bytes, category=category, item_name=item_name, body_size=body_size, measurements=measurements
                    )
                    encoded = "data:" + mime + ";base64," + base64.b64encode(fitted_bytes).decode()
                    return self.send_json(
                        200,
                        {"image": encoded, "category": category, "body_size": body_size, "measurements": measurements, "arm_angle": pose.get("arm_angle", 0.0)},
                    )
                if path == "/api/seller/items":
                    item = create_catalog_item(self.read_json(), actor=user)
                    db.log_audit("product.create", user, item["listing_id"], f"Created {item['item_name']}")
                    return self.send_json(201, {"item": _with_asset_urls(item)})
                if len(parts) == 5 and parts[2] == "items" and parts[4] == "upload":
                    listing_id = parts[3]
                    payload = self.read_json()
                    item = upload_item_image(
                        listing_id,
                        payload.get("image"),
                        actor=user,
                        remove_bg=_parse_bool(payload.get("remove_bg"), default=False),
                    )
                    db.log_audit("product.upload_photo", user, listing_id, f"Added photo to {item['item_name']}")
                    return self.send_json(200, {"item": _with_asset_urls(item)})
                if len(parts) == 5 and parts[2] == "items" and parts[4] == "clean-cover":
                    listing_id = parts[3]
                    payload = self.read_json() if int(self.headers.get("Content-Length", "0")) > 0 else {}
                    tol = max(12, min(90, int(payload.get("tolerance", 40))))
                    item, res = bake_clean_cover(listing_id, actor=user, tolerance=tol)
                    db.log_audit("product.clean_cover", user, listing_id, f"Cleaned cover ({res['processor']}, {res['confidence']})")
                    return self.send_json(200, {"item": _with_asset_urls(item), "processor": res["processor"], "confidence": res["confidence"]})
                if len(parts) == 5 and parts[2] == "items" and parts[4] == "fetch-photos":
                    listing_id = parts[3]
                    item = fetch_grailed_photos(listing_id, actor=user)
                    return self.send_json(200, {"item": _with_asset_urls(item)})
                return self.send_json(404, {"error": "Not found"})

            # Admin Panel POST routes (admin only)
            if path.startswith("/api/admin/"):
                if not self.require_admin():
                    return
                actor = self.current_user()
                if path == "/api/admin/items":
                    item = create_catalog_item(self.read_json(), actor=actor)
                    db.log_audit("product.create", actor, item["listing_id"], f"Admin created {item['item_name']}")
                    return self.send_json(201, {"item": item})
                if path == "/api/admin/import":
                    res = import_catalog()
                    db.log_audit("catalog.import", actor, "grailed", f"Imported {res['imported']} items")
                    return self.send_json(200, res)
                if path == "/api/admin/users":
                    payload = self.read_json()
                    created = auth.create_user(
                        payload.get("email"),
                        payload.get("password"),
                        role=str(payload.get("role") or "shopper").strip().lower(),
                        display_name=payload.get("display_name", ""),
                        brand_name=payload.get("brand_name", ""),
                    )
                    db.log_audit("user.create", actor, str(created["id"]), f"Created {created['email']} ({created['role']})")
                    return self.send_json(201, {"user": created})
                if len(parts) == 5 and parts[2] == "items" and parts[4] == "upload":
                    listing_id = parts[3]
                    payload = self.read_json()
                    item = upload_item_image(
                        listing_id,
                        payload.get("image"),
                        actor=actor,
                        remove_bg=_parse_bool(payload.get("remove_bg"), default=False),
                    )
                    db.log_audit("product.upload_photo", actor, listing_id, f"Added photo to {item['item_name']}")
                    return self.send_json(200, {"item": item})
                if len(parts) == 5 and parts[2] == "items" and parts[4] == "fetch-photos":
                    listing_id = parts[3]
                    return self.send_json(200, {"item": fetch_grailed_photos(listing_id, actor=actor)})
                return self.send_json(404, {"error": "Not found"})

            return self.send_json(404, {"error": "Not found"})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            self.send_json(400, {"error": str(exc)})
        except urllib.error.HTTPError as exc:
            self.send_json(502, {"error": "Upstream provider returned HTTP " + str(exc.code)})
        except Exception:
            self.send_json(502, {"error": "Upstream or internal processing error"})

    def do_PATCH(self):
        if not self.same_origin():
            return
        parsed, parts = self._path_parts()
        path = parsed.path
        try:
            if path == "/api/me/mannequin":
                user = self.current_user()
                if not user:
                    return self.send_json(401, {"error": "Log in to save your mannequin"})
                payload = self.read_json()
                updated = auth.set_mannequin(user["id"], payload.get("size"), payload.get("measurements"))
                db.log_audit("profile.mannequin", user, str(user["id"]), f"size={updated['mannequin']} measurements={updated['measurements']}")
                return self.send_json(200, {"user": updated})

            if path.startswith("/api/seller/"):
                user = self.require_seller()
                if not user:
                    return
                if len(parts) == 4 and parts[2] == "items":
                    listing_id = parts[3]
                    changes = self.read_json()
                    item = update_catalog_item(listing_id, changes, actor=user)
                    db.log_audit("product.update", user, listing_id, f"Updated {', '.join(sorted(changes.keys()))}")
                    return self.send_json(200, {"item": _with_asset_urls(item)})
                if len(parts) == 4 and parts[2] == "orders":
                    order_id = parts[3]
                    order = change_order_status(order_id, str(self.read_json().get("status") or ""), user)
                    return self.send_json(200, {"order": order})
                return self.send_json(404, {"error": "Not found"})

            if path.startswith("/api/admin/"):
                if not self.require_admin():
                    return
                actor = self.current_user()
                if len(parts) == 4 and parts[2] == "items":
                    listing_id = parts[3]
                    changes = self.read_json()
                    item = update_catalog_item(listing_id, changes, actor=actor)
                    db.log_audit("product.update", actor, listing_id, f"Admin updated {', '.join(sorted(changes.keys()))}")
                    return self.send_json(200, {"item": _with_asset_urls(item)})
                if len(parts) == 4 and parts[2] == "users":
                    user_id = int(parts[3])
                    payload = self.read_json()
                    updated = auth.update_user(
                        user_id,
                        role=payload.get("role"),
                        brand_name=payload.get("brand_name"),
                        display_name=payload.get("display_name"),
                        acting_user_id=actor["id"],
                    )
                    db.log_audit("user.update", actor, str(user_id), f"Role={updated['role']} Brand={updated['brand_name']}")
                    return self.send_json(200, {"user": updated})
                if len(parts) == 4 and parts[2] == "orders":
                    order_id = parts[3]
                    order = change_order_status(order_id, str(self.read_json().get("status") or ""), actor)
                    return self.send_json(200, {"order": order})
                return self.send_json(404, {"error": "Not found"})

            return self.send_json(404, {"error": "Not found"})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception:
            self.send_json(502, {"error": "Internal processing error"})

    def do_DELETE(self):
        if not self.same_origin():
            return
        parsed, parts = self._path_parts()
        path = parsed.path
        try:
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "me" and parts[2] == "wardrobe":
                user = self.require_auth()
                if not user:
                    return
                removed = db.remove_wardrobe_item(user["id"], parts[3])
                return self.send_json(200, {"removed": removed})

            if len(parts) == 4 and parts[0] == "api" and parts[1] == "seller" and parts[2] == "items":
                user = self.require_seller()
                if not user:
                    return
                removed = delete_catalog_item(parts[3], actor=user)
                db.log_audit("product.delete", user, parts[3], f"Deleted {removed['item_name']}")
                return self.send_json(200, {"deleted": removed["listing_id"]})

            if path.startswith("/api/admin/"):
                if not self.require_admin():
                    return
                actor = self.current_user()
                if len(parts) == 4 and parts[2] == "items":
                    removed = delete_catalog_item(parts[3], actor=actor)
                    db.log_audit("product.delete", actor, parts[3], f"Admin deleted {removed['item_name']}")
                    return self.send_json(200, {"deleted": removed["listing_id"]})
                if len(parts) == 4 and parts[2] == "users":
                    target_id = int(parts[3])
                    removed = auth.delete_user(target_id, acting_user_id=actor["id"])
                    db.log_audit("user.delete", actor, str(target_id), f"Deleted {removed['email']} ({removed['role']})")
                    return self.send_json(200, {"deleted": target_id})
                return self.send_json(404, {"error": "Not found"})

            return self.send_json(404, {"error": "Not found"})
        except PermissionError as exc:
            self.send_json(403, {"error": str(exc)})
        except (ValueError, KeyError) as exc:
            self.send_json(400, {"error": str(exc)})
        except Exception:
            self.send_json(502, {"error": "Internal processing error"})


def bootstrap_accounts():
    db.init_db()
    auth.bootstrap_demo_shopper()
    seller = auth.bootstrap_demo_seller()
    admin = auth.bootstrap_admin()
    return seller, admin


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8000"))
    seller, admin = bootstrap_accounts()
    if auth.demo_accounts_enabled():
        print("Demo shopper: shopper@tryonfitz.demo / DemoShopper123", flush=True)
    if seller:
        print("Demo seller:  " + seller[0] + " / " + seller[1], flush=True)
    if admin:
        print("Demo admin:   " + admin[0] + " / " + admin[1], flush=True)
    print("TryOn Fitz (Issued Error): http://localhost:" + str(port), flush=True)
    ThreadingHTTPServer((os.getenv("HOST", "127.0.0.1"), port), Handler).serve_forever()
