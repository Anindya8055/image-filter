"""
Image Filter Studio - Flask application entry point.

Routes are thin: they validate input, delegate to the filters package and
return JSON. All image state lives on disk under static/uploads (originals +
working previews); a background job removes expired files.

Run locally:      python app.py
Run in prod:      gunicorn -w 4 -b 127.0.0.1:8000 app:app
"""

import hashlib
import json
import os
import re
import threading
import time
import zipfile
from collections import OrderedDict, deque
from functools import wraps

from flask import Flask, jsonify, render_template, request, send_from_directory, url_for
from PIL import Image
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

from config import get_config
from filters.adjustments import apply_adjustments, clean_params, is_identity
from filters.filters import get_filter, list_filters
from filters.lut import LUT_KEY_RE, MAX_FILE_BYTES as MAX_LUT_BYTES, apply_lut, load_lut, parse_cube, save_lut
from filters.utils import (
    ValidationError,
    load_image,
    make_preview,
    new_image_id,
    safe_image_path,
    save_png,
    start_cleanup_thread,
    validate_upload,
)

app = Flask(__name__)
app.config.from_object(get_config())
# Keep the filter catalog in registration order (Classic first, etc.).
app.json.sort_keys = False

# Behind Nginx, respect X-Forwarded-For / -Proto so url_for builds https URLs.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


@app.context_processor
def inject_asset_suffix():
    """Templates build asset names as 'css/style' ~ min ~ '.css'; serve the
    minified build (see build_assets.py) whenever DEBUG is off."""
    return {"min": "" if app.config.get("DEBUG") else ".min"}

# Make sure the storage folders exist, then start TTL cleanup.
os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
os.makedirs(app.config["OUTPUT_FOLDER"], exist_ok=True)
start_cleanup_thread(
    folders=[app.config["UPLOAD_FOLDER"], app.config["OUTPUT_FOLDER"]],
    ttl_seconds=app.config["FILE_TTL_SECONDS"],
    interval_seconds=app.config["CLEANUP_INTERVAL_SECONDS"],
)


# --------------------------------------------------------------------------- #
# In-memory image cache
#
# Previews are re-read constantly while the user drags sliders; a tiny LRU
# keyed by path avoids hitting the disk + PNG decode on every request.
# Cached images are treated as immutable - every pipeline step copies.
# --------------------------------------------------------------------------- #
_image_cache = OrderedDict()
_image_cache_lock = threading.Lock()
_IMAGE_CACHE_MAX = 12


def cached_image(path):
    with _image_cache_lock:
        if path in _image_cache:
            _image_cache.move_to_end(path)
            return _image_cache[path]
    image = load_image(path)
    with _image_cache_lock:
        _image_cache[path] = image
        while len(_image_cache) > _IMAGE_CACHE_MAX:
            _image_cache.popitem(last=False)
    return image


# Parsed LUTs are small; keep the most recent few in memory.
_lut_cache = OrderedDict()
_lut_cache_lock = threading.Lock()


def resolve_filter(key):
    """
    Resolve a filter key to a callable: the static registry first, then
    user-imported LUTs (keys of the form "lut_<32hex>", stored on disk).
    Returns None if the key matches neither.
    """
    func = get_filter(key)
    if func is not None:
        return func
    match = LUT_KEY_RE.match(key or "")
    if not match:
        return None
    lut_path = os.path.join(app.config["UPLOAD_FOLDER"], f"{match.group(1)}_lut.npz")
    with _lut_cache_lock:
        cached = _lut_cache.get(lut_path)
        if cached:
            _lut_cache.move_to_end(lut_path)
    if not cached:
        table, dmin, dmax, _label = load_lut(lut_path)
        cached = (table, dmin, dmax)
        with _lut_cache_lock:
            _lut_cache[lut_path] = cached
            while len(_lut_cache) > 8:
                _lut_cache.popitem(last=False)
    table, dmin, dmax = cached
    return lambda image: apply_lut(image, table, dmin, dmax)


def filtered_preview_path(image_id, key):
    """Path of the filtered preview, computing + caching it on first use."""
    func = resolve_filter(key)
    if func is None:
        raise ValidationError("Unknown filter.")
    output_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix=f"_f_{key}")
    if not os.path.isfile(output_path):
        preview_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix="_preview")
        save_png(func(cached_image(preview_path)), output_path)
    return output_path


def sanitize_filename(raw, fallback="filtered-image"):
    """Keep letters, digits, spaces, dashes and underscores only."""
    name = re.sub(r"[^\w\- ]", "", str(raw or "")).strip()[:60]
    return name or fallback


# --------------------------------------------------------------------------- #
# Rate limiting (sliding window, in-memory, per client IP)
#
# Protects the expensive endpoints from abuse without external dependencies.
# Behind Nginx, ProxyFix makes request.remote_addr the real client IP.
# --------------------------------------------------------------------------- #
_rate_buckets = {}
_rate_lock = threading.Lock()


def rate_limit(max_per_minute):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            key = (view.__name__, request.remote_addr or "?")
            now = time.time()
            with _rate_lock:
                bucket = _rate_buckets.setdefault(key, deque())
                while bucket and now - bucket[0] > 60:
                    bucket.popleft()
                if len(bucket) >= max_per_minute:
                    return (
                        jsonify({"error": "Too many requests - please slow down a little."}),
                        429,
                    )
                bucket.append(now)
                # Opportunistic cleanup so idle IPs don't accumulate forever.
                if len(_rate_buckets) > 10_000:
                    for k in [k for k, b in _rate_buckets.items() if not b][:5_000]:
                        _rate_buckets.pop(k, None)
            return view(*args, **kwargs)

        return wrapped

    return decorator


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #
@app.route("/")
def index():
    """The tool page (embedded inside FastClippingPath.com - no header/footer)."""
    return render_template("index.html")


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
@app.route("/health")
def health():
    """Liveness probe for Nginx / load balancers."""
    return jsonify({"status": "ok"})


@app.route("/upload", methods=["POST"])
@rate_limit(20)
def upload():
    """
    Accept an image upload, validate it, and store two artifacts:

      <id>.png          full-resolution working original (capped at 6000px)
      <id>_preview.png  fast preview copy (capped at 1600px)

    Returns the image id plus preview metadata for the client.
    """
    file = request.files.get("image")
    if file is None:
        return jsonify({"error": "No image file in request."}), 400

    try:
        image = validate_upload(
            file,
            allowed_extensions=app.config["ALLOWED_EXTENSIONS"],
            max_dimension=app.config["MAX_IMAGE_DIMENSION"],
        )
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    image_id = new_image_id()
    original_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id)
    preview_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix="_preview")

    save_png(image, original_path)
    preview = make_preview(image, app.config["PREVIEW_MAX_DIMENSION"])
    save_png(preview, preview_path)

    return jsonify(
        {
            "image_id": image_id,
            "preview_url": url_for("media", filename=f"{image_id}_preview.png"),
            "width": image.width,
            "height": image.height,
            "preview_width": preview.width,
            "preview_height": preview.height,
        }
    )


@app.route("/filters")
def filters_catalog():
    """The filter catalog, grouped by category, for building the filter bar."""
    return jsonify(list_filters())


@app.route("/apply-filter", methods=["POST"])
def apply_filter():
    """
    Apply a named filter to the stored preview image.

    Results are cached on disk as <id>_f_<filter>.png, so re-selecting a
    filter never reprocesses the image. Returns the filtered preview URL.
    """
    data = request.get_json(silent=True) or {}
    image_id = str(data.get("image_id", ""))
    key = str(data.get("filter", ""))

    output_path = filtered_preview_path(image_id, key)
    return jsonify(
        {"preview_url": url_for("media", filename=os.path.basename(output_path)), "filter": key}
    )


def _render(image_id, filter_key, params, full_res=False):
    """
    Produce the final image: filter -> adjustments -> opacity blend.

    Preview mode uses the cached filtered preview; full_res re-runs the
    filter on the stored original for the download.
    """
    if full_res:
        original = cached_image(safe_image_path(app.config["UPLOAD_FOLDER"], image_id))
        func = resolve_filter(filter_key)
        if func is None:
            raise ValidationError("Unknown filter.")
        base = func(original)
    else:
        original = cached_image(
            safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix="_preview")
        )
        base = cached_image(filtered_preview_path(image_id, filter_key))

    result = apply_adjustments(base, params)

    opacity = params["opacity"] / 100.0
    if opacity < 1.0:
        # Fade the whole effect (filter + adjustments) back toward the original.
        result = Image.blend(original.convert("RGB"), result, opacity)
    return result


def _params_hash(filter_key, params, extra=""):
    payload = json.dumps({"f": filter_key, "p": params, "x": extra}, sort_keys=True)
    return hashlib.sha1(payload.encode()).hexdigest()[:16]


@app.route("/adjust", methods=["POST"])
def adjust():
    """
    Apply manual adjustments on top of the current filter (preview size).

    Results are cached on disk keyed by a hash of (filter, params), so
    dragging a slider back to a previous value is instant.
    """
    data = request.get_json(silent=True) or {}
    image_id = str(data.get("image_id", ""))
    filter_key = str(data.get("filter", "normal"))
    params = clean_params(data.get("adjustments"))

    if is_identity(params):
        output_path = filtered_preview_path(image_id, filter_key)
        return jsonify({"preview_url": url_for("media", filename=os.path.basename(output_path))})

    suffix = f"_a_{_params_hash(filter_key, params)}"
    output_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix=suffix)
    if not os.path.isfile(output_path):
        save_png(_render(image_id, filter_key, params), output_path)

    return jsonify({"preview_url": url_for("media", filename=os.path.basename(output_path))})


@app.route("/download", methods=["POST"])
@rate_limit(30)
def download():
    """
    Render the FULL-RESOLUTION image with the chosen filter + adjustments
    and export it in the requested format/quality. Returns a URL that
    serves the file as an attachment with the user's chosen name.
    """
    data = request.get_json(silent=True) or {}
    image_id = str(data.get("image_id", ""))
    filter_key = str(data.get("filter", "normal"))
    params = clean_params(data.get("adjustments"))

    fmt = str(data.get("format", "png")).lower()
    if fmt not in ("png", "jpg", "webp"):
        return jsonify({"error": "Format must be PNG, JPG or WEBP."}), 400
    try:
        quality = int(data.get("quality", 100))
    except (TypeError, ValueError):
        quality = 100
    if quality not in (100, 90, 80, 70, 50):
        return jsonify({"error": "Quality must be one of 100, 90, 80, 70, 50."}), 400

    filename = sanitize_filename(data.get("filename"))

    suffix = f"_d_{_params_hash(filter_key, params, extra=f'{fmt}{quality}')}"
    output_path = safe_image_path(app.config["OUTPUT_FOLDER"], image_id, suffix=suffix, ext=fmt)

    if not os.path.isfile(output_path):
        result = _render(image_id, filter_key, params, full_res=True)
        if fmt == "png":
            result.save(output_path, format="PNG", optimize=True)
        elif fmt == "jpg":
            result.convert("RGB").save(
                output_path, format="JPEG", quality=quality, optimize=True, progressive=True
            )
        else:
            result.save(output_path, format="WEBP", quality=quality, method=4)

    return jsonify(
        {
            "download_url": url_for(
                "output", filename=os.path.basename(output_path), name=filename
            ),
            "filename": f"{filename}.{fmt}",
        }
    )


@app.route("/upload-lut", methods=["POST"])
@rate_limit(10)
def upload_lut():
    """
    Import a .cube LUT. The parsed table is stored as an .npz next to the
    uploads (same TTL cleanup) and becomes a filter with key "lut_<id>",
    usable everywhere a built-in filter is: previews, thumbnails, adjust,
    downloads and batch exports.
    """
    file = request.files.get("lut")
    if file is None:
        return jsonify({"error": "No LUT file in request."}), 400

    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".cube"):
        return jsonify({"error": "LUT must be a .cube file."}), 400

    data = file.read(MAX_LUT_BYTES + 1)
    if len(data) > MAX_LUT_BYTES:
        return jsonify({"error": "LUT file is too large (max 2 MB)."}), 400

    try:
        text = data.decode("utf-8", errors="replace")
        table, dmin, dmax = parse_cube(text)
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    label = sanitize_filename(filename.rsplit(".", 1)[0], fallback="Custom LUT")[:24]
    lut_id = new_image_id()
    save_lut(
        os.path.join(app.config["UPLOAD_FOLDER"], f"{lut_id}_lut.npz"),
        table, dmin, dmax, label,
    )
    return jsonify({"lut_key": f"lut_{lut_id}", "label": label})


@app.route("/batch-download", methods=["POST"])
@rate_limit(5)
def batch_download():
    """
    Render the same filter + adjustments across up to 10 uploaded images
    at full resolution and return one ZIP archive.
    """
    data = request.get_json(silent=True) or {}
    image_ids = data.get("image_ids")
    if not isinstance(image_ids, list) or not 1 <= len(image_ids) <= 10:
        return jsonify({"error": "Batch export needs 1-10 uploaded images."}), 400

    filter_key = str(data.get("filter", "normal"))
    params = clean_params(data.get("adjustments"))

    fmt = str(data.get("format", "png")).lower()
    if fmt not in ("png", "jpg", "webp"):
        return jsonify({"error": "Format must be PNG, JPG or WEBP."}), 400
    try:
        quality = int(data.get("quality", 100))
    except (TypeError, ValueError):
        quality = 100
    if quality not in (100, 90, 80, 70, 50):
        return jsonify({"error": "Quality must be one of 100, 90, 80, 70, 50."}), 400

    filename = sanitize_filename(data.get("filename"))
    batch_id = new_image_id()
    zip_path = safe_image_path(app.config["OUTPUT_FOLDER"], batch_id, suffix="_batch", ext="zip")

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for index, image_id in enumerate(image_ids, start=1):
            result = _render(str(image_id), filter_key, params, full_res=True)
            member = f"{filename}-{index:02d}.{fmt}"
            entry_path = f"{zip_path}.{index}.part"
            try:
                if fmt == "png":
                    result.save(entry_path, format="PNG", optimize=True)
                elif fmt == "jpg":
                    result.convert("RGB").save(
                        entry_path, format="JPEG", quality=quality, optimize=True, progressive=True
                    )
                else:
                    result.save(entry_path, format="WEBP", quality=quality, method=4)
                archive.write(entry_path, arcname=member)
            finally:
                if os.path.exists(entry_path):
                    os.remove(entry_path)

    return jsonify(
        {
            "download_url": url_for(
                "output", filename=os.path.basename(zip_path), name=filename
            ),
            "filename": f"{filename}.zip",
            "count": len(image_ids),
        }
    )


@app.route("/output/<path:filename>")
def output(filename):
    """Serve an export as a download with the user's chosen filename."""
    ext = filename.rsplit(".", 1)[-1].lower()
    name = sanitize_filename(request.args.get("name"))
    return send_from_directory(
        app.config["OUTPUT_FOLDER"],
        filename,
        as_attachment=True,
        download_name=f"{name}.{ext}",
    )


@app.route("/thumbnail/<image_id>/<key>")
def thumbnail(image_id, key):
    """
    Lazily generate (and cache) a small filtered thumbnail for the filter bar.

    A shared base thumbnail (<id>_thumb.png) is created once from the preview;
    each filter is then applied to that tiny base, so a full category of
    thumbnails costs milliseconds, and <img loading="lazy"> on the client
    means off-screen thumbnails are never requested at all.
    """
    func = resolve_filter(key)
    if func is None:
        return jsonify({"error": "Unknown filter."}), 404

    base_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix="_thumb")
    thumb_path = safe_image_path(app.config["UPLOAD_FOLDER"], image_id, suffix=f"_t_{key}")

    if not os.path.isfile(thumb_path):
        if os.path.isfile(base_path):
            base = cached_image(base_path)
        else:
            # Build the base in memory and use it directly - never re-read a
            # file another concurrent request might be writing right now.
            preview_path = safe_image_path(
                app.config["UPLOAD_FOLDER"], image_id, suffix="_preview"
            )
            base = make_preview(cached_image(preview_path), app.config["THUMBNAIL_DIMENSION"])
            save_png(base, base_path)
        save_png(func(base), thumb_path)

    return media(os.path.basename(thumb_path))


@app.route("/media/<path:filename>")
def media(filename):
    """
    Serve stored previews with no-store caching semantics.

    send_from_directory refuses anything that escapes the uploads folder,
    and filenames are always <uuid>[suffix].png that we generated ourselves.
    """
    response = send_from_directory(app.config["UPLOAD_FOLDER"], filename)
    response.headers["Cache-Control"] = "private, max-age=3600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


# --------------------------------------------------------------------------- #
# Error handlers - every failure mode returns JSON the frontend can show.
# --------------------------------------------------------------------------- #
@app.errorhandler(ValidationError)
def handle_validation_error(exc):
    return jsonify({"error": str(exc)}), 400


@app.errorhandler(RequestEntityTooLarge)
def handle_too_large(_exc):
    limit_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return jsonify({"error": f"File is too large. Maximum size is {limit_mb} MB."}), 413


@app.errorhandler(404)
def handle_not_found(_exc):
    if request.path.startswith(("/upload", "/media", "/apply-filter", "/adjust", "/download")):
        return jsonify({"error": "Not found."}), 404
    return render_template("index.html"), 404


@app.errorhandler(500)
def handle_server_error(_exc):
    return jsonify({"error": "Something went wrong while processing your image. Please try again."}), 500


@app.after_request
def security_headers(response):
    """Baseline security headers on every response."""
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' https://cdn.jsdelivr.net; "
        "img-src 'self' data: blob:; "
        "connect-src 'self'; "
        "font-src 'self' data:; "
        "object-src 'none'; "
        "base-uri 'self'; "
        # Allow embedding inside FastClippingPath.com only.
        "frame-ancestors 'self' https://fastclippingpath.com https://*.fastclippingpath.com",
    )
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not app.config.get("DEBUG"):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=app.config.get("DEBUG", False))
