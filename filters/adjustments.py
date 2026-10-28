"""
Manual adjustment pipeline.

apply_adjustments(image, params) takes the working image plus a dict of
slider values and returns a new image, non-destructively. The heavy math
runs in a single float32 NumPy pass (one array conversion in, one out);
convolution-style ops (blur, sharpen, noise reduction) use Pillow's C
filters at the end of the pipeline.

The frontend mirrors DEFAULTS/RANGES; the server clamps everything again,
so hostile payloads can't push values out of range.
"""

import numpy as np
from PIL import Image, ImageFilter

from .filters import _grain, _rgb, _vignette

# Neutral value for every supported slider.
DEFAULTS = {
    "brightness": 100,       # 0..200, 100 = unchanged
    "contrast": 100,         # 0..200
    "exposure": 0,           # -100..100  (± one photographic stop)
    "highlights": 0,         # -100..100
    "shadows": 0,            # -100..100
    "whites": 0,             # -100..100
    "blacks": 0,             # -100..100
    "temperature": 0,        # -100 (cool) .. 100 (warm)
    "tint": 0,               # -100 (green) .. 100 (magenta)
    "saturation": 100,       # 0..200
    "vibrance": 0,           # -100..100
    "gamma": 100,            # 50..250, 100 = 1.0
    "hue": 0,                # -180..180 degrees
    "sharpness": 0,          # 0..100
    "blur": 0,               # 0..100
    "noise_reduction": 0,    # 0..100
    "vignette": 0,           # 0..100
    "grain": 0,              # 0..100
    "opacity": 100,          # 0..100 - overall effect strength
}

RANGES = {
    "brightness": (0, 200),
    "contrast": (0, 200),
    "exposure": (-100, 100),
    "highlights": (-100, 100),
    "shadows": (-100, 100),
    "whites": (-100, 100),
    "blacks": (-100, 100),
    "temperature": (-100, 100),
    "tint": (-100, 100),
    "saturation": (0, 200),
    "vibrance": (-100, 100),
    "gamma": (50, 250),
    "hue": (-180, 180),
    "sharpness": (0, 100),
    "blur": (0, 100),
    "noise_reduction": (0, 100),
    "vignette": (0, 100),
    "grain": (0, 100),
    "opacity": (0, 100),
}


def clean_params(params):
    """
    Normalize a client payload: keep known keys only, coerce to float,
    clamp into range, and fill in defaults for anything missing/invalid.
    """
    cleaned = {}
    params = params if isinstance(params, dict) else {}
    for key, default in DEFAULTS.items():
        try:
            value = float(params.get(key, default))
        except (TypeError, ValueError):
            value = float(default)
        lo, hi = RANGES[key]
        cleaned[key] = min(hi, max(lo, value))
    return cleaned


def is_identity(params):
    """True when every slider sits at its neutral default."""
    return all(params[k] == DEFAULTS[k] for k in DEFAULTS)


def _hue_matrix(degrees):
    """RGB hue-rotation matrix (SVG feColorMatrix formulation)."""
    a = np.deg2rad(degrees)
    c, s = np.cos(a), np.sin(a)
    return np.array(
        [
            [0.213 + 0.787 * c - 0.213 * s, 0.715 - 0.715 * c - 0.715 * s, 0.072 - 0.072 * c + 0.787 * s],
            [0.213 - 0.213 * c + 0.143 * s, 0.715 + 0.285 * c + 0.140 * s, 0.072 - 0.072 * c - 0.283 * s],
            [0.213 - 0.213 * c - 0.787 * s, 0.715 - 0.715 * c + 0.715 * s, 0.072 + 0.928 * c + 0.072 * s],
        ],
        dtype=np.float32,
    )


def apply_adjustments(image, params):
    """
    Apply cleaned adjustment params to `image` and return a new RGB image.
    `params` must come from clean_params(). Opacity is NOT handled here -
    the caller blends against its own base (preview vs full-res original).
    """
    img = _rgb(image)
    if is_identity(params):
        return img.copy()

    p = params
    arr = np.asarray(img).astype(np.float32)

    # ---- Global tone ------------------------------------------------- #
    if p["exposure"]:
        arr *= 2.0 ** (p["exposure"] / 100.0)          # ± one stop
    if p["brightness"] != 100:
        arr *= p["brightness"] / 100.0
    if p["contrast"] != 100:
        arr = (arr - 128.0) * (p["contrast"] / 100.0) + 128.0
    if p["gamma"] != 100:
        arr = np.clip(arr, 0, 255)
        arr = 255.0 * (arr / 255.0) ** (100.0 / p["gamma"])

    # ---- Tonal regions (luminance-weighted lifts/crushes) ------------ #
    if p["highlights"] or p["shadows"] or p["whites"] or p["blacks"]:
        arr = np.clip(arr, 0, 255)
        lum = arr.mean(axis=2, keepdims=True) / 255.0
        if p["highlights"]:
            weight = np.clip((lum - 0.55) / 0.45, 0, 1) ** 1.5
            arr += (p["highlights"] / 100.0) * 60.0 * weight
        if p["shadows"]:
            weight = np.clip((0.45 - lum) / 0.45, 0, 1) ** 1.5
            arr += (p["shadows"] / 100.0) * 60.0 * weight
        if p["whites"]:
            weight = np.clip((lum - 0.8) / 0.2, 0, 1)
            arr += (p["whites"] / 100.0) * 45.0 * weight
        if p["blacks"]:
            weight = np.clip((0.2 - lum) / 0.2, 0, 1)
            arr += (p["blacks"] / 100.0) * 45.0 * weight

    # ---- White balance ------------------------------------------------ #
    if p["temperature"]:
        arr[..., 0] += p["temperature"] / 100.0 * 30.0
        arr[..., 2] -= p["temperature"] / 100.0 * 30.0
    if p["tint"]:
        arr[..., 1] -= p["tint"] / 100.0 * 30.0

    # ---- Color ------------------------------------------------------- #
    if p["hue"]:
        arr = np.clip(arr, 0, 255) @ _hue_matrix(p["hue"]).T
    if p["saturation"] != 100 or p["vibrance"]:
        arr = np.clip(arr, 0, 255)
        lum = arr.mean(axis=2, keepdims=True)
        factor = p["saturation"] / 100.0
        if p["vibrance"]:
            # Vibrance pushes muted colors harder than saturated ones.
            sat = (arr.max(axis=2, keepdims=True) - arr.min(axis=2, keepdims=True)) / 255.0
            factor = factor + (p["vibrance"] / 100.0) * (1.0 - sat)
        arr = lum + (arr - lum) * factor

    result = Image.fromarray(np.clip(arr, 0, 255).astype("uint8"))

    # ---- Detail (Pillow's C filters) ---------------------------------- #
    if p["noise_reduction"]:
        smooth = result.filter(ImageFilter.MedianFilter(3))
        result = Image.blend(result, smooth, p["noise_reduction"] / 100.0)
    if p["blur"]:
        max_radius = max(result.size) / 160.0  # scales with resolution
        result = result.filter(ImageFilter.GaussianBlur(p["blur"] / 100.0 * max_radius))
    if p["sharpness"]:
        result = result.filter(
            ImageFilter.UnsharpMask(radius=2, percent=int(p["sharpness"] * 1.5), threshold=2)
        )

    # ---- Finishing ----------------------------------------------------- #
    if p["vignette"]:
        result = _vignette(result, p["vignette"] / 100.0 * 0.8)
    if p["grain"]:
        result = _grain(result, p["grain"] / 100.0 * 25.0)

    return result
