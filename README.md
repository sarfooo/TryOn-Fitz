# TryOn Fitz × ISSUED ERROR

A full-stack virtual fitting room and storefront built for CPS 4301 (Team 8) in the monochrome brutalist-luxury aesthetic of [issuederror.com](https://issuederror.com/). Includes a filterable shopper catalog, interactive S/M/L mannequin try-on with automatic garment background cleanup, optional Gemini AI photo lookbook previews, simulated in-app checkout with live stock tracking, My Wardrobe, a dedicated **Seller Studio** (`/seller.html`), and a strict **Admin Panel** (`/admin.html`) backed by SQLite (`db.py`).

## Run locally

Requires Python 3.9+ (uses Python stdlib `sqlite3` and `http.server` — no external database or paid service required). Optional Grailed TLS helper:

```sh
python3 -m pip install --user -r requirements-grailed.txt
```

Start the server:

```sh
python3 server.py
```

Open `http://localhost:8000`.

### Demo Accounts (persisted in `data/fitz.db`)

| Role | Email | Password | Access |
| --- | --- | --- | --- |
| **Shopper** | `shopper@tryonfitz.demo` | `DemoShopper123` | Shop, Mannequin Try-On, Simulated Purchase, My Wardrobe |
| **Brand Seller** | `seller@issuederror.demo` | `DemoSeller123` | Everything above + **Seller Studio** (`/seller.html`) |
| **Platform Admin** | `admin@tryonfitz.local` | `DemoAdmin123` | Everything above + **Admin Panel** (`/admin.html`) |

Override demo seller/admin credentials via `FITZ_SELLER_EMAIL`, `FITZ_SELLER_PASSWORD`, `FITZ_ADMIN_EMAIL`, and `FITZ_ADMIN_PASSWORD`.

## Key Features (Final Sprint)

- **Issued Error Aesthetic:** Pure black `#000` canvas, `#090909` / `#111` architectural panels, `Lexend Zetta` display typography + `Quantico` geometric UI font, `0px` sharp geometry, and responsive mobile support.
- **Seller Studio (`/seller.html`):** Sidebar workspace with `Inventory`, `+ Add Product`, `Orders`, and `Analytics`.
  - Drag-and-drop garment upload with server-side **OpenCV GrabCut + Guided-Filter background removal** (with Canvas fallback) + live Cutout / Original / Articulated On-Mannequin preview before publishing (GitHub Issue #1).
  - Explicit Save Changes inspector with full metadata editing (name, brand, category, colorway, price, description, S/M/L stock, external store URL), cover/gallery photo manager, publish/unpublish toggle, and Delete with orphaned file cleanup.
  - Real-time customer order queue with status fulfillment (`confirmed` → `processing` → `shipped` / `cancelled`, with automatic stock restoration on cancel) and sortable try-on/save/purchase analytics.
- **Admin Panel (`/admin.html`):** Strict `admin`-only governance console (`Overview`, `Catalog Moderation`, `Users & Roles`, `Orders & Audit Log`) with RBAC provisioning, cross-brand catalog moderation, Grailed seed import, and a security audit trail logging denied unauthorized attempts (US-19).
- **Shop → Try-On → Simulated Purchase → Wardrobe:**
  - Filter by category, search, and sort.
  - Try on any uploaded garment on an S/M/L mannequin with drape alignment controls, save to My Wardrobe, or click **Purchase** for an in-app simulated checkout (`POST /api/orders`) that decrements S/M/L stock atomically and generates an order receipt (`IE-XXXXXX`). External brand store links are also supported with click tracking.
- **Optional Gemini AI Lookbook:** Set `GOOGLE_API_KEY` (and optional `FITZ_IMAGE_MODEL`, default `gemini-3.1-flash-image`) to enable `/api/render`.

## Sprint 03 Enhancements

- **Wardrobe & photo deletion:** Remove saved pieces from My Wardrobe (`DELETE /api/me/wardrobe/<id>`, per-user scoped), and delete individual gallery photos in Seller Studio — the cover falls back to the next photo and orphaned `/uploads/` files are cleaned from disk automatically. The last remaining photo cannot be removed.
- **Mannequin measurements (dynamic resizing) & undistorted garment fitting:** Shoppers can enter body measurements (height / chest / waist / hip, cm) in the Try-On studio body profile; S/M/L chips act as presets. Measurements persist per account via `PATCH /api/me/mannequin`, are echoed on `/api/me` and the wardrobe page, and **dynamically resize the mannequin itself** — the SVG upper body scales with chest, legs with hip, and the whole figure with height (feet planted), while `GET /api/fitted/<id>?body=M&height=..&chest=..&waist=..&hip=..` maps the torso panel with an isotropic rigid-torso grid (`fitting.py`) so logos, graphics, collars, and zippers keep their original proportions with zero skew, while outer sleeves align cleanly with the mannequin's articulated arms and footwear seats onto each individual foot. Sellers can store per-product garment measurements (length/chest/waist) which are exposed on the public product/try-on pages.
- **Full-outfit wardrobe saves:** "Save to Wardrobe" in the Try-On studio stores the whole layered look (primary piece + active fit layers, max 6) as one wardrobe entry (`outfit` JSON, validated server-side against live catalog items). The wardrobe page renders it as a `FULL LOOK nPC` card with piece list and look total; `DELETE /api/me/wardrobe/<id>` removes the whole entry.
- **Product editing & try-on statistics:** Seller Studio explicit-save editor (name, brand, price, category, color, description, store URL, garment measurements, S/M/L stock, publish toggle, gallery management, delete). Try-on events (`/api/events`) roll up per product and in totals on the Seller Studio Analytics tab and the Admin Panel overview (`tryons`, `saves`, `purchase_clicks`, `purchases`, `units_sold`, `revenue`).

## Deploy on Render

`render.yaml` works out of the box with stdlib Python + `requirements-grailed.txt`. For persistent SQLite + catalog + uploads across restarts, mount a Render disk at `/var/data` and set `FITZ_DATA_DIR=/var/data` and `FITZ_UPLOAD_DIR=/var/data/uploads`.

## Verification

Run the full automated unit & end-to-end HTTP test suite:

```sh
python3 -m unittest discover -s tests -v
```
