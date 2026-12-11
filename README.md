# Image Filter Studio

![Image Filter Studio](docs/cover.jpg)


A production-ready online image filter tool for **FastClippingPath.com**.
Upload a photo and instantly apply beautiful, Instagram-style filters with
real-time manual adjustments — no header/footer, designed to be embedded
inside the existing website.

## Screenshots

**Upload a photo**

![Upload a photo](docs/screenshots/upload.jpg)

**Filters, adjustments and export**

![Filters, adjustments and export](docs/screenshots/editor.jpg)

## Tech stack

| Layer            | Technology                          |
| ---------------- | ----------------------------------- |
| Frontend         | HTML5, CSS3, Vanilla JS (ES6), Bootstrap 5 |
| Backend          | Python Flask                        |
| Image processing | Pillow (PIL), NumPy                 |
| Deployment       | Gunicorn + Nginx, Linux compatible  |

## Project structure

```
image-filter/
├── app.py                    # Flask entry point + REST API routes
├── config.py                 # Environment-aware configuration
├── build_assets.py           # Minifies CSS/JS for production
├── requirements.txt
├── README.md
├── static/
│   ├── css/style.css         # Brand-themed styles (+ style.min.css)
│   ├── js/app.js             # Frontend controller (+ app.min.js)
│   ├── images/og-image.png   # Open Graph share image
│   ├── uploads/              # Uploaded originals + previews (auto-cleaned)
│   └── outputs/              # Generated downloads (auto-cleaned)
├── templates/
│   └── index.html            # The tool page (SEO meta included)
├── filters/
│   ├── filters.py            # Filter registry + 54 filter functions
│   ├── adjustments.py        # 19-slider manual adjustment pipeline
│   ├── lut.py                # .cube LUT parser + trilinear applier
│   ├── background.py         # Background blur (GrabCut segmentation)
│   └── utils.py              # Validation, secure storage, cleanup
├── deploy/
│   ├── gunicorn_config.py    # Production WSGI server config
│   ├── nginx.conf            # Reverse-proxy site config
│   └── image-filter.service  # systemd unit
└── assets/                   # Design assets (not served)
```

## Run locally

```bash
# 1. Create a virtual environment
python -m venv venv
venv\Scripts\activate          # Windows
source venv/bin/activate       # Linux / macOS

# 2. Install dependencies
pip install -r requirements.txt

# 3. Start the dev server
python app.py
# → http://127.0.0.1:5000
```

## Deploy to production (Linux + Gunicorn + Nginx)

```bash
# 1. Put the code in place
sudo mkdir -p /var/www/image-filter
sudo chown www-data:www-data /var/www/image-filter
# ... copy the project there (git clone / rsync) ...
cd /var/www/image-filter

# 2. Virtualenv + dependencies
python3 -m venv venv
venv/bin/pip install -r requirements.txt

# 3. Build minified assets (served automatically when FLASK_ENV=production)
venv/bin/python build_assets.py

# 4. Install the systemd service (edit SECRET_KEY first!)
sudo cp deploy/image-filter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now image-filter

# 5. Wire up Nginx: merge deploy/nginx.conf into the fastclippingpath.com
#    server block, then:
sudo nginx -t && sudo systemctl reload nginx

# 6. Smoke test
curl -s https://fastclippingpath.com/image-filter/health   # {"status":"ok"}
```

Notes:
- If serving under the `/image-filter/` path prefix, uncomment the
  `SCRIPT_NAME` line in `deploy/gunicorn_config.py` so generated URLs
  include the prefix. All frontend requests are relative, so no JS/HTML
  changes are needed.
- `client_max_body_size 26m;` in Nginx is required for 25 MB uploads.
- Gunicorn is Linux-only; on Windows use `python app.py` (dev) instead.

## API

All endpoints return JSON (except `/media`, `/thumbnail`, `/output` which
return images).

| Method | Endpoint          | Description                                |
| ------ | ----------------- | ------------------------------------------ |
| GET    | `/`               | Tool page                                  |
| GET    | `/health`         | Liveness probe (`{"status": "ok"}`)        |
| POST   | `/upload`         | Multipart upload (`image` field) → JSON. Rate-limited 20/min/IP |
| GET    | `/media/<file>`   | Serve stored previews                      |
| GET    | `/filters`        | Filter catalog grouped by category         |
| POST   | `/apply-filter`   | Apply a named filter (`{image_id, filter}`) — cached |
| GET    | `/thumbnail/<id>/<filter>` | Lazily generated filter thumbnail |
| POST   | `/adjust`         | Apply manual adjustments on top of a filter — cached |
| POST   | `/download`       | Full-resolution export as PNG/JPG/WEBP with quality + rename. Rate-limited 30/min/IP |
| POST   | `/upload-lut`     | Import a .cube LUT → usable as a filter (`lut_<id>`). Rate-limited 10/min/IP |
| POST   | `/batch-download` | Same filter + adjustments across up to 10 images → ZIP. Rate-limited 5/min/IP |
| GET    | `/output/<file>`  | Serve an export as attachment              |

## Security

- 25 MB upload cap enforced by Flask (`MAX_CONTENT_LENGTH`) — oversized
  requests are rejected before touching disk.
- Content-based validation with Pillow: extension **and** decoded format
  must both be on the allowlist, so renamed executables are rejected.
- Uploads are re-encoded to PNG and stored under a server-generated UUID —
  the client filename never touches the filesystem (no traversal, no XSS).
- Image ids from the client are validated against `^[0-9a-f]{32}$`;
  adjustment values are clamped server-side.
- Decompression-bomb guard (`Image.MAX_IMAGE_PIXELS`).
- Sliding-window rate limiting on `/upload` (20/min) and `/download`
  (30/min) per client IP.
- Security headers on every response: Content-Security-Policy (scripts and
  styles from self + jsDelivr only, `frame-ancestors` restricted to
  fastclippingpath.com), X-Content-Type-Options, Referrer-Policy,
  Permissions-Policy, and HSTS in production.
- Atomic file writes (temp + rename) — concurrent requests can never read a
  half-written image.
- A daemon thread deletes uploads/outputs older than `FILE_TTL_SECONDS`
  (default 1 hour, configurable via environment variable).
- systemd unit ships with `ProtectSystem=strict`, `PrivateTmp`,
  `NoNewPrivileges` and a write allowlist limited to uploads/outputs.

## SEO & performance

- Meta title/description, Open Graph + Twitter Card tags, Schema.org
  `WebApplication` JSON-LD, canonical URL, branded `og-image.png`.
- Minified CSS/JS in production (`build_assets.py`), CDN `preconnect`,
  `defer`red scripts, inline SVG favicon (zero extra requests).
- Filter thumbnails use native `loading="lazy"` and are generated
  on demand from a tiny shared base image, then cached on disk.
- Previews cached in memory (LRU) and on disk; the original is never
  reprocessed. Preview pipeline works on a ≤1600px copy; downloads re-render
  at full resolution (up to 6000×6000).
- Nginx serves `/static/` directly with 30-day immutable caching.

## Accessibility

- Full keyboard support: dropzone (Enter/Space), sliders (arrow keys),
  before/after divider (`role="slider"` + arrow keys), tabbed sidebar.
- ARIA labels on all controls, visible focus outlines, WCAG-compliant
  brand contrast, `prefers-reduced-motion` respected.

## Configuration (environment variables)

| Variable                   | Default       | Purpose                       |
| -------------------------- | ------------- | ----------------------------- |
| `FLASK_ENV`                | `development` | `production` disables debug, enables minified assets + HSTS |
| `SECRET_KEY`               | random        | Flask session key             |
| `FILE_TTL_SECONDS`         | `3600`        | Auto-delete age for files     |
| `CLEANUP_INTERVAL_SECONDS` | `600`         | Cleanup sweep frequency       |

## Extending

New filters are one-liners — register a function in `filters/filters.py`:

```python
@register("Color Effects", "sunset", "Sunset")
def f_sunset(image):
    return _split_tone(image, (40, 20, 80), (255, 140, 60), 0.2)
```

The registry drives the API catalog, thumbnails and the UI automatically.
Three extensions already ship this way:

- **LUT (.cube) support** (`filters/lut.py`): users import LUTs from the
  Filters tab; each becomes a session filter key (`lut_<id>`) resolved
  dynamically beside the registry, applied with trilinear interpolation.
- **Background blur** (`filters/background.py`): GrabCut subject
  segmentation + feathered composite over a blurred background, registered
  as two "Portrait" filters. Degrades gracefully if OpenCV is missing.
- **Batch processing**: upload up to 10 images, edit with a shared recipe
  via the filmstrip, export all as a ZIP through `/batch-download`.

The same pattern accommodates future AI filters, face beautification,
sky replacement, etc. — each is a new module that plugs into the registry
or adds a route beside `/apply-filter`.

## Status

- **Part 1 (done):** setup, backend, responsive UI, upload, preview, drag & drop
- **Part 2 (done):** filter engine (52 filters, 7 categories), Instagram-style
  filters, lazy cached thumbnails, before/after comparison slider
- **Part 3 (done):** 19-slider adjustment panel (real-time, debounced),
  in-memory LRU + disk caching, atomic writes, full-res PNG/JPG/WEBP export
  with quality options and custom filename
- **Part 4 (done):** single-preview editor layout with tabbed sidebar, sticky
  mobile preview, pinch-to-zoom, rate limiting, CSP/HSTS security headers,
  minified assets, OG image, Gunicorn/Nginx/systemd deployment configs
