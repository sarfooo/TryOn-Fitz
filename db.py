"""SQLite persistence layer for TryOn Fitz (users, sessions, orders, analytics, wardrobe, audit)."""

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("FITZ_DATA_DIR", str(ROOT / "data")))
DB_FILE = DATA_DIR / "fitz.db"
DB_LOCK = threading.RLock()


def utc_now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def get_connection():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_FILE), timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db():
    with DB_LOCK:
        conn = get_connection()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT UNIQUE NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '',
                    brand_name TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL CHECK(role IN ('shopper', 'seller', 'admin')),
                    mannequin TEXT NOT NULL DEFAULT 'M' CHECK(mannequin IN ('S', 'M', 'L')),
                    measurements TEXT,
                    salt BLOB NOT NULL,
                    password_hash BLOB NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    expires_at INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    id TEXT PRIMARY KEY,
                    order_code TEXT UNIQUE NOT NULL,
                    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                    buyer_email TEXT NOT NULL,
                    buyer_name TEXT NOT NULL,
                    shipping_address TEXT NOT NULL,
                    listing_id TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    item_image TEXT NOT NULL DEFAULT '',
                    seller_id INTEGER,
                    seller_email TEXT NOT NULL DEFAULT '',
                    brand_name TEXT NOT NULL DEFAULT '',
                    size TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 1,
                    unit_price REAL NOT NULL,
                    total_price REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'confirmed'
                        CHECK(status IN ('confirmed', 'processing', 'shipped', 'cancelled')),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS analytics_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    listing_id TEXT NOT NULL,
                    event_type TEXT NOT NULL
                        CHECK(event_type IN ('view', 'tryon', 'save', 'purchase_click', 'purchase')),
                    user_id INTEGER,
                    size TEXT,
                    metadata TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_analytics_listing
                    ON analytics_events(listing_id, event_type);

                CREATE TABLE IF NOT EXISTS wardrobe_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    listing_id TEXT NOT NULL,
                    size TEXT NOT NULL DEFAULT '',
                    mannequin_size TEXT NOT NULL DEFAULT 'M',
                    note TEXT NOT NULL DEFAULT '',
                    outfit TEXT,
                    created_at TEXT NOT NULL,
                    UNIQUE(user_id, listing_id)
                );

                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor_id INTEGER,
                    actor_email TEXT NOT NULL DEFAULT '',
                    actor_role TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    target_id TEXT NOT NULL DEFAULT '',
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            # Migrate pre-measurements databases (Sprint 03 mannequin body profile)
            user_cols = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
            if "measurements" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN measurements TEXT")
            # Migrate pre-outfit databases (Sprint 03 full-look wardrobe saves)
            wardrobe_cols = {row[1] for row in conn.execute("PRAGMA table_info(wardrobe_items)").fetchall()}
            if "outfit" not in wardrobe_cols:
                conn.execute("ALTER TABLE wardrobe_items ADD COLUMN outfit TEXT")
            conn.commit()
        finally:
            conn.close()


def record_event(listing_id, event_type, user_id=None, size=None, metadata=None):
    if event_type not in {"view", "tryon", "save", "purchase_click", "purchase"}:
        raise ValueError("Invalid event type")
    listing_id = str(listing_id or "").strip()
    if not listing_id:
        raise ValueError("Listing ID is required")
    init_db()
    meta_json = json.dumps(metadata) if metadata is not None else None
    with DB_LOCK:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO analytics_events (listing_id, event_type, user_id, size, metadata, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (listing_id, event_type, user_id, size, meta_json, utc_now()),
            )
            conn.commit()
        finally:
            conn.close()


def analytics_by_listing(listing_ids=None):
    init_db()
    with DB_LOCK:
        conn = get_connection()
        try:
            if listing_ids is not None:
                ids = list(listing_ids)
                if not ids:
                    return {}
                placeholders = ",".join("?" for _ in ids)
                rows = conn.execute(
                    f"""
                    SELECT listing_id, event_type, COUNT(*) AS cnt
                    FROM analytics_events
                    WHERE listing_id IN ({placeholders})
                    GROUP BY listing_id, event_type
                    """,
                    ids,
                ).fetchall()
                rev_rows = conn.execute(
                    f"""
                    SELECT listing_id,
                           COUNT(*) AS order_count,
                           COALESCE(SUM(quantity), 0) AS units_sold,
                           COALESCE(SUM(total_price), 0.0) AS revenue
                    FROM orders
                    WHERE status != 'cancelled' AND listing_id IN ({placeholders})
                    GROUP BY listing_id
                    """,
                    ids,
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT listing_id, event_type, COUNT(*) AS cnt
                    FROM analytics_events
                    GROUP BY listing_id, event_type
                    """
                ).fetchall()
                rev_rows = conn.execute(
                    """
                    SELECT listing_id,
                           COUNT(*) AS order_count,
                           COALESCE(SUM(quantity), 0) AS units_sold,
                           COALESCE(SUM(total_price), 0.0) AS revenue
                    FROM orders
                    WHERE status != 'cancelled'
                    GROUP BY listing_id
                    """
                ).fetchall()
        finally:
            conn.close()

    stats = {}
    def ensure(lid):
        return stats.setdefault(
            lid,
            {
                "views": 0,
                "tryons": 0,
                "saves": 0,
                "purchase_clicks": 0,
                "purchases": 0,
                "units_sold": 0,
                "revenue": 0.0,
            },
        )

    mapping = {
        "view": "views",
        "tryon": "tryons",
        "save": "saves",
        "purchase_click": "purchase_clicks",
        "purchase": "purchases",
    }
    for row in rows:
        bucket = ensure(row["listing_id"])
        key = mapping.get(row["event_type"])
        if key:
            bucket[key] = int(row["cnt"])
    for row in rev_rows:
        bucket = ensure(row["listing_id"])
        bucket["purchases"] = int(row["order_count"])
        bucket["units_sold"] = int(row["units_sold"])
        bucket["revenue"] = round(float(row["revenue"]), 2)
    # Ensure cancelled-only purchase events do not inflate active purchase count
    active_ids = {row["listing_id"] for row in rev_rows}
    for lid, bucket in stats.items():
        if lid not in active_ids:
            bucket["purchases"] = 0
    return stats


def create_order(
    *,
    user_id,
    buyer_email,
    buyer_name,
    shipping_address,
    item,
    size,
    quantity,
):
    init_db()
    order_id = "ord-" + uuid4().hex[:12]
    order_code = "IE-" + uuid4().hex[:6].upper()
    unit_price = round(float(item.get("price") or 0), 2)
    total_price = round(unit_price * quantity, 2)
    now = utc_now()
    with DB_LOCK:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO orders (
                    id, order_code, user_id, buyer_email, buyer_name, shipping_address,
                    listing_id, item_name, item_image, seller_id, seller_email, brand_name,
                    size, quantity, unit_price, total_price, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?)
                """,
                (
                    order_id,
                    order_code,
                    user_id,
                    buyer_email,
                    buyer_name,
                    shipping_address,
                    item["listing_id"],
                    item["item_name"],
                    item.get("image") or "",
                    item.get("owner_id"),
                    item.get("owner_email") or "",
                    item.get("brand") or item.get("source") or "",
                    size,
                    quantity,
                    unit_price,
                    total_price,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO analytics_events (listing_id, event_type, user_id, size, metadata, created_at)
                VALUES (?, 'purchase', ?, ?, ?, ?)
                """,
                (
                    item["listing_id"],
                    user_id,
                    size,
                    json.dumps({"order_code": order_code, "quantity": quantity, "total_price": total_price}),
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            return dict(row)
        finally:
            conn.close()


def list_orders(*, user_id=None, seller_id=None, seller_email=None, listing_ids=None):
    init_db()
    clauses = []
    params = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    if seller_id is not None or seller_email or listing_ids is not None:
        sub = []
        if seller_id is not None:
            sub.append("seller_id = ?")
            params.append(seller_id)
        if seller_email:
            sub.append("LOWER(seller_email) = LOWER(?)")
            params.append(seller_email)
        if listing_ids:
            placeholders = ",".join("?" for _ in listing_ids)
            sub.append(f"listing_id IN ({placeholders})")
            params.extend(listing_ids)
        if not sub:
            return []
        clauses.append("(" + " OR ".join(sub) + ")")
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with DB_LOCK:
        conn = get_connection()
        try:
            rows = conn.execute(
                f"SELECT * FROM orders{where} ORDER BY created_at DESC",
                params,
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()


def get_order(order_id):
    init_db()
    with DB_LOCK:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


ALLOWED_ORDER_TRANSITIONS = {
    "confirmed": {"confirmed", "processing", "shipped", "cancelled"},
    "processing": {"processing", "shipped", "cancelled"},
    "shipped": {"shipped"},
    "cancelled": {"cancelled"},
}


def update_order_status(order_id, status, force=False):
    if status not in {"confirmed", "processing", "shipped", "cancelled"}:
        raise ValueError("Status must be confirmed, processing, shipped, or cancelled")
    init_db()
    with DB_LOCK:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not row:
                raise ValueError("Order not found")
            previous = row["status"]
            if not force and status not in ALLOWED_ORDER_TRANSITIONS.get(previous, set()):
                raise ValueError(f"Cannot change order status from {previous} to {status}")
            conn.execute("UPDATE orders SET status = ? WHERE id = ?", (status, order_id))
            conn.commit()
            updated = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            return dict(updated), previous
        finally:
            conn.close()


def list_wardrobe(user_id):
    init_db()
    with DB_LOCK:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM wardrobe_items WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()


def save_wardrobe_item(user_id, listing_id, size="", mannequin_size="M", note="", outfit=None):
    init_db()
    now = utc_now()
    outfit_json = json.dumps(outfit) if isinstance(outfit, list) and outfit else None
    with DB_LOCK:
        conn = get_connection()
        try:
            existing = conn.execute(
                "SELECT id FROM wardrobe_items WHERE user_id = ? AND listing_id = ?",
                (user_id, listing_id),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE wardrobe_items
                    SET size = ?, mannequin_size = ?, note = ?, outfit = ?, created_at = ?
                    WHERE id = ?
                    """,
                    (size or "", mannequin_size or "M", (note or "")[:200], outfit_json, now, existing["id"]),
                )
                is_new = False
            else:
                conn.execute(
                    """
                    INSERT INTO wardrobe_items (user_id, listing_id, size, mannequin_size, note, outfit, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, listing_id, size or "", mannequin_size or "M", (note or "")[:200], outfit_json, now),
                )
                is_new = True
            if is_new:
                conn.execute(
                    """
                    INSERT INTO analytics_events (listing_id, event_type, user_id, size, metadata, created_at)
                    VALUES (?, 'save', ?, ?, NULL, ?)
                    """,
                    (listing_id, user_id, size or None, now),
                )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM wardrobe_items WHERE user_id = ? AND listing_id = ?",
                (user_id, listing_id),
            ).fetchone()
            return dict(row), is_new
        finally:
            conn.close()


def remove_wardrobe_item(user_id, listing_id):
    init_db()
    with DB_LOCK:
        conn = get_connection()
        try:
            cur = conn.execute(
                "DELETE FROM wardrobe_items WHERE user_id = ? AND listing_id = ?",
                (user_id, listing_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def log_audit(action, actor=None, target_id="", detail=""):
    init_db()
    actor_id = actor.get("id") if isinstance(actor, dict) else None
    actor_email = (actor.get("email") if isinstance(actor, dict) else "") or ""
    actor_role = (actor.get("role") if isinstance(actor, dict) else "") or "anonymous"
    with DB_LOCK:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO audit_log (actor_id, actor_email, actor_role, action, target_id, detail, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (actor_id, actor_email, actor_role, str(action)[:80], str(target_id or "")[:120], str(detail or "")[:400], utc_now()),
            )
            conn.commit()
        finally:
            conn.close()


def list_audit_log(limit=60):
    init_db()
    limit = max(1, min(200, int(limit)))
    with DB_LOCK:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()
