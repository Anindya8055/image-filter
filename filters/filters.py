"""
Filter engine.

Filters are registered in FILTER_REGISTRY, grouped by category. Each filter
is a pure function: PIL.Image -> PIL.Image (RGB), applied non-destructively
to a copy of the working image. Adding a new filter is a one-liner with the
@register decorator, which keeps the architecture open for future AI filters
and LUT (.cube) support.

Instagram-style filters are original recreations built from generic image
adjustments (curves, tints, vignettes, grain) - they approximate the look,
not the proprietary implementation.
"""

import numpy as np
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

# Ordered mapping: category -> {filter_key: {"label": str, "func": callable}}
FILTER_REGISTRY = {}

# Deterministic noise so cached filter outputs are reproducible.
_RNG_SEED = 20260710


def register(category, key, label):
    """Decorator that registers a filter function under a category."""

    def wrapper(func):
        FILTER_REGISTRY.setdefault(category, {})[key] = {"label": label, "func": func}
        return func

    return wrapper


def get_filter(key):
    """Look up a filter function by its key across all categories."""
    for filters in FILTER_REGISTRY.values():
        if key in filters:
            return filters[key]["func"]
    return None


def list_filters():
    """Return a JSON-serializable catalog of all filters, by category."""
    return {
        category: [{"key": key, "label": meta["label"]} for key, meta in filters.items()]
        for category, filters in FILTER_REGISTRY.items()
    }


# =========================================================================== #
# Building blocks - every filter below is a composition of these.
# =========================================================================== #
def _rgb(image):
    """Normalize to RGB (filters don't need alpha; downloads re-add it later)."""
    return image.convert("RGB") if image.mode != "RGB" else image


def _enhance(image, brightness=1.0, contrast=1.0, color=1.0, sharpness=1.0):
    """Chain Pillow's basic enhancers; 1.0 = unchanged for each."""
    img = _rgb(image)
    if brightness != 1.0:
        img = ImageEnhance.Brightness(img).enhance(brightness)
    if contrast != 1.0:
        img = ImageEnhance.Contrast(img).enhance(contrast)
    if color != 1.0:
        img = ImageEnhance.Color(img).enhance(color)
    if sharpness != 1.0:
        img = ImageEnhance.Sharpness(img).enhance(sharpness)
    return img


def _lut(points):
    """Build a 256-entry LUT from (input, output) control points."""
    xs, ys = zip(*points)
    return np.interp(np.arange(256), xs, ys).astype("uint8")


def _curve(image, all_pts=None, r_pts=None, g_pts=None, b_pts=None):
    """Apply tone curves. `all_pts` is the base curve; channels can override."""
    img = _rgb(image)
    base = _lut(all_pts) if all_pts else np.arange(256, dtype="uint8")
    r = _lut(r_pts) if r_pts else base
    g = _lut(g_pts) if g_pts else base
    b = _lut(b_pts) if b_pts else base
    return img.point(list(r) + list(g) + list(b))


def _overlay(image, color, alpha):
    """Blend a solid color over the image (like a semi-transparent layer)."""
    layer = Image.new("RGB", image.size, color)
    return Image.blend(_rgb(image), layer, alpha)


def _fade(image, amount=40):
    """Lift the blacks - the classic 'faded film' look."""
    return _curve(image, all_pts=[(0, amount), (255, 255)])


def _temperature(image, shift):
    """Warm (+) or cool (-) the image. shift is roughly -1..1."""
    arr = np.asarray(_rgb(image)).astype(np.float32)
    arr[..., 0] *= 1 + 0.18 * shift
    arr[..., 2] *= 1 - 0.18 * shift
    return Image.fromarray(np.clip(arr, 0, 255).astype("uint8"))


def _sepia(image, strength=1.0):
    """Classic sepia matrix, blended with the original by `strength`."""
    arr = np.asarray(_rgb(image)).astype(np.float32)
    matrix = np.array(
        [[0.393, 0.769, 0.189], [0.349, 0.686, 0.168], [0.272, 0.534, 0.131]],
        dtype=np.float32,
    )
    toned = np.clip(arr @ matrix.T, 0, 255)
    out = arr * (1 - strength) + toned * strength
    return Image.fromarray(out.astype("uint8"))


def _split_tone(image, shadows, highlights, strength=0.15):
    """Tint shadows and highlights toward different colors (teal/orange etc.)."""
    arr = np.asarray(_rgb(image)).astype(np.float32)
    lum = arr.mean(axis=2, keepdims=True) / 255.0
    tint = np.array(shadows, np.float32) * (1 - lum) + np.array(highlights, np.float32) * lum
    out = arr * (1 - strength) + tint * strength
    return Image.fromarray(np.clip(out, 0, 255).astype("uint8"))


def _vignette(image, strength=0.45):
    """Darken corners with a smooth radial falloff."""
    img = _rgb(image)
    w, h = img.size
    y, x = np.ogrid[:h, :w]
    cx, cy = w / 2.0, h / 2.0
    dist = np.sqrt((x - cx) ** 2 + (y - cy) ** 2) / np.sqrt(cx**2 + cy**2)
    mask = 1 - strength * np.clip(dist - 0.35, 0, 1) ** 1.5
    arr = np.asarray(img).astype(np.float32) * mask[..., None]
    return Image.fromarray(np.clip(arr, 0, 255).astype("uint8"))


def _grain(image, amount=10):
    """Add monochrome film grain (seeded, so results are cache-stable)."""
    arr = np.asarray(_rgb(image)).astype(np.float32)
    noise = np.random.default_rng(_RNG_SEED).normal(0.0, amount, arr.shape[:2])
    return Image.fromarray(np.clip(arr + noise[..., None], 0, 255).astype("uint8"))


def _glow(image, radius=8, alpha=0.35):
    """Soft dreamy glow: blend with a blurred, brightened copy."""
    img = _rgb(image)
    soft = ImageEnhance.Brightness(img.filter(ImageFilter.GaussianBlur(radius))).enhance(1.1)
    return Image.blend(img, soft, alpha)


def _grayscale(image):
    return _rgb(image).convert("L").convert("RGB")


# =========================================================================== #
# Classic
# =========================================================================== #
@register("Classic", "normal", "Normal")
def f_normal(image):
    return _rgb(image).copy()


@register("Classic", "bright", "Bright")
def f_bright(image):
    return _enhance(image, brightness=1.15, contrast=1.05)


@register("Classic", "warm", "Warm")
def f_warm(image):
    return _enhance(_temperature(image, 0.8), brightness=1.03)


@register("Classic", "cool", "Cool")
def f_cool(image):
    return _enhance(_temperature(image, -0.8), brightness=1.03)


@register("Classic", "fade", "Fade")
def f_fade(image):
    return _enhance(_fade(image, 45), color=0.9)


@register("Classic", "matte", "Matte")
def f_matte(image):
    img = _curve(image, all_pts=[(0, 30), (80, 90), (255, 245)])
    return _enhance(img, contrast=0.97, color=0.92)


# =========================================================================== #
# Instagram Style (original recreations)
# =========================================================================== #
@register("Instagram Style", "clarendon", "Clarendon")
def f_clarendon(image):
    img = _enhance(image, brightness=1.08, contrast=1.18, color=1.3)
    return _curve(img, b_pts=[(0, 20), (128, 140), (255, 255)])


@register("Instagram Style", "gingham", "Gingham")
def f_gingham(image):
    img = _enhance(image, brightness=1.05, contrast=0.9, color=0.9)
    return _overlay(_fade(img, 25), (230, 230, 250), 0.06)


@register("Instagram Style", "juno", "Juno")
def f_juno(image):
    img = _enhance(image, contrast=1.12, color=1.35, brightness=1.02)
    return _curve(img, r_pts=[(0, 0), (128, 138), (255, 255)])


@register("Instagram Style", "lark", "Lark")
def f_lark(image):
    img = _enhance(image, brightness=1.1, contrast=0.98, color=0.9)
    return _curve(img, b_pts=[(0, 8), (255, 255)], g_pts=[(0, 4), (255, 255)])


@register("Instagram Style", "ludwig", "Ludwig")
def f_ludwig(image):
    img = _enhance(image, brightness=1.05, contrast=1.05, color=0.88)
    return _temperature(img, 0.3)


@register("Instagram Style", "reyes", "Reyes")
def f_reyes(image):
    img = _sepia(image, 0.22)
    return _enhance(_fade(img, 30), brightness=1.1, contrast=0.85, color=0.75)


@register("Instagram Style", "valencia", "Valencia")
def f_valencia(image):
    img = _enhance(image, brightness=1.08, contrast=1.08)
    return _overlay(_sepia(img, 0.08), (255, 225, 80), 0.05)


@register("Instagram Style", "xpro", "X-Pro")
def f_xpro(image):
    img = _enhance(image, contrast=1.25, color=1.2)
    img = _curve(img, g_pts=[(0, 0), (128, 138), (255, 255)],
                 b_pts=[(0, 30), (255, 225)])
    return _vignette(img, 0.55)


@register("Instagram Style", "nashville", "Nashville")
def f_nashville(image):
    img = _enhance(_sepia(image, 0.2), contrast=1.15, brightness=1.05, color=1.2)
    return _curve(img, b_pts=[(0, 45), (255, 255)], r_pts=[(0, 25), (255, 255)])


@register("Instagram Style", "aden", "Aden")
def f_aden(image):
    img = _enhance(image, contrast=0.9, color=0.85, brightness=1.15)
    return _overlay(img, (66, 10, 14), 0.05)


@register("Instagram Style", "perpetua", "Perpetua")
def f_perpetua(image):
    img = _enhance(image, brightness=1.05, contrast=1.05)
    return _split_tone(img, (0, 91, 154), (230, 193, 61), 0.09)


@register("Instagram Style", "rise", "Rise")
def f_rise(image):
    img = _enhance(_sepia(image, 0.25), brightness=1.05, contrast=0.9, color=0.9)
    return _glow(img, radius=6, alpha=0.15)


@register("Instagram Style", "sierra", "Sierra")
def f_sierra(image):
    img = _enhance(_fade(image, 25), contrast=0.95, color=1.3, brightness=1.02)
    return _vignette(_temperature(img, 0.25), 0.4)


@register("Instagram Style", "hudson", "Hudson")
def f_hudson(image):
    img = _enhance(image, brightness=1.15, contrast=0.92, color=1.1)
    img = _curve(img, b_pts=[(0, 25), (255, 255)])
    return _vignette(img, 0.35)


@register("Instagram Style", "willow", "Willow")
def f_willow(image):
    img = _enhance(image, color=0.08, brightness=1.02, contrast=0.95)
    return _overlay(_sepia(img, 0.3), (212, 205, 199), 0.06)


@register("Instagram Style", "inkwell", "Inkwell")
def f_inkwell(image):
    return _enhance(_grayscale(image), contrast=1.1, brightness=1.08)


# =========================================================================== #
# Black & White
# =========================================================================== #
@register("Black & White", "mono", "Mono")
def f_mono(image):
    return _grayscale(image)


@register("Black & White", "noir", "Noir")
def f_noir(image):
    return _vignette(_enhance(_grayscale(image), contrast=1.35, brightness=0.95), 0.5)


@register("Black & White", "bw_film", "Film")
def f_bw_film(image):
    return _grain(_fade(_grayscale(image), 30), 9)


@register("Black & White", "high_contrast", "High Contrast")
def f_high_contrast(image):
    return _enhance(_grayscale(image), contrast=1.6, brightness=1.02)


@register("Black & White", "soft_bw", "Soft B&W")
def f_soft_bw(image):
    return _enhance(_fade(_grayscale(image), 20), contrast=0.9, brightness=1.06)


# =========================================================================== #
# Vintage
# =========================================================================== #
@register("Vintage", "vintage", "Vintage")
def f_vintage(image):
    img = _enhance(_sepia(image, 0.3), color=0.8, contrast=0.95)
    return _vignette(_fade(img, 35), 0.4)


@register("Vintage", "retro", "Retro")
def f_retro(image):
    img = _enhance(_temperature(image, 0.6), color=1.15, contrast=0.92)
    return _curve(_fade(img, 28), g_pts=[(0, 10), (255, 250)])


@register("Vintage", "sepia", "Sepia")
def f_sepia_filter(image):
    return _enhance(_sepia(image, 1.0), brightness=1.03)


@register("Vintage", "old_film", "Old Film")
def f_old_film(image):
    img = _sepia(_grayscale(image), 0.35)
    return _grain(_vignette(_fade(img, 40), 0.5), 14)


@register("Vintage", "dust", "Dust")
def f_dust(image):
    img = _enhance(_fade(image, 35), color=0.85, contrast=0.95)
    return _grain(img, 20)


@register("Vintage", "1970", "1970")
def f_1970(image):
    img = _enhance(image, contrast=0.9, color=1.1)
    return _curve(_fade(img, 30), r_pts=[(0, 40), (255, 255)],
                  b_pts=[(0, 0), (255, 215)])


@register("Vintage", "1980", "1980")
def f_1980(image):
    img = _enhance(image, color=1.25, contrast=1.05, brightness=1.05)
    return _split_tone(_fade(img, 20), (0, 120, 130), (255, 170, 120), 0.10)


@register("Vintage", "polaroid", "Polaroid")
def f_polaroid(image):
    img = _enhance(image, brightness=1.1, contrast=0.85, color=0.9)
    img = _curve(img, b_pts=[(0, 20), (255, 255)], g_pts=[(0, 10), (255, 255)])
    return _vignette(_fade(img, 30), 0.25)


# =========================================================================== #
# Cinematic
# =========================================================================== #
@register("Cinematic", "teal_orange", "Teal Orange")
def f_teal_orange(image):
    img = _enhance(image, contrast=1.15, color=1.1)
    return _split_tone(img, (0, 108, 128), (255, 160, 80), 0.16)


@register("Cinematic", "moody", "Moody")
def f_moody(image):
    img = _enhance(image, brightness=0.92, contrast=1.2, color=0.8)
    return _split_tone(img, (20, 45, 60), (220, 215, 200), 0.12)


@register("Cinematic", "dark_cinema", "Dark Cinema")
def f_dark_cinema(image):
    img = _enhance(image, brightness=0.85, contrast=1.3, color=0.88)
    return _vignette(img, 0.55)


@register("Cinematic", "hdr", "HDR")
def f_hdr(image):
    img = _rgb(image)
    # Big-radius unsharp = local contrast (clarity); small radius = detail pop.
    img = img.filter(ImageFilter.UnsharpMask(radius=60, percent=40, threshold=2))
    img = img.filter(ImageFilter.UnsharpMask(radius=3, percent=110, threshold=2))
    return _enhance(img, color=1.2, contrast=1.05)


@register("Cinematic", "dramatic", "Dramatic")
def f_dramatic(image):
    img = _rgb(image).filter(ImageFilter.UnsharpMask(radius=40, percent=55, threshold=2))
    return _vignette(_enhance(img, contrast=1.35, color=0.85), 0.45)


@register("Cinematic", "film_look", "Film Look")
def f_film_look(image):
    img = _curve(image, all_pts=[(0, 25), (64, 60), (192, 205), (255, 240)])
    img = _split_tone(img, (30, 60, 55), (245, 235, 215), 0.08)
    return _grain(img, 6)


# =========================================================================== #
# Artistic
# =========================================================================== #
@register("Artistic", "sketch", "Sketch")
def f_sketch(image):
    gray = _rgb(image).convert("L")
    inverted_blur = ImageOps.invert(gray).filter(ImageFilter.GaussianBlur(21))
    g = np.asarray(gray).astype(np.float32)
    b = np.asarray(inverted_blur).astype(np.float32)
    # Color-dodge blend produces the pencil-sketch look.
    dodge = np.clip(g * 255.0 / np.maximum(255.0 - b, 1.0), 0, 255)
    return Image.fromarray(dodge.astype("uint8")).convert("RGB")


@register("Artistic", "pencil", "Pencil")
def f_pencil(image):
    sketch = f_sketch(image)
    # Keep a whisper of the original color for a colored-pencil feel.
    return _enhance(Image.blend(sketch, _rgb(image), 0.22), contrast=1.05)


@register("Artistic", "cartoon", "Cartoon")
def f_cartoon(image):
    img = _rgb(image)
    flat = ImageOps.posterize(img.filter(ImageFilter.MedianFilter(7)), 3)
    flat = _enhance(flat, color=1.4, brightness=1.05)
    edges = img.convert("L").filter(ImageFilter.FIND_EDGES).filter(ImageFilter.MaxFilter(3))
    edge_mask = edges.point(lambda p: 255 if p > 60 else 0)
    ink = Image.new("RGB", img.size, (25, 25, 30))
    return Image.composite(ink, flat, edge_mask)


@register("Artistic", "oil_paint", "Oil Paint")
def f_oil_paint(image):
    img = _rgb(image).filter(ImageFilter.ModeFilter(6)).filter(ImageFilter.SMOOTH_MORE)
    return _enhance(img, color=1.3, contrast=1.08)


@register("Artistic", "watercolor", "Watercolor")
def f_watercolor(image):
    img = _rgb(image).filter(ImageFilter.MedianFilter(5)).filter(ImageFilter.GaussianBlur(1))
    img = _enhance(img, color=0.85, brightness=1.08, contrast=0.92)
    return _fade(img, 18)


# =========================================================================== #
# Color Effects
# =========================================================================== #
@register("Color Effects", "vibrance", "Vibrance")
def f_vibrance(image):
    """Boost muted colors more than already-saturated ones."""
    arr = np.asarray(_rgb(image)).astype(np.float32)
    mean = arr.mean(axis=2, keepdims=True)
    sat = (arr.max(axis=2, keepdims=True) - arr.min(axis=2, keepdims=True)) / 255.0
    boost = 1.0 + 0.45 * (1.0 - sat)  # weaker push where saturation is high
    out = np.clip(mean + (arr - mean) * boost, 0, 255)
    return Image.fromarray(out.astype("uint8"))


@register("Color Effects", "saturation_boost", "Saturation Boost")
def f_saturation_boost(image):
    return _enhance(image, color=1.6)


@register("Color Effects", "color_pop", "Color Pop")
def f_color_pop(image):
    return _enhance(image, color=1.45, contrast=1.18, brightness=1.02)


@register("Color Effects", "pastel", "Pastel")
def f_pastel(image):
    img = _enhance(image, brightness=1.12, color=0.72, contrast=0.9)
    return _fade(img, 35)


@register("Color Effects", "dream", "Dream")
def f_dream(image):
    img = _glow(image, radius=8, alpha=0.4)
    return _enhance(_fade(img, 15), brightness=1.05, color=1.1)


@register("Color Effects", "neon", "Neon")
def f_neon(image):
    img = _enhance(image, color=1.8, contrast=1.25)
    img = _split_tone(img, (40, 0, 90), (0, 240, 255), 0.12)
    return _glow(img, radius=4, alpha=0.2)


# Portrait filters (background blur) live in their own module because they
# depend on OpenCV; importing at the bottom lets them self-register using
# the decorator above. If OpenCV is missing they silently don't register.
from . import background  # noqa: E402,F401
