"""
Shared helpers: upload validation, secure storage, image loading and
background cleanup of expired files.

Everything that touches the filesystem goes through this module so the
security rules (safe names, no path traversal, TTL cleanup) live in one place.
"""

import io
import os
import re
import time
import uuid
import threading

from PIL import Image, ImageOps, UnidentifiedImageError

# Pillow's own decompression-bomb guard. ~90 MP allows 6000x6000 with headroom
# for slightly larger sources that we downscale, while still blocking bombs.
Image.MAX_IMAGE_PIXELS = 90_000_000

# An image id is exactly a uuid4 hex string - nothing else is ever accepted
# from the client, which makes path traversal impossible by construction.
IMAGE_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class ValidationError(Exception):
    """Raised when an uploaded file fails validation. Message is user-safe."""


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def validate_upload(file_storage, allowed_extensions, max_dimension):
    """
    Fully validate an uploaded file and return a decoded PIL image.

    Checks: filename present, allowed extension, decodable (not corrupt),
    and that the decoded format matches an allowed format (so a renamed
    .exe can never sneak through - we trust the *content*, not the name).
    """
    filename = (file_storage.filename or "").strip()
    if not filename:
        raise ValidationError("No file was selected.")

    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in allowed_extensions:
        supported = ", ".join(sorted(set(allowed_extensions))).upper()
        raise ValidationError(f"Unsupported file type. Supported formats: {supported}.")

    data = file_storage.read()
    if not data:
        raise ValidationError("The uploaded file is empty.")

    try:
        # Pass 1: structural check without full decode.
        Image.open(io.BytesIO(data)).verify()
        # Pass 2: real decode (verify() leaves the file unusable).
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError):
        raise ValidationError("The file is not a valid image or is corrupted.")

    if image.format not in set(allowed_extensions.values()):
        raise ValidationError("The file content does not match a supported image format.")

    # Respect EXIF orientation so phones' photos preview correctly.
    image = ImageOps.exif_transpose(image)

    # Downscale monsters to the processing ceiling, preserving aspect ratio.
    if max(image.size) > max_dimension:
        image.thumbnail((max_dimension, max_dimension), Image.LANCZOS)

    return image


def new_image_id():
    """Generate an unguessable, filesystem-safe identifier."""
    return uuid.uuid4().hex


def safe_image_path(folder, image_id, suffix="", ext="png"):
    """
    Build a path inside `folder` for a validated image id.

    Raises ValidationError if the id is not a bare uuid4 hex string,
    which prevents any form of path traversal.
    """
    if not IMAGE_ID_RE.match(image_id or ""):
        raise ValidationError("Invalid image reference.")
    name = f"{image_id}{suffix}.{ext}"
    path = os.path.abspath(os.path.join(folder, name))
    # Belt and braces: the resolved path must stay inside the folder.
    if not path.startswith(os.path.abspath(folder) + os.sep):
        raise ValidationError("Invalid image reference.")
    return path


def make_preview(image, max_dimension):
    """Return a copy of `image` resized to fit the preview ceiling."""
    preview = image.copy()
    if max(preview.size) > max_dimension:
        preview.thumbnail((max_dimension, max_dimension), Image.LANCZOS)
    return preview


def save_png(image, path):
    """
    Save as PNG (lossless working format), flattening alpha-less modes.

    The write is atomic (temp file + os.replace): concurrent requests can
    never observe a half-written image, only "missing" or "complete".
    """
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
    tmp_path = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        image.save(tmp_path, format="PNG", optimize=True)
        try:
            os.replace(tmp_path, path)
        except PermissionError:
            # Windows: the destination can be transiently locked when a
            # concurrent request just wrote/read the same file (or a sync
            # client like OneDrive holds it). If the file now exists, the
            # other writer's identical result is fine - just drop ours.
            time.sleep(0.05)
            try:
                os.replace(tmp_path, path)
            except PermissionError:
                if not os.path.exists(path):
                    raise
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def load_image(path):
    """Load a stored working image from disk."""
    if not os.path.isfile(path):
        raise ValidationError("Image not found. It may have expired - please upload again.")
    image = Image.open(path)
    image.load()
    return image


# --------------------------------------------------------------------------- #
# Cleanup
# --------------------------------------------------------------------------- #
def _sweep(folder, ttl_seconds):
    """Delete files in `folder` older than ttl_seconds."""
    now = time.time()
    try:
        entries = os.scandir(folder)
    except FileNotFoundError:
        return
    for entry in entries:
        try:
            if entry.is_file() and now - entry.stat().st_mtime > ttl_seconds:
                os.remove(entry.path)
        except OSError:
            # A file disappearing mid-sweep is fine.
            pass


def start_cleanup_thread(folders, ttl_seconds, interval_seconds):
    """
    Start a daemon thread that periodically deletes expired files from
    each folder in `folders`. Daemon = it never blocks process shutdown.
    """

    def loop():
        while True:
            for folder in folders:
                _sweep(folder, ttl_seconds)
            time.sleep(interval_seconds)

    thread = threading.Thread(target=loop, name="file-cleanup", daemon=True)
    thread.start()
    return thread
