"""
Application configuration.

All tunable settings live here so deployment environments (dev / production)
can override them via environment variables without touching code.
"""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class Config:
    """Base configuration shared by all environments."""

    # ------------------------------------------------------------------ #
    # Core Flask
    # ------------------------------------------------------------------ #
    SECRET_KEY = os.environ.get("SECRET_KEY", os.urandom(32).hex())
    JSON_SORT_KEYS = False

    # ------------------------------------------------------------------ #
    # Uploads
    # ------------------------------------------------------------------ #
    MAX_CONTENT_LENGTH = 25 * 1024 * 1024          # 25 MB hard limit
    UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
    OUTPUT_FOLDER = os.path.join(BASE_DIR, "static", "outputs")

    # Formats we accept. Keys are lowercase extensions, values are the
    # Pillow format names used for verification.
    ALLOWED_EXTENSIONS = {
        "jpg": "JPEG",
        "jpeg": "JPEG",
        "png": "PNG",
        "webp": "WEBP",
        "bmp": "BMP",
        "gif": "GIF",
        "tif": "TIFF",
        "tiff": "TIFF",
    }

    # Largest dimension we will process. Bigger images are downscaled for
    # editing (the working copy) to keep processing fast; this matches the
    # "optimize up to 6000x6000" requirement.
    MAX_IMAGE_DIMENSION = 6000

    # Preview image is capped at this size for fast round-trips; the full
    # resolution original is kept on disk for the final download.
    PREVIEW_MAX_DIMENSION = 1600

    # Filter-bar thumbnails are generated from a tiny shared base image.
    THUMBNAIL_DIMENSION = 220

    # ------------------------------------------------------------------ #
    # Housekeeping
    # ------------------------------------------------------------------ #
    # Files older than this many seconds are deleted by the cleanup job.
    FILE_TTL_SECONDS = int(os.environ.get("FILE_TTL_SECONDS", 60 * 60))  # 1 hour
    CLEANUP_INTERVAL_SECONDS = int(os.environ.get("CLEANUP_INTERVAL_SECONDS", 10 * 60))


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False
    # Behind Nginx we trust X-Forwarded-* headers (configured in app.py).
    PREFERRED_URL_SCHEME = "https"


def get_config():
    """Return the config class for the current FLASK_ENV."""
    env = os.environ.get("FLASK_ENV", "development").lower()
    return ProductionConfig if env == "production" else DevelopmentConfig
