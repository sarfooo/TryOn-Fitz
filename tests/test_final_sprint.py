"""End-to-end, cutout, and security regression tests for Final Sprint."""

import base64
import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import auth
import db
import server

try:
    from PIL import Image
except ImportError:
    Image = None


def make_test_garment_data_url():
    if Image is not None:
        img = Image.new("RGB", (60, 60), (255, 255, 255))
        for y in range(15, 45):
            for x in range(15, 45):
                img.putpixel((x, y), (20, 20, 22))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        raw = buf.getvalue()
    else:
        raw = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def make_textured_floor_garment_data_url():
    """Simulate a dark jacket photographed flat-lay on warm striped hardwood flooring."""
    if Image is None:
        return make_test_garment_data_url()
    img = Image.new("RGB", (180, 180), (145, 100, 60))
    px = img.load()
    for y in range(180):
        plank = (y // 20) % 2
        for x in range(180):
            grain = ((x * 3 + y * 7) % 17) - 8
            base_r = 152 if plank else 136
            base_g = 108 if plank else 92
            base_b = 64 if plank else 50
            px[x, y] = (
                max(0, min(255, base_r + grain)),
                max(0, min(255, base_g + grain)),
                max(0, min(255, base_b + grain)),
            )
    # Dark navy jacket silhouette in center
    for y in range(42, 138):
        for x in range(52, 128):
            px[x, y] = (24, 38, 66)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class FinalSprintEndToEndTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self._patches = [
            patch.object(db, "DB_FILE", root / "fitz.db"),
            patch.object(server, "CATALOG_FILE", root / "catalog.json"),
            patch.object(server, "CATALOG_SEED_FILE", root / "seed.json"),
            patch.object(server, "UPLOAD_DIR", root / "uploads"),
        ]
        for p in self._patches:
            p.start()
        db.init_db()
        server.bootstrap_accounts()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    def req(self, path, method="GET", payload=None, cookie=None, return_headers=False):
        data = json.dumps(payload).encode() if payload is not None else None
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=15) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                set_cookie = resp.headers.get("Set-Cookie")
                parsed = json.loads(raw) if "application/json" in ctype else raw
                if return_headers:
                    return resp.status, parsed, set_cookie, dict(resp.headers.items())
                return resp.status, parsed, set_cookie
        except urllib.error.HTTPError as err:
            try:
                raw = err.read()
                ctype = err.headers.get("Content-Type", "")
                parsed = json.loads(raw) if "application/json" in ctype else raw
                if return_headers:
                    return err.code, parsed, err.headers.get("Set-Cookie"), dict(err.headers.items())
                return err.code, parsed, err.headers.get("Set-Cookie")
            finally:
                err.close()

    def login_as(self, email, password):
        status, body, set_cookie = self.req("/api/login", "POST", {"email": email, "password": password})
        self.assertEqual(status, 200, body)
        cookie = set_cookie.split(";", 1)[0]
        return cookie, body["user"]

    def test_static_pages_security_headers_and_uploads_listing_forbidden(self):
        for page in ("/", "/seller.html", "/admin.html", "/tryon.html", "/wardrobe.html", "/account.html", "/styles.css"):
            status, body, _, headers = self.req(page, return_headers=True)
            self.assertEqual(status, 200, f"Expected 200 on {page}")
            self.assertTrue(len(body) > 100)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(headers.get("Referrer-Policy"), "same-origin")
        server.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        status, _, _ = self.req("/uploads/")
        self.assertIn(status, (403, 404))

    def test_rbac_validation_and_public_privacy_projection(self):
        # Public signup cannot self-escalate to admin or exceed password cap
        status, _, _ = self.req("/api/signup", "POST", {"email": "evil@example.com", "password": "password123", "role": "admin"})
        self.assertEqual(status, 400)
        status, _, _ = self.req("/api/signup", "POST", {"email": "longpw@example.com", "password": "x" * 200})
        self.assertEqual(status, 400)

        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        admin_cookie, _ = self.login_as("admin@tryonfitz.local", "DemoAdmin123")

        # Shopper blocked from both Seller and Admin APIs
        self.assertEqual(self.req("/api/seller/catalog", cookie=shopper_cookie)[0], 403)
        self.assertEqual(self.req("/api/admin/overview", cookie=shopper_cookie)[0], 403)

        # Seller allowed in Seller Studio, blocked from Admin Panel
        self.assertEqual(self.req("/api/seller/catalog", cookie=seller_cookie)[0], 200)
        self.assertEqual(self.req("/api/admin/users", cookie=seller_cookie)[0], 403)

        # Create item with raw Grailed-style dotted category
        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "IE Heavyweight Shell Jacket",
                "brand": "ISSUED ERROR",
                "price": 140,
                "category": "outerwear.light_jackets",
                "image": make_test_garment_data_url(),
                "sizes": {"S": 2, "M": 3, "L": 1},
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201)
        listing_id = created["item"]["listing_id"]

        # Zero / negative prices rejected consistently on PATCH too
        self.assertEqual(
            self.req(f"/api/seller/items/{listing_id}", "PATCH", {"price": 0}, cookie=seller_cookie)[0],
            400,
        )

        # Public endpoints strip owner PII and project normalized category + cutout_url
        status, pub_list, _ = self.req("/api/catalog")
        self.assertEqual(status, 200)
        pub_item = next(i for i in pub_list["items"] if i["listing_id"] == listing_id)
        self.assertNotIn("owner_email", pub_item)
        self.assertNotIn("owner_id", pub_item)
        self.assertEqual(pub_item["category"], "Outerwear")
        # cutout_url carries a ?v= cache-buster; the route path must match exactly
        self.assertEqual(urllib.parse.urlparse(pub_item["cutout_url"]).path, f"/api/cutout/{listing_id}")

        status, pub_detail, _ = self.req(f"/api/catalog/{listing_id}")
        self.assertEqual(status, 200)
        self.assertNotIn("owner_email", pub_detail["item"])
        self.assertEqual(urllib.parse.urlparse(pub_detail["item"]["cutout_url"]).path, f"/api/cutout/{listing_id}")

        # Second seller cannot modify first seller's product
        status, _, set_cookie = self.req(
            "/api/signup",
            "POST",
            {"email": "otherbrand@example.com", "password": "password123", "role": "seller", "brand_name": "OTHER"},
        )
        self.assertEqual(status, 201)
        other_seller_cookie = set_cookie.split(";", 1)[0]

        self.assertEqual(
            self.req(f"/api/seller/items/{listing_id}", "PATCH", {"price": 1}, cookie=other_seller_cookie)[0],
            403,
        )
        self.assertEqual(
            self.req(f"/api/seller/items/{listing_id}", "DELETE", cookie=other_seller_cookie)[0],
            403,
        )

        # Admin sees everything and audit log captured denied attempts
        status, audit, _ = self.req("/api/admin/audit", cookie=admin_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(any(e["action"] == "access.denied" for e in audit["entries"]))

    def test_upload_tryon_save_purchase_state_machine_and_analytics_e2e(self):
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")
        admin_cookie, _ = self.login_as("admin@tryonfitz.local", "DemoAdmin123")

        # 1. Seller uploads a new garment with solid white bg + remove_bg=True
        status, res, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "ISSUED ERROR Boxy Tee",
                "brand": "ISSUED ERROR",
                "category": "Top",
                "color": "Washed Black",
                "description": "420gsm heavyweight cotton",
                "price": 68.00,
                "sizes": {"S": 2, "M": 3, "L": 1},
                "store_url": "https://issuederror.com/products/boxy-tee",
                "visible": True,
                "remove_bg": True,
                "image": make_test_garment_data_url(),
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201, res)
        item = res["item"]
        listing_id = item["listing_id"]
        self.assertTrue(item["image"].startswith("/uploads/"))

        # Verify uploaded image is served over HTTP AND background was cleaned if Pillow is present
        img_status, img_bytes, _ = self.req(item["image"])
        self.assertEqual(img_status, 200)
        if Image is not None:
            loaded = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
            self.assertEqual(loaded.getpixel((0, 0))[3], 0, "Corner backdrop should be transparent")
            cx, cy = loaded.width // 2, loaded.height // 2
            self.assertEqual(loaded.getpixel((cx, cy))[3], 255, "Garment center should remain opaque")

        # 2. Shopper sees it in public catalog & single-item endpoint (Try-On loads this)
        status, catalog, _ = self.req("/api/catalog?category=top&q=boxy")
        self.assertEqual(status, 200)
        self.assertEqual([i["listing_id"] for i in catalog["items"]], [listing_id])

        status, detail, _ = self.req(f"/api/catalog/{listing_id}")
        self.assertEqual(status, 200)
        self.assertEqual(detail["item"]["brand"], "ISSUED ERROR")

        # 3. Shopper tries it on & saves to My Wardrobe
        self.assertEqual(
            self.req("/api/events", "POST", {"listing_id": listing_id, "event_type": "tryon", "size": "M"}, cookie=shopper_cookie)[0],
            201,
        )
        self.assertEqual(
            self.req("/api/me/wardrobe", "POST", {"listing_id": listing_id, "size": "M"}, cookie=shopper_cookie)[0],
            201,
        )
        status, wardrobe, _ = self.req("/api/me/wardrobe", cookie=shopper_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(len(wardrobe["items"]), 1)

        # 4. Shopper completes simulated "Purchase" #1 (size M, qty 2)
        status, purchase, _ = self.req(
            "/api/orders",
            "POST",
            {
                "listing_id": listing_id,
                "size": "M",
                "quantity": 2,
                "buyer_name": "Riley Demo",
                "buyer_email": "shopper@tryonfitz.demo",
                "shipping_address": "1000 Morris Ave, Union, NJ 07083",
            },
            cookie=shopper_cookie,
        )
        self.assertEqual(status, 201, purchase)
        order1 = purchase["order"]
        self.assertEqual(order1["total_price"], 136.0)
        self.assertEqual(purchase["item"]["sizes"]["M"], 1)

        # Exceeding remaining stock is cleanly rejected
        status, err, _ = self.req(
            "/api/orders",
            "POST",
            {
                "listing_id": listing_id,
                "size": "M",
                "quantity": 2,
                "buyer_name": "Riley Demo",
                "buyer_email": "shopper@tryonfitz.demo",
                "shipping_address": "1000 Morris Ave, Union, NJ 07083",
            },
            cookie=shopper_cookie,
        )
        self.assertEqual(status, 400)
        self.assertIn("Only 1 left", err["error"])

        # 5. State machine: confirmed -> processing -> shipped (terminal)
        status, proc, _ = self.req(f"/api/seller/orders/{order1['id']}", "PATCH", {"status": "processing"}, cookie=seller_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(proc["order"]["status"], "processing")

        status, shipped, _ = self.req(f"/api/seller/orders/{order1['id']}", "PATCH", {"status": "shipped"}, cookie=seller_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(shipped["order"]["status"], "shipped")

        # Shipped order is terminal and cannot be cancelled
        status, bad_transition, _ = self.req(f"/api/seller/orders/{order1['id']}", "PATCH", {"status": "cancelled"}, cookie=seller_cookie)
        self.assertEqual(status, 400)
        self.assertIn("Cannot change order status", bad_transition["error"])

        # 6. Order #2 (size S, qty 1) -> cancel restores stock AND is excluded from analytics
        status, p2, _ = self.req(
            "/api/orders",
            "POST",
            {
                "listing_id": listing_id,
                "size": "S",
                "quantity": 1,
                "buyer_name": "Riley Demo",
                "buyer_email": "shopper@tryonfitz.demo",
                "shipping_address": "1000 Morris Ave, Union, NJ 07083",
            },
            cookie=shopper_cookie,
        )
        self.assertEqual(status, 201)
        order2 = p2["order"]
        self.assertEqual(p2["item"]["sizes"]["S"], 1)

        status, cancelled, _ = self.req(f"/api/seller/orders/{order2['id']}", "PATCH", {"status": "cancelled"}, cookie=seller_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(cancelled["order"]["status"], "cancelled")
        _, refreshed_detail, _ = self.req(f"/api/catalog/{listing_id}")
        self.assertEqual(refreshed_detail["item"]["sizes"]["S"], 2)

        # Cancelled order is terminal and cannot be reopened
        self.assertEqual(
            self.req(f"/api/seller/orders/{order2['id']}", "PATCH", {"status": "confirmed"}, cookie=seller_cookie)[0],
            400,
        )

        # Seller analytics counts only the active order (#1), NOT cancelled order (#2)
        status, analytics, _ = self.req("/api/seller/analytics", cookie=seller_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(analytics["summary"]["tryons"], 1)
        self.assertEqual(analytics["summary"]["saves"], 1)
        self.assertEqual(analytics["summary"]["orders_count"], 1)
        self.assertEqual(analytics["summary"]["revenue"], 136.0)
        row = next(r for r in analytics["items"] if r["listing_id"] == listing_id)
        self.assertEqual(row["analytics"]["purchases"], 1)

        # 7. Admin overview, user management & product deletion + upload cleanup
        status, overview, _ = self.req("/api/admin/overview", cookie=admin_cookie)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(overview["summary"]["users_total"], 3)
        self.assertTrue(len(overview["recent_orders"]) >= 2)
        self.assertTrue(len(overview["recent_audit"]) >= 1)

        status, new_user, _ = self.req(
            "/api/admin/users",
            "POST",
            {"email": "newbrand@example.com", "password": "password123", "role": "seller", "brand_name": "KIN"},
            cookie=admin_cookie,
        )
        self.assertEqual(status, 201)
        uid = new_user["user"]["id"]
        self.assertEqual(self.req(f"/api/admin/users/{uid}", "PATCH", {"role": "shopper"}, cookie=admin_cookie)[0], 200)
        self.assertEqual(self.req(f"/api/admin/users/{uid}", "DELETE", cookie=admin_cookie)[0], 200)

        upload_path = server.UPLOAD_DIR / item["image"].rsplit("/", 1)[-1]
        self.assertTrue(upload_path.exists())
        status, _, _ = self.req(f"/api/seller/items/{listing_id}", "DELETE", cookie=seller_cookie)
        self.assertEqual(status, 200)
        self.assertFalse(upload_path.exists())

    def test_cutout_preview_cached_route_and_clean_cover(self):
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        textured = make_textured_floor_garment_data_url()

        # Live OpenCV GrabCut preview endpoint strips textured floor background
        status, preview, _ = self.req(
            "/api/seller/preview-cutout",
            "POST",
            {"image": textured, "tolerance": 42},
            cookie=seller_cookie,
        )
        self.assertEqual(status, 200, preview)
        self.assertTrue(preview["cleaned"])
        self.assertTrue(preview["image"].startswith("data:image/png;base64,"))
        if Image is not None:
            raw_out = base64.b64decode(preview["image"].split(",", 1)[1])
            im = Image.open(io.BytesIO(raw_out)).convert("RGBA")
            self.assertEqual(im.getpixel((0, 0))[3], 0, "Textured floor corner must be removed")
            self.assertGreater(im.getpixel((im.width // 2, im.height // 2))[3], 200, "Garment center must survive")

        # Create listing with original photo (remove_bg=False) and test /api/cutout/<id> + clean-cover
        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "Textured Floor Jacket",
                "brand": "ISSUED ERROR",
                "price": 195,
                "category": "Outerwear",
                "image": textured,
                "remove_bg": False,
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201)
        lid = created["item"]["listing_id"]
        orig_url = created["item"]["image"]

        c_status, c_bytes, _ = self.req(f"/api/cutout/{lid}")
        self.assertEqual(c_status, 200)
        self.assertTrue(c_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(any((server.UPLOAD_DIR / "cutouts").glob("*.png")))

        # Bake clean cover saves a new transparent PNG as the cover photo
        b_status, baked, _ = self.req(f"/api/seller/items/{lid}/clean-cover", "POST", {}, cookie=seller_cookie)
        self.assertEqual(b_status, 200, baked)
        self.assertNotEqual(baked["item"]["image"], orig_url)
        self.assertTrue(baked["item"]["image"].endswith(".png"))

        # Fitted endpoint warps outerwear onto 720x1240 mannequin torso/sleeves and caches on disk
        f_status, f_bytes, _ = self.req(f"/api/fitted/{lid}?body=M")
        self.assertEqual(f_status, 200)
        self.assertTrue(f_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(any((server.UPLOAD_DIR / "fitted").glob("*.png")))
        if Image is not None:
            fim = Image.open(io.BytesIO(f_bytes)).convert("RGBA")
            self.assertEqual(fim.size, (720, 1240))

    def test_anatomical_fitting_zones_for_pants_shoes_and_short_sleeve_tops(self):
        """Regression: pants fit on legs, shoes fit on BOTH individual feet (never torso), tees never misclassified as shorts."""
        if Image is None:
            self.skipTest("Pillow required for pixel zone assertions")
        import numpy as np
        import fitting

        # 1. Synthetic footwear cutout (horizontal shoe on transparent canvas)
        shoe = Image.new("RGBA", (220, 100), (0, 0, 0, 0))
        for y in range(25, 92):
            for x in range(15, 205):
                # Taper toe on left (x < 75), taller heel on right (x > 140)
                if x < 75 and y < 52:
                    continue
                shoe.putpixel((x, y), (200, 35, 35, 255))
        buf = io.BytesIO()
        shoe.save(buf, format="PNG")
        shoe_fitted, _ = fitting.fit_garment_to_mannequin(buf.getvalue(), category="footwear.hitop_sneakers", item_name="Speedcat OG", body_size="M")
        arr = np.array(Image.open(io.BytesIO(shoe_fitted)).convert("RGBA"))
        alpha = arr[:, :, 3] > 120
        self.assertEqual(alpha[:900, :].sum(), 0, "Shoes must NEVER render on torso/legs")
        self.assertGreater(alpha[1060:1200, 180:355].sum(), 800, "Left shoe must sit on left foot")
        self.assertGreater(alpha[1060:1200, 365:540].sum(), 800, "Right shoe must sit on right foot")
        self.assertEqual(alpha[1060:1200, 355:365].sum(), 0, "Left and right shoes must be distinct on each foot")

        # 2. Synthetic jeans cutout (waistband + 2 separate legs)
        jeans = Image.new("RGBA", (200, 360), (0, 0, 0, 0))
        for y in range(10, 120):
            for x in range(30, 170):
                jeans.putpixel((x, y), (36, 40, 48, 255))
        for y in range(120, 345):
            for x in range(24, 88):
                jeans.putpixel((x, y), (36, 40, 48, 255))
            for x in range(112, 176):
                jeans.putpixel((x, y), (36, 40, 48, 255))
        buf2 = io.BytesIO()
        jeans.save(buf2, format="PNG")
        jeans_fitted, _ = fitting.fit_garment_to_mannequin(buf2.getvalue(), category="bottoms.denim", item_name="Acne Mic Raven Jeans", body_size="M")
        j_arr = np.array(Image.open(io.BytesIO(jeans_fitted)).convert("RGBA"))
        j_alpha = j_arr[:, :, 3] > 120
        self.assertEqual(j_alpha[:520, :].sum(), 0, "Pants must NEVER render on upper torso")
        self.assertGreater(j_alpha[700:1100, 240:355].sum(), 5000, "Left pant leg must cover left leg")
        self.assertGreater(j_alpha[700:1100, 365:480].sum(), 5000, "Right pant leg must cover right leg")

        # 3. Short-sleeve tee with raw Grailed category 'tops.short_sleeve_shirts' MUST fit on upper torso, NOT pelvis/shorts!
        tee = Image.new("RGBA", (260, 260), (0, 0, 0, 0))
        for y in range(20, 105):
            for x in range(15, 245):
                tee.putpixel((x, y), (230, 230, 230, 255))
        for y in range(105, 245):
            for x in range(55, 205):
                tee.putpixel((x, y), (230, 230, 230, 255))
        buf3 = io.BytesIO()
        tee.save(buf3, format="PNG")
        tee_fitted, _ = fitting.fit_garment_to_mannequin(buf3.getvalue(), category="tops.short_sleeve_shirts", item_name="Undercover Graphic T Shirt", body_size="M")
        t_arr = np.array(Image.open(io.BytesIO(tee_fitted)).convert("RGBA"))
        t_alpha = t_arr[:, :, 3] > 120
        self.assertGreater(t_alpha[270:520, 250:470].sum(), 10000, "Short-sleeve tee must fit on chest/torso")
        self.assertEqual(t_alpha[740:, :].sum(), 0, "Short-sleeve tee must NEVER drop onto legs")

        # 4. Seller preview-fitted endpoint works end-to-end
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        p_status, p_body, _ = self.req(
            "/api/seller/preview-fitted",
            "POST",
            {"image": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(), "category": "Footwear", "item_name": "Speedcat", "remove_bg": False},
            cookie=seller_cookie,
        )
        self.assertEqual(p_status, 200, p_body)
        self.assertTrue(p_body["image"].startswith("data:image/png;base64,"))

    def test_security_ssrf_auth_events_and_order_rollback(self):
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")

        # 1. /api/render requires authentication
        status, body, _ = self.req("/api/render", "POST", {"avatar": make_test_garment_data_url(), "garments": [make_test_garment_data_url()]})
        self.assertEqual(status, 401, body)

        # 2. Untrusted remote URL cannot trigger server-side fetch via /api/cutout or /api/render
        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "Untrusted Host Item",
                "brand": "TEST",
                "price": 50,
                "category": "Top",
                "image": "https://attacker.example/ssrf.png",
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201)
        lid = created["item"]["listing_id"]
        with patch.object(server, "_SAFE_IMAGE_OPENER") as mock_opener:
            c_status, _, _ = self.req(f"/api/cutout/{lid}")
            self.assertEqual(c_status, 400)
            mock_opener.open.assert_not_called()

        # 3. /api/events rejects unknown listing, invalid size, and oversized metadata
        self.assertEqual(self.req("/api/events", "POST", {"listing_id": "nonexistent-id", "event_type": "view"})[0], 400)
        self.assertEqual(self.req("/api/events", "POST", {"listing_id": lid, "event_type": "tryon", "size": "XXL"})[0], 400)
        self.assertEqual(
            self.req("/api/events", "POST", {"listing_id": lid, "event_type": "view", "metadata": {"blob": "A" * 3000}})[0],
            400,
        )

        # 4. Order placement rolls back catalog stock if SQLite write fails
        _, before, _ = self.req(f"/api/catalog/{lid}")
        before_m = before["item"]["sizes"]["M"]
        with patch.object(db, "create_order", side_effect=RuntimeError("simulated db outage")):
            status, _, _ = self.req(
                "/api/orders",
                "POST",
                {
                    "listing_id": lid,
                    "size": "M",
                    "quantity": 1,
                    "buyer_name": "Riley Demo",
                    "buyer_email": "shopper@tryonfitz.demo",
                    "shipping_address": "1000 Morris Ave, Union, NJ 07083",
                },
                cookie=shopper_cookie,
            )
            self.assertIn(status, (500, 502))
        _, after, _ = self.req(f"/api/catalog/{lid}")
        self.assertEqual(after["item"]["sizes"]["M"], before_m, "Catalog stock must roll back on DB failure")

    def test_articulated_arm_pose_seed_ownership_and_live_low_stock(self):
        # 1. All live storefront seed pieces belong to the built-in ISSUED ERROR demo seller
        seed_path = Path(__file__).resolve().parent.parent / "data" / "catalog.seed.json"
        seed_items = json.loads(seed_path.read_text(encoding="utf-8"))
        live_seed = [i for i in seed_items if i.get("visible")]
        self.assertGreaterEqual(len(live_seed), 6)
        for item in live_seed:
            self.assertEqual(item.get("owner_email"), "seller@issuederror.demo")

        # 2. Short-sleeve tees articulate arms (>10 deg) while outerwear stays relaxed (0 deg)
        if Image is not None:
            tee_img = Image.new("RGBA", (320, 320), (0, 0, 0, 0))
            px = tee_img.load()
            for y in range(40, 290):
                for x in range(85, 235):
                    px[x, y] = (235, 235, 235, 255)
            # Angled short sleeves extending cleanly out to x=15..85 and x=235..305 in upper torso
            for y in range(45, 135):
                shift = int((y - 45) * 0.45)
                for x in range(max(10, 45 - shift), 86):
                    px[x, y] = (235, 235, 235, 255)
                for x in range(235, min(310, 275 + shift)):
                    px[x, y] = (235, 235, 235, 255)
            buf = io.BytesIO()
            tee_img.save(buf, format="PNG")
            tee_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

            seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
            admin_cookie, _ = self.login_as("admin@tryonfitz.local", "DemoAdmin123")

            st_tee, body_tee, _ = self.req(
                "/api/seller/preview-fitted",
                "POST",
                {"image": tee_url, "category": "Top", "item_name": "Graphic Tee", "remove_bg": False},
                cookie=seller_cookie,
            )
            self.assertEqual(st_tee, 200, body_tee)
            self.assertGreaterEqual(float(body_tee.get("arm_angle", 0)), 14.0)

            st_out, body_out, _ = self.req(
                "/api/seller/preview-fitted",
                "POST",
                {"image": tee_url, "category": "Outerwear", "item_name": "Shell Jacket", "remove_bg": False},
                cookie=seller_cookie,
            )
            self.assertEqual(st_out, 200, body_out)
            self.assertEqual(float(body_out.get("arm_angle", 99)), 0.0)

            # 3. Verify GET /api/fitted returns X-Fitz-Arm-Angle header and low_stock_count excludes drafts
            _, created, _ = self.req(
                "/api/seller/items",
                "POST",
                {
                    "item_name": "Articulated Graphic Tee",
                    "brand": "ISSUED ERROR",
                    "price": 85,
                    "category": "Top",
                    "image": tee_url,
                    "sizes": {"S": 3, "M": 3, "L": 3},
                    "visible": True,
                },
                cookie=seller_cookie,
            )
            lid = created["item"]["listing_id"]
            f_status, _, _, f_headers = self.req(f"/api/fitted/{lid}?body=M", return_headers=True)
            self.assertEqual(f_status, 200)
            self.assertGreaterEqual(float(f_headers.get("X-Fitz-Arm-Angle", "0")), 14.0)

            # Draft item with 1 unit stock should NOT inflate live low_stock_count
            self.req(
                "/api/seller/items",
                "POST",
                {
                    "item_name": "Hidden Draft Low Stock",
                    "brand": "ISSUED ERROR",
                    "price": 50,
                    "category": "Top",
                    "image": tee_url,
                    "sizes": {"S": 1, "M": 0, "L": 0},
                    "visible": False,
                },
                cookie=seller_cookie,
            )
            _, ov, _ = self.req("/api/admin/overview", cookie=admin_cookie)
            self.assertEqual(ov["summary"]["low_stock_count"], 0)


    def test_wardrobe_and_photo_deletion(self):
        """Sprint 03: wardrobe removal + per-photo gallery deletion with orphan upload cleanup."""
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")

        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "IE Cargo Pants",
                "brand": "ISSUED ERROR",
                "price": 120,
                "category": "Bottom",
                "image": make_test_garment_data_url(),
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201, created)
        lid = created["item"]["listing_id"]
        first_img = created["item"]["image"]

        # Upload a second gallery photo
        status, up, _ = self.req(
            f"/api/seller/items/{lid}/upload",
            "POST",
            {"image": make_test_garment_data_url(), "remove_bg": False},
            cookie=seller_cookie,
        )
        self.assertEqual(status, 200, up)
        self.assertEqual(len(up["item"]["images"]), 2)
        second_img = up["item"]["images"][1]
        second_path = server.UPLOAD_DIR / second_img.rsplit("/", 1)[-1]
        self.assertTrue(second_path.exists())

        # Photo deletion: PATCH images without the second photo removes it AND cleans the orphan file
        status, patched, _ = self.req(f"/api/seller/items/{lid}", "PATCH", {"images": [first_img]}, cookie=seller_cookie)
        self.assertEqual(status, 200, patched)
        self.assertEqual(patched["item"]["images"], [first_img])
        self.assertEqual(patched["item"]["image"], first_img)
        self.assertFalse(second_path.exists(), "Orphaned upload file must be deleted from disk")

        # The last remaining photo cannot be removed
        status, err, _ = self.req(f"/api/seller/items/{lid}", "PATCH", {"images": []}, cookie=seller_cookie)
        self.assertEqual(status, 400)

        # Wardrobe: save -> list -> delete -> gone -> delete again is a no-op
        self.assertEqual(self.req("/api/me/wardrobe", "POST", {"listing_id": lid, "size": "M"}, cookie=shopper_cookie)[0], 201)
        status, wardrobe, _ = self.req("/api/me/wardrobe", cookie=shopper_cookie)
        self.assertEqual(status, 200)
        self.assertEqual([e["listing_id"] for e in wardrobe["items"]], [lid])
        status, removed, _ = self.req(f"/api/me/wardrobe/{lid}", "DELETE", cookie=shopper_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(removed["removed"])
        status, wardrobe2, _ = self.req("/api/me/wardrobe", cookie=shopper_cookie)
        self.assertEqual(wardrobe2["items"], [])
        status, removed2, _ = self.req(f"/api/me/wardrobe/{lid}", "DELETE", cookie=shopper_cookie)
        self.assertEqual(status, 200)
        self.assertFalse(removed2["removed"])

        # Anonymous users cannot touch the wardrobe; other users cannot delete your entries
        self.assertEqual(self.req(f"/api/me/wardrobe/{lid}", "DELETE")[0], 401)
        self.req("/api/me/wardrobe", "POST", {"listing_id": lid}, cookie=shopper_cookie)
        status, other, set_cookie = self.req(
            "/api/signup", "POST", {"email": "second@example.com", "password": "password123", "role": "shopper"}
        )
        self.assertEqual(status, 201)
        other_cookie = set_cookie.split(";", 1)[0]
        status, removed3, _ = self.req(f"/api/me/wardrobe/{lid}", "DELETE", cookie=other_cookie)
        self.assertEqual(status, 200)
        self.assertFalse(removed3["removed"])
        status, wardrobe3, _ = self.req("/api/me/wardrobe", cookie=shopper_cookie)
        self.assertEqual(len(wardrobe3["items"]), 1, "Entry must survive another user's delete attempt")

    def test_mannequin_measurements_profile_and_fit_scaling(self):
        """Sprint 03: body measurements persist per account and change the fitted mannequin render."""
        if Image is None:
            self.skipTest("Pillow required")
        import numpy as np
        import fitting

        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")

        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "IE Box Tee",
                "brand": "ISSUED ERROR",
                "price": 65,
                "category": "Top",
                "image": make_test_garment_data_url(),
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201, created)
        lid = created["item"]["listing_id"]

        # Measurements persist on the account alongside the S/M/L size
        status, body, _ = self.req(
            "/api/me/mannequin",
            "PATCH",
            {"size": "L", "measurements": {"height": 190, "chest": 112, "waist": 95, "hip": 115}},
            cookie=shopper_cookie,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(body["user"]["mannequin"], "L")
        self.assertEqual(body["user"]["measurements"], {"height": 190.0, "chest": 112.0, "waist": 95.0, "hip": 115.0})
        status, me, _ = self.req("/api/me", cookie=shopper_cookie)
        self.assertEqual(me["user"]["measurements"]["chest"], 112.0)

        # Size-only update still works and preserves measurements
        status, body2, _ = self.req("/api/me/mannequin", "PATCH", {"size": "M"}, cookie=shopper_cookie)
        self.assertEqual(status, 200)
        self.assertEqual(body2["user"]["mannequin"], "M")
        self.assertEqual(body2["user"]["measurements"]["hip"], 115.0)

        # Validation: bad size / bad measurement values / anonymous are rejected
        self.assertEqual(self.req("/api/me/mannequin", "PATCH", {"size": "XXL"}, cookie=shopper_cookie)[0], 400)
        self.assertEqual(self.req("/api/me/mannequin", "PATCH", {"measurements": {"chest": 5}}, cookie=shopper_cookie)[0], 400)
        self.assertEqual(self.req("/api/me/mannequin", "PATCH", {"measurements": {"chest": "abc"}}, cookie=shopper_cookie)[0], 400)
        self.assertEqual(self.req("/api/me/mannequin", "PATCH", {"measurements": {"neck": 40}}, cookie=shopper_cookie)[0], 400)
        self.assertEqual(self.req("/api/me/mannequin", "PATCH", {"size": "M"})[0], 401)

        # Fitted render changes with measurements and stays on the 720x1240 mannequin canvas
        f1_status, f1, _, _ = self.req(f"/api/fitted/{lid}?body=M", return_headers=True)
        f2_status, f2, _, _ = self.req(
            f"/api/fitted/{lid}?body=M&height=200&chest=125&waist=105&hip=130", return_headers=True
        )
        self.assertEqual(f1_status, 200)
        self.assertEqual(f2_status, 200)
        a1 = np.array(Image.open(io.BytesIO(f1)).convert("RGBA"))
        a2 = np.array(Image.open(io.BytesIO(f2)).convert("RGBA"))
        self.assertEqual(a1.shape, (1240, 720, 4))
        self.assertEqual(a2.shape, (1240, 720, 4))
        self.assertFalse(np.array_equal(a1, a2), "Custom measurements must change the fitted render")

        # Out-of-range measurement params are rejected
        self.assertEqual(self.req(f"/api/fitted/{lid}?body=M&chest=999")[0], 400)

        # S/M/L size presets alone (no explicit measurements) also resize the fit
        fS_status, fS, _, _ = self.req(f"/api/fitted/{lid}?body=S", return_headers=True)
        self.assertEqual(fS_status, 200)
        aS = np.array(Image.open(io.BytesIO(fS)).convert("RGBA"))
        self.assertFalse(np.array_equal(a1, aS), "Size preset S must render a smaller fit than M")

        # Direct fitting API honors measurements (bigger chest -> wider garment coverage)
        tee = Image.new("RGBA", (260, 260), (0, 0, 0, 0))
        for y in range(20, 245):
            for x in range(55, 205):
                tee.putpixel((x, y), (230, 230, 230, 255))
        for y in range(20, 105):
            for x in range(15, 245):
                tee.putpixel((x, y), (230, 230, 230, 255))
        buf = io.BytesIO()
        tee.save(buf, format="PNG")
        png_m, _, pose_m = fitting.fit_garment_with_pose(
            buf.getvalue(), category="Top", item_name="Tee", body_size="M", measurements={"chest": 130, "height": 190}
        )
        png_d, _, _ = fitting.fit_garment_with_pose(buf.getvalue(), category="Top", item_name="Tee", body_size="M")
        am = np.array(Image.open(io.BytesIO(png_m)).convert("RGBA"))
        ad = np.array(Image.open(io.BytesIO(png_d)).convert("RGBA"))
        self.assertEqual(am.shape, (1240, 720, 4))
        self.assertGreater((am[:, :, 3] > 120).sum(), (ad[:, :, 3] > 120).sum(), "Larger chest must widen the fitted tee")
        self.assertGreaterEqual(float(pose_m.get("arm_angle", 0)), 14.0)

        # Seller can store garment measurements; the public catalog exposes them (no owner PII)
        status, edited, _ = self.req(
            f"/api/seller/items/{lid}", "PATCH", {"measurements": {"length": 68, "chest": 56, "waist": 54}}, cookie=seller_cookie
        )
        self.assertEqual(status, 200, edited)
        status, pub, _ = self.req(f"/api/catalog/{lid}")
        self.assertEqual(pub["item"]["measurements"], {"length": 68, "chest": 56, "waist": 54})
        self.assertNotIn("owner_email", pub["item"])

    def test_product_editing_and_tryon_statistics(self):
        """Sprint 03: seller product editing is reflected publicly; try-on events roll up into stats."""
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")
        admin_cookie, _ = self.login_as("admin@tryonfitz.local", "DemoAdmin123")

        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "IE Draft Hoodie",
                "brand": "ISSUED ERROR",
                "price": 150,
                "category": "Top",
                "image": make_test_garment_data_url(),
                "sizes": {"S": 1, "M": 2, "L": 3},
                "visible": False,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201, created)
        lid = created["item"]["listing_id"]

        # Draft is hidden from the public catalog
        _, pub_list, _ = self.req("/api/catalog")
        self.assertNotIn(lid, [i["listing_id"] for i in pub_list["items"]])

        # Product editing: rename, reprice, restock, publish
        status, edited, _ = self.req(
            f"/api/seller/items/{lid}",
            "PATCH",
            {
                "item_name": "IE Heavyweight Hoodie",
                "price": 175.5,
                "color": "Washed Black",
                "description": "480gsm loopback",
                "sizes": {"S": 5, "M": 5, "L": 5},
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 200, edited)
        status, pub, _ = self.req(f"/api/catalog/{lid}")
        self.assertEqual(pub["item"]["item_name"], "IE Heavyweight Hoodie")
        self.assertEqual(pub["item"]["price"], 175.5)
        self.assertEqual(pub["item"]["sizes"], {"S": 5, "M": 5, "L": 5})
        self.assertEqual(pub["item"]["color"], "Washed Black")

        # Try-on statistics: 3 try-on events (per size) + 1 wardrobe save roll up per item and in totals
        for size in ("S", "M", "L"):
            self.assertEqual(
                self.req("/api/events", "POST", {"listing_id": lid, "event_type": "tryon", "size": size}, cookie=shopper_cookie)[0],
                201,
            )
        self.assertEqual(self.req("/api/me/wardrobe", "POST", {"listing_id": lid, "size": "M"}, cookie=shopper_cookie)[0], 201)

        status, analytics, _ = self.req("/api/seller/analytics", cookie=seller_cookie)
        self.assertEqual(status, 200)
        row = next(r for r in analytics["items"] if r["listing_id"] == lid)
        self.assertEqual(row["analytics"]["tryons"], 3)
        self.assertEqual(row["analytics"]["saves"], 1)
        self.assertEqual(analytics["summary"]["tryons"], 3)
        self.assertEqual(analytics["summary"]["saves"], 1)

        # Admin overview exposes the same try-on totals
        status, overview, _ = self.req("/api/admin/overview", cookie=admin_cookie)
        self.assertEqual(overview["summary"]["tryons"], 3)
        top = next(i for i in overview["top_items"] if i["listing_id"] == lid)
        self.assertEqual(top["analytics"]["tryons"], 3)


    def test_wardrobe_full_outfit_save(self):
        """Sprint 03: Save to Wardrobe stores the whole layered outfit, validated server-side."""
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")
        shopper_cookie, _ = self.login_as("shopper@tryonfitz.demo", "DemoShopper123")
        ids = []
        for name, cat in (("Outfit Tee", "Top"), ("Outfit Jeans", "Bottom"), ("Outfit Sneakers", "Footwear")):
            status, created, _ = self.req(
                "/api/seller/items",
                "POST",
                {
                    "item_name": name,
                    "brand": "ISSUED ERROR",
                    "price": 40,
                    "category": cat,
                    "image": make_test_garment_data_url(),
                    "visible": True,
                },
                cookie=seller_cookie,
            )
            self.assertEqual(status, 201, created)
            ids.append(created["item"]["listing_id"])

        # Save the full 3-piece look as one wardrobe entry
        status, saved, _ = self.req(
            "/api/me/wardrobe",
            "POST",
            {"listing_id": ids[0], "size": "M", "mannequin_size": "M", "outfit": ids},
            cookie=shopper_cookie,
        )
        self.assertEqual(status, 201, saved)
        status, wardrobe, _ = self.req("/api/me/wardrobe", cookie=shopper_cookie)
        entry = next(e for e in wardrobe["items"] if e["listing_id"] == ids[0])
        self.assertEqual(entry["outfit"], ids)
        self.assertEqual([p["listing_id"] for p in entry["outfit_items"]], ids)
        self.assertEqual(len(entry["outfit_items"]), 3)

        # Outfit pieces must be live catalog items
        status, err, _ = self.req(
            "/api/me/wardrobe", "POST", {"listing_id": ids[1], "outfit": [ids[1], "nope"]}, cookie=shopper_cookie
        )
        self.assertEqual(status, 400)
        # At most 6 pieces per look
        self.assertEqual(
            self.req(
                "/api/me/wardrobe", "POST", {"listing_id": ids[1], "outfit": ["a", "b", "c", "d", "e", "f", "g"]}, cookie=shopper_cookie
            )[0],
            400,
        )

        # Re-saving a single piece clears the outfit list
        status, _, _ = self.req("/api/me/wardrobe", "POST", {"listing_id": ids[1]}, cookie=shopper_cookie)
        self.assertEqual(status, 201)
        _, w2, _ = self.req("/api/me/wardrobe", cookie=shopper_cookie)
        e2 = next(e for e in w2["items"] if e["listing_id"] == ids[1])
        self.assertIsNone(e2["outfit"])
        self.assertEqual(e2["outfit_items"], [])

        # Deleting the entry removes the whole look
        status, rem, _ = self.req(f"/api/me/wardrobe/{ids[0]}", "DELETE", cookie=shopper_cookie)
        self.assertEqual(status, 200)
        self.assertTrue(rem["removed"])

    def test_upper_garment_graphic_aspect_ratio_preserved(self):
        """Isotropic torso grid preserves square/circular chest graphics & logos across S/M/L."""
        if Image is None:
            self.skipTest("Pillow required")
        import numpy as np
        from PIL import ImageDraw
        import fitting

        # Synthetic short-sleeve tee with a centered 100x100 square chest graphic
        tee = Image.new("RGBA", (500, 560), (0, 0, 0, 0))
        dt = ImageDraw.Draw(tee)
        dt.rectangle([140, 60, 360, 500], fill=(240, 240, 240, 255))
        dt.ellipse([205, 30, 295, 95], fill=(0, 0, 0, 0))
        dt.polygon([(140, 65), (60, 145), (105, 210), (145, 175)], fill=(240, 240, 240, 255))
        dt.polygon([(360, 65), (440, 145), (395, 210), (355, 175)], fill=(240, 240, 240, 255))
        dt.rectangle([200, 170, 300, 270], fill=(230, 30, 30, 255))
        tee_buf = io.BytesIO()
        tee.save(tee_buf, format="PNG")

        # Synthetic long-sleeve shell jacket with an 80x80 left-chest logo
        jkt = Image.new("RGBA", (560, 560), (0, 0, 0, 0))
        dj = ImageDraw.Draw(jkt)
        dj.rectangle([165, 80, 395, 500], fill=(40, 50, 70, 255))
        dj.rectangle([225, 45, 335, 85], fill=(40, 50, 70, 255))
        dj.polygon([(165, 85), (75, 210), (95, 460), (145, 455), (150, 240), (170, 210)], fill=(40, 50, 70, 255))
        dj.polygon([(395, 85), (485, 210), (465, 460), (415, 455), (410, 240), (390, 210)], fill=(40, 50, 70, 255))
        dj.rectangle([295, 170, 375, 250], fill=(230, 30, 30, 255))
        jkt_buf = io.BytesIO()
        jkt.save(jkt_buf, format="PNG")

        cases = [
            ("tee", tee_buf.getvalue(), "Top", "Graphic Tee", None),
            ("tee_layered", tee_buf.getvalue(), "Top", "Graphic Tee", 0.0),
            ("jacket", jkt_buf.getvalue(), "Outerwear", "Shell Jacket", None),
        ]
        for label, raw, cat, name, arm_ov in cases:
            for sz in ("S", "M", "L"):
                fitted_png, _, _ = fitting.fit_garment_with_pose(
                    raw, category=cat, item_name=name, body_size=sz, arm_override=arm_ov
                )
                arr = np.array(Image.open(io.BytesIO(fitted_png)).convert("RGBA"))
                red = (arr[:, :, 0] > 170) & (arr[:, :, 1] < 80) & (arr[:, :, 2] < 80) & (arr[:, :, 3] > 128)
                ys, xs = np.where(red)
                self.assertGreater(len(xs), 400, f"{label} ({sz}) lost its chest logo")
                aspect = (xs.max() - xs.min() + 1) / float(ys.max() - ys.min() + 1)
                lo = 0.88 if arm_ov is None else 0.84
                hi = 1.12 if arm_ov is None else 1.16
                self.assertGreaterEqual(aspect, lo, f"{label} ({sz}) stretched vertically: aspect={aspect:.3f}")
                self.assertLessEqual(aspect, hi, f"{label} ({sz}) stretched horizontally: aspect={aspect:.3f}")
                if sz == "M" and arm_ov is None:
                    self.assertAlmostEqual(aspect, 1.0, delta=0.05, msg=f"{label} (M) should stay ~1:1")

    def test_admin_self_role_guard_and_versioned_asset_urls(self):
        """Admins cannot demote themselves; seller item updates rotate ?v= cache-busting hashes."""
        admin_cookie, admin_user = self.login_as("admin@tryonfitz.local", "DemoAdmin123")
        seller_cookie, _ = self.login_as("seller@issuederror.demo", "DemoSeller123")

        # Admin self-role change is blocked on the backend
        status, err, _ = self.req(
            f"/api/admin/users/{admin_user['id']}",
            "PATCH",
            {"role": "shopper"},
            cookie=admin_cookie,
        )
        self.assertEqual(status, 400, err)
        self.assertIn("own active session role", err["error"].lower())
        _, me, _ = self.req("/api/me", cookie=admin_cookie)
        self.assertEqual(me["user"]["role"], "admin")

        # Creating & updating an item emits versioned cutout_url / fitted_url that rotate on category change
        status, created, _ = self.req(
            "/api/seller/items",
            "POST",
            {
                "item_name": "IE Cache Version Tee",
                "brand": "ISSUED ERROR",
                "price": 55,
                "category": "Top",
                "image": make_test_garment_data_url(),
                "visible": True,
            },
            cookie=seller_cookie,
        )
        self.assertEqual(status, 201, created)
        lid = created["item"]["listing_id"]
        v1_cutout = created["item"].get("cutout_url", "")
        v1_fitted = created["item"].get("fitted_url", "")
        self.assertIn("?v=", v1_cutout)
        self.assertIn("?v=", v1_fitted)

        status, updated, _ = self.req(
            f"/api/seller/items/{lid}",
            "PATCH",
            {"category": "Outerwear"},
            cookie=seller_cookie,
        )
        self.assertEqual(status, 200, updated)
        v2_fitted = updated["item"].get("fitted_url", "")
        self.assertIn("?v=", v2_fitted)
        self.assertNotEqual(v1_fitted, v2_fitted, "Changing garment category must rotate fitted_url ?v= hash")
        _, pub, _ = self.req(f"/api/catalog/{lid}")
        self.assertEqual(pub["item"]["fitted_url"], v2_fitted)


if __name__ == "__main__":
    unittest.main()
