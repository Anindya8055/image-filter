"""
Production asset build: minifies static/css/style.css and static/js/app.js
into .min.css / .min.js next to them. The template serves the minified
files automatically whenever DEBUG is off (FLASK_ENV=production).

Run once at deploy time:  python build_assets.py
"""

import os

import rcssmin
import rjsmin

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ASSETS = [
    (os.path.join("static", "css", "style.css"), rcssmin.cssmin),
    (os.path.join("static", "js", "app.js"), rjsmin.jsmin),
]


def main():
    for rel_path, minify in ASSETS:
        src = os.path.join(BASE_DIR, rel_path)
        root, ext = os.path.splitext(src)
        dst = f"{root}.min{ext}"
        with open(src, encoding="utf-8") as fh:
            original = fh.read()
        minified = minify(original)
        with open(dst, "w", encoding="utf-8") as fh:
            fh.write(minified)
        saved = 100 - len(minified) * 100 // max(len(original), 1)
        print(f"{rel_path} -> {os.path.basename(dst)}  ({len(original):,} -> {len(minified):,} bytes, -{saved}%)")


if __name__ == "__main__":
    main()
