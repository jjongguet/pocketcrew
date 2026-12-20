#!/usr/bin/env python3
"""Materialize the PocketCrew PWA/launcher icons from the brand assets.

The icon artwork lives in brand/pocketcrew-icon-*.png (A2 warm amber
coral pocket-crew symbol, #FF9A2E -> #FF4F6D, ink glyph #0D0F12). This script only copies
those files to the paths the gateway serves at the web root and to the
Android res folders, so the generated copies stay out of git.
"""
import os
import shutil
import sys

BRAND_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "brand")

# (canvas size, output path relative to base_dir)
WEB_ICONS = [
    (16, "icon-16.png"),
    (32, "icon-32.png"),
    (180, "icon-180.png"),
    (192, "icon-192.png"),
    (512, "icon-512.png"),
]
ANDROID_ICONS = [
    (192, "android/res/mipmap-xxhdpi/ic_launcher.png"),
    (512, "android/res/mipmap-xxxhdpi/ic_launcher.png"),
]


def generate_icons(base_dir=".", *, web_only=False):
    targets = list(WEB_ICONS) + ([] if web_only else ANDROID_ICONS)
    written = []
    for size, rel in targets:
        src = os.path.join(BRAND_DIR, f"pocketcrew-icon-{size}.png")
        if not os.path.isfile(src):
            raise FileNotFoundError(f"brand icon source missing: {src}")
        path = os.path.join(base_dir, rel)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        shutil.copyfile(src, path)
        written.append(path)
    return written


if __name__ == "__main__":
    web_only = "--web-only" in sys.argv[1:]
    generate_icons(".", web_only=web_only)
    print("icons written")
