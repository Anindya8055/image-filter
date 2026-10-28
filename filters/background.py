"""
Background blur (portrait effect).

Subject segmentation uses OpenCV GrabCut initialized with a generous
centered rectangle - a solid heuristic for portraits and product shots
without shipping an ML model. Segmentation runs at a small working size
for speed; the feathered mask is upscaled to composite the sharp subject
over a blurred background at any resolution.

Registered as regular filters, so previews, thumbnails, adjustments and
full-resolution downloads all work with no special cases. The module
degrades gracefully: if OpenCV is unavailable, the filters simply don't
register and the rest of the app is unaffected.
"""

import numpy as np
from PIL import Image, ImageFilter

from .filters import _rgb, register

try:
    import cv2
except ImportError:  # pragma: no cover - optional dependency
    cv2 = None

_SEG_WORK_SIZE = 480  # GrabCut working resolution (speed/quality tradeoff)


def _subject_mask(image):
    """
    Return a float32 HxW mask in [0, 1] - 1.0 on the subject.

    Falls back to a soft centered ellipse if GrabCut finds nothing usable
    (e.g. flat/synthetic images with no color structure).
    """
    img = _rgb(image)
    w, h = img.size
    scale = _SEG_WORK_SIZE / max(w, h)
    sw, sh = max(int(w * scale), 32), max(int(h * scale), 32)
    small = np.asarray(img.resize((sw, sh), Image.BILINEAR))[:, :, ::-1]  # RGB->BGR

    mask = np.zeros((sh, sw), np.uint8)
    rect = (int(sw * 0.06), int(sh * 0.04), int(sw * 0.88), int(sh * 0.92))
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    try:
        cv2.grabCut(small.copy(), mask, rect, bgd, fgd, 4, cv2.GC_INIT_WITH_RECT)
        fg = np.isin(mask, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.float32)
    except cv2.error:
        fg = np.zeros((sh, sw), np.float32)

    coverage = fg.mean()
    if coverage < 0.05 or coverage > 0.98:
        # Degenerate segmentation - fall back to a centered ellipse prior.
        yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
        d = ((xx - sw / 2) / (sw * 0.38)) ** 2 + ((yy - sh / 2) / (sh * 0.44)) ** 2
        fg = np.clip(1.6 - d, 0, 1).clip(0, 1)

    # Feather the edge so the composite has no hard seams.
    feather = max(3, int(min(sw, sh) * 0.02)) | 1  # odd kernel size
    fg = cv2.GaussianBlur(fg, (feather, feather), 0)

    fg_full = cv2.resize(fg, (w, h), interpolation=cv2.INTER_LINEAR)
    return np.clip(fg_full, 0.0, 1.0)


def _blur_background(image, radius_frac):
    """Sharp subject composited over a background blurred by radius_frac."""
    img = _rgb(image)
    mask = _subject_mask(img)[..., None]
    radius = max(2.0, max(img.size) * radius_frac)
    blurred = img.filter(ImageFilter.GaussianBlur(radius))
    sharp = np.asarray(img).astype(np.float32)
    soft = np.asarray(blurred).astype(np.float32)
    out = sharp * mask + soft * (1.0 - mask)
    return Image.fromarray(np.clip(out, 0, 255).astype("uint8"))


if cv2 is not None:

    @register("Portrait", "bg_blur", "Background Blur")
    def f_bg_blur(image):
        return _blur_background(image, radius_frac=0.012)

    @register("Portrait", "bg_blur_strong", "Strong Bokeh")
    def f_bg_blur_strong(image):
        return _blur_background(image, radius_frac=0.028)
