"""SQLite-backed accounts, roles (shopper, seller, admin), and sessions for TryOn Fitz."""

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from http.cookies import SimpleCookie

import db

SESSION_SECONDS = 7 * 24 * 60 * 60
SIZES = {"S", "M", "L"}
ROLES = {"shopper", "seller", "admin"}

# Sprint 03: mannequin body measurements (centimeters) with sane adult ranges
MEASUREMENT_RANGES = {
    "height": (100.0, 230.0),
    "chest": (50.0, 180.0),
    "waist": (40.0, 170.0),
    "hip": (50.0, 190.0),
}


def validate_measurements(value):
    """Validate a measurements object ({height, chest, waist, hip} in cm). Returns cleaned dict or None."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("Measurements must be an object")
    cleaned = {}
    for key, val in value.items():
        k = str(key).strip().lower()
        if k not in MEASUREMENT_RANGES:
            raise ValueError("Unknown measurement field: " + str(key))
        if isinstance(val, bool):
            raise ValueError("Measurements must be numbers (cm)")
        try:
            num = float(val)
        except (TypeError, ValueError):
            raise ValueError("Measurements must be numbers (cm)")
        lo, hi = MEASUREMENT_RANGES[k]
        if not lo <= num <= hi:
            raise ValueError(f"{k} must be between {lo:.0f} and {hi:.0f} cm")
        cleaned[k] = round(num, 1)
    return cleaned


def _parse_measurements(raw):
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def session_cookie(token, secure=False):
    parts = [f"fitz_session={token}", "HttpOnly", "SameSite=Lax", "Path=/", f"Max-Age={SESSION_SECONDS}"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def clear_cookie(secure=False):
    parts = ["fitz_session=", "HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=0"]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 240000)


def _public_user(row):
    if row is None:
        return None
    return {
        "id": row["id"],
        "email": row["email"],
        "display_name": row["display_name"],
        "brand_name": row["brand_name"],
        "role": row["role"],
        "mannequin": row["mannequin"],
        "measurements": _parse_measurements(row["measurements"]) if "measurements" in row.keys() else None,
        "created_at": row["created_at"],
    }


def _cookie_token(header):
    cookie = SimpleCookie()
    try:
        cookie.load(header or "")
    except Exception:
        return None
    morsel = cookie.get("fitz_session")
    return morsel.value if morsel else None


def create_user(email, password, role="shopper", display_name="", brand_name=""):
    email = str(email or "").strip().lower()
    if not email or "@" not in email or "." not in email.split("@", 1)[-1] or len(email) > 254:
        raise ValueError("Enter a valid email address")
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("Password must be at least 8 characters")
    if len(password) > 128:
        raise ValueError("Password must be at most 128 characters")
    if role not in ROLES:
        raise ValueError("Invalid account role")
    display_name = str(display_name or "").strip()[:80]
    brand_name = str(brand_name or "").strip()[:80]
    if role == "seller" and not brand_name:
        brand_name = display_name or email.split("@", 1)[0].upper()

    db.init_db()
    salt = os.urandom(16)
    pw_hash = _password_hash(password, salt)
    now = db.utc_now()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO users (email, display_name, brand_name, role, mannequin, salt, password_hash, created_at)
                    VALUES (?, ?, ?, ?, 'M', ?, ?, ?)
                    """,
                    (email, display_name, brand_name, role, salt, pw_hash, now),
                )
                conn.commit()
            except sqlite3.IntegrityError:
                raise ValueError("This email is already in use")
            row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
            return _public_user(row)
        finally:
            conn.close()


def get_user(user_id):
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return _public_user(row)
        finally:
            conn.close()


def get_user_by_email(email):
    email = str(email or "").strip().lower()
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            return _public_user(row)
        finally:
            conn.close()


def list_users():
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            rows = conn.execute(
                """
                SELECT u.*,
                       (SELECT COUNT(*) FROM orders o WHERE o.user_id = u.id) AS order_count,
                       (SELECT COUNT(*) FROM wardrobe_items w WHERE w.user_id = u.id) AS wardrobe_count
                FROM users u
                ORDER BY
                    CASE u.role WHEN 'admin' THEN 0 WHEN 'seller' THEN 1 ELSE 2 END,
                    u.id ASC
                """
            ).fetchall()
            result = []
            for row in rows:
                user = _public_user(row)
                user["order_count"] = int(row["order_count"])
                user["wardrobe_count"] = int(row["wardrobe_count"])
                result.append(user)
            return result
        finally:
            conn.close()


def update_user(user_id, *, role=None, brand_name=None, display_name=None, acting_user_id=None):
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise ValueError("User not found")
            new_role = row["role"]
            if role is not None:
                if role not in ROLES:
                    raise ValueError("Role must be shopper, seller, or admin")
                if acting_user_id is not None and int(user_id) == int(acting_user_id) and role != row["role"]:
                    raise ValueError("You cannot change your own active session role")
                if row["role"] == "admin" and role != "admin":
                    admin_count = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'"
                    ).fetchone()["cnt"]
                    if admin_count <= 1:
                        raise ValueError("Cannot demote the last remaining admin")
                new_role = role
            new_brand = row["brand_name"] if brand_name is None else str(brand_name).strip()[:80]
            new_display = row["display_name"] if display_name is None else str(display_name).strip()[:80]
            conn.execute(
                "UPDATE users SET role = ?, brand_name = ?, display_name = ? WHERE id = ?",
                (new_role, new_brand, new_display, user_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return _public_user(updated)
        finally:
            conn.close()


def delete_user(user_id, acting_user_id=None):
    if acting_user_id is not None and int(user_id) == int(acting_user_id):
        raise ValueError("You cannot delete your own active account")
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not row:
                raise ValueError("User not found")
            if row["role"] == "admin":
                admin_count = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'"
                ).fetchone()["cnt"]
                if admin_count <= 1:
                    raise ValueError("Cannot delete the last remaining admin")
            conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            conn.commit()
            return _public_user(row)
        finally:
            conn.close()


def login(email, password):
    email = str(email or "").strip().lower()
    if not isinstance(password, str) or len(password) > 128:
        raise ValueError("Email or password is incorrect.")
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if (
                not row
                or not isinstance(password, str)
                or not hmac.compare_digest(_password_hash(password, row["salt"]), row["password_hash"])
            ):
                raise ValueError("Email or password is incorrect.")
            token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(token.encode()).hexdigest()
            now_ts = int(time.time())
            conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now_ts,))
            conn.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (token_hash, row["id"], now_ts + SESSION_SECONDS, db.utc_now()),
            )
            conn.commit()
            return token, _public_user(row)
        finally:
            conn.close()


def user_from_cookie(header):
    token = _cookie_token(header)
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            row = conn.execute(
                """
                SELECT s.expires_at, u.*
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ?
                """,
                (token_hash,),
            ).fetchone()
            if not row:
                return None
            if int(row["expires_at"]) <= int(time.time()):
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                conn.commit()
                return None
            return _public_user(row)
        finally:
            conn.close()


def logout(header):
    token = _cookie_token(header)
    if not token:
        return
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            conn.commit()
        finally:
            conn.close()


def set_mannequin(user_id, size=None, measurements=None):
    """Save the mannequin profile: quick size (S/M/L) and/or custom body measurements (cm)."""
    if size is None and measurements is None:
        raise ValueError("Provide a mannequin size or measurements to update")
    if size is not None and size not in SIZES:
        raise ValueError("Choose S, M, or L")
    cleaned = validate_measurements(measurements)
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            sets = []
            params = []
            if size is not None:
                sets.append("mannequin = ?")
                params.append(size)
            if measurements is not None:
                sets.append("measurements = ?")
                params.append(json.dumps(cleaned) if cleaned else None)
            params.append(user_id)
            cur = conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                raise ValueError("Account no longer exists")
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return _public_user(row)
        finally:
            conn.close()


def demo_accounts_enabled():
    flag = os.getenv("FITZ_DEMO_ACCOUNTS", "1").strip().lower()
    return flag not in {"0", "false", "no", "off"}


def bootstrap_admin():
    db.init_db()
    with db.DB_LOCK:
        conn = db.get_connection()
        try:
            existing = conn.execute("SELECT email FROM users WHERE role = 'admin' LIMIT 1").fetchone()
            if existing:
                return None
        finally:
            conn.close()
    email = os.getenv("FITZ_ADMIN_EMAIL", "admin@tryonfitz.local")
    env_pw = os.getenv("FITZ_ADMIN_PASSWORD")
    if env_pw:
        password = env_pw
    elif demo_accounts_enabled():
        password = "DemoAdmin123"
    else:
        password = secrets.token_urlsafe(18)
    create_user(email, password, role="admin", display_name="Platform Admin", brand_name="ISSUED ERROR")
    return email, password


def bootstrap_demo_seller():
    if not demo_accounts_enabled() and not os.getenv("FITZ_SELLER_PASSWORD"):
        return None
    email = os.getenv("FITZ_SELLER_EMAIL", "seller@issuederror.demo")
    password = os.getenv("FITZ_SELLER_PASSWORD") or "DemoSeller123"
    db.init_db()
    if not get_user_by_email(email):
        create_user(email, password, role="seller", display_name="McCoy Aryee", brand_name="ISSUED ERROR")
        return email, password
    return None


def bootstrap_demo_shopper():
    if not demo_accounts_enabled():
        return
    email = "shopper@tryonfitz.demo"
    db.init_db()
    if not get_user_by_email(email):
        create_user(email, "DemoShopper123", role="shopper", display_name="Riley Demo")
