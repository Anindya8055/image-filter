"""
LUT (.cube) support.

Parses Adobe/IWLTBAP-style .cube files (3D LUTs, with 1D fallback) and
applies them with vectorized trilinear interpolation. Parsed LUTs are
persisted as .npz files so a LUT is parsed exactly once per upload.

A user-imported LUT becomes a filter with the key "lut_<32hex>", resolved
dynamically alongside the static registry (see resolve_filter in app.py).
"""

import os
import re

import numpy as np
from PIL import Image

from .utils import ValidationError

# Sane limits: a 65^3 LUT is the de-facto professional maximum.
MAX_LUT_SIZE_3D = 65
MAX_LUT_SIZE_1D = 4096
MAX_FILE_BYTES = 2 * 1024 * 1024

LUT_KEY_RE = re.compile(r"^lut_([0-9a-f]{32})$")


def parse_cube(text):
    """
    Parse .cube file text. Returns (table, domain_min, domain_max) where
    table has shape (N, N, N, 3) for 3D LUTs (indexed [b][g][r] per the
    spec's red-fastest data ordering) or (N, 3) for 1D LUTs.
    """
    size_3d = size_1d = None
    domain_min = np.zeros(3, dtype=np.float32)
    domain_max = np.ones(3, dtype=np.float32)
    rows = []

    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("TITLE"):
            continue
        if upper.startswith("LUT_3D_SIZE"):
            size_3d = int(line.split()[-1])
        elif upper.startswith("LUT_1D_SIZE"):
            size_1d = int(line.split()[-1])
        elif upper.startswith("DOMAIN_MIN"):
            domain_min = np.array([float(v) for v in line.split()[1:4]], dtype=np.float32)
        elif upper.startswith("DOMAIN_MAX"):
            domain_max = np.array([float(v) for v in line.split()[1:4]], dtype=np.float32)
        else:
            parts = line.split()
            if len(parts) == 3:
                try:
                    rows.append([float(p) for p in parts])
                except ValueError:
                    raise ValidationError("Invalid number in LUT data.")

    if size_3d:
        if not 2 <= size_3d <= MAX_LUT_SIZE_3D:
            raise ValidationError(f"3D LUT size must be 2-{MAX_LUT_SIZE_3D}.")
        if len(rows) != size_3d**3:
            raise ValidationError(
                f"LUT data has {len(rows)} rows, expected {size_3d ** 3}."
            )
        table = np.asarray(rows, dtype=np.float32).reshape(size_3d, size_3d, size_3d, 3)
    elif size_1d:
        if not 2 <= size_1d <= MAX_LUT_SIZE_1D:
            raise ValidationError(f"1D LUT size must be 2-{MAX_LUT_SIZE_1D}.")
        if len(rows) != size_1d:
            raise ValidationError(f"LUT data has {len(rows)} rows, expected {size_1d}.")
        table = np.asarray(rows, dtype=np.float32)
    else:
        raise ValidationError("Not a valid .cube file (missing LUT_3D_SIZE / LUT_1D_SIZE).")

    if np.any(domain_max <= domain_min):
        raise ValidationError("Invalid LUT domain.")
    return table, domain_min, domain_max


def save_lut(path, table, domain_min, domain_max, label):
    np.savez_compressed(path, table=table, dmin=domain_min, dmax=domain_max,
                        label=np.array(label))


def load_lut(path):
    if not os.path.isfile(path):
        raise ValidationError("LUT not found. It may have expired - please import it again.")
    data = np.load(path, allow_pickle=False)
    return data["table"], data["dmin"], data["dmax"], str(data["label"])


def apply_lut(image, table, domain_min, domain_max):
    """Apply a parsed LUT to a PIL image (trilinear for 3D, linear for 1D)."""
    img = image.convert("RGB") if image.mode != "RGB" else image
    arr = np.asarray(img).astype(np.float32) / 255.0
    # Normalize into the LUT's domain.
    arr = np.clip((arr - domain_min) / (domain_max - domain_min), 0.0, 1.0)

    if table.ndim == 2:  # 1D LUT: independent per-channel curve
        n = table.shape[0]
        x = arr * (n - 1)
        x0 = np.clip(np.floor(x).astype(np.int32), 0, n - 2)
        f = x - x0
        out = np.empty_like(arr)
        for ch in range(3):
            lo = table[x0[..., ch], ch]
            hi = table[x0[..., ch] + 1, ch]
            out[..., ch] = lo + (hi - lo) * f[..., ch]
    else:  # 3D LUT: trilinear interpolation, table indexed [b][g][r]
        n = table.shape[0]
        x = arr * (n - 1)
        x0 = np.clip(np.floor(x).astype(np.int32), 0, n - 2)
        f = (x - x0)[..., None]  # broadcast over the RGB output axis
        r0, g0, b0 = x0[..., 0], x0[..., 1], x0[..., 2]
        fr, fg, fb = f[..., 0, :], f[..., 1, :], f[..., 2, :]

        def corner(dr, dg, db):
            return table[b0 + db, g0 + dg, r0 + dr]

        # Interpolate along red, then green, then blue.
        c00 = corner(0, 0, 0) * (1 - fr) + corner(1, 0, 0) * fr
        c10 = corner(0, 1, 0) * (1 - fr) + corner(1, 1, 0) * fr
        c01 = corner(0, 0, 1) * (1 - fr) + corner(1, 0, 1) * fr
        c11 = corner(0, 1, 1) * (1 - fr) + corner(1, 1, 1) * fr
        c0 = c00 * (1 - fg) + c10 * fg
        c1 = c01 * (1 - fg) + c11 * fg
        out = c0 * (1 - fb) + c1 * fb

    return Image.fromarray((np.clip(out, 0, 1) * 255).astype("uint8"))
