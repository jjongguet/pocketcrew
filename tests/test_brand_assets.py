"""Brand logo assets (A2 warm amber coral / 3-port pocket-crew symbol).

Checks the brand/ source files, their public serving by the gateway, and
the places they are wired into (dashboard header, favicons, manifest, README).
"""
import json
import os
import re
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import gateway

ROOT = Path(__file__).resolve().parent.parent
BRAND = ROOT / "brand"
ICON_SIZES = (16, 32, 180, 192, 512)
SVG_FILES = (
    "pocketcrew-symbol.svg",
    "pocketcrew-wordmark-light.svg",
    "pocketcrew-wordmark-dark.svg",
    "pocketcrew-lockup-light.svg",
    "pocketcrew-lockup-dark.svg",
    "pocketcrew-lockup-light-transparent.svg",
    "pocketcrew-lockup-dark-transparent.svg",
)


def png_size(data):
    """Width, height from a PNG IHDR chunk."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


class QuietHandler(gateway.Handler):
    def log_message(self, *_args):
        pass


class BrandAssetsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data_dir = Path(temp.name) / "data"
        self.data_dir.mkdir()
        self.tokens_path = Path(temp.name) / "tokens.json"
        self.tokens_path.write_text(json.dumps({"owner": "tok-owner"}))
        patches = (
            patch.object(gateway, "DB_PATH", self.data_dir / "gateway.db"),
            patch.object(gateway, "TOKENS_PATH", self.tokens_path),
            patch.object(gateway, "SESSION_SECRET_PATH", None),
            patch.object(gateway, "DEMO", False),
            patch.dict(os.environ, {"GW_OWNER_CIDRS": "", "GW_DATA_DIR": "",
                                    "GW_NOTIFY_CMD": "", "GW_NOTIFY_WEBHOOK": ""}),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        gateway.init_db()
        self.server = gateway.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def get(self, path):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        try:
            with urlopen(Request(url), timeout=5) as res:
                return res.status, res.headers, res.read()
        except HTTPError as res:
            with res:
                return res.code, res.headers, res.read()

    def test_svg_sources_are_outline_only_with_three_ports(self):
        for name in SVG_FILES:
            text = (BRAND / name).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("<svg"), name)
            for banned in ("<text", "<image", "href="):
                self.assertNotIn(banned, text, f"{name}: {banned}")

        symbol = (BRAND / "pocketcrew-symbol.svg").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"<circle\b", symbol)), 3)  # exactly 3 ports
        for color in ("#FF9A2E", "#FF4F6D", "#0D0F12"):  # A2 gradient + ink glyph
            self.assertIn(color, symbol)
        for name in ("pocketcrew-lockup-light.svg", "pocketcrew-lockup-dark.svg",
                     "pocketcrew-lockup-light-transparent.svg", "pocketcrew-lockup-dark-transparent.svg"):
            text = (BRAND / name).read_text(encoding="utf-8")
            self.assertIn("#FF9A2E", text)
            self.assertIn("#FF4F6D", text)
            self.assertEqual(len(re.findall(r"<circle\b", text)), 3)
        # README variants: only the full-canvas background rect is dropped
        for solid, clear in (("pocketcrew-lockup-light.svg", "pocketcrew-lockup-light-transparent.svg"),
                             ("pocketcrew-lockup-dark.svg", "pocketcrew-lockup-dark-transparent.svg")):
            s = (BRAND / solid).read_text(encoding="utf-8")
            t = (BRAND / clear).read_text(encoding="utf-8")
            self.assertEqual(len(s) - len(t), 48)
            self.assertNotIn('<rect width="1200" height="480"', t)

    def test_no_previous_palette_remnants(self):
        # Guard: the previous (blue) brand palette's tokens must not return after the A2 switch.
        banned = ("#3A" + "4FE8", "#16" + "A2FF", "A1-" + "ind" + "igo" + "-blue",
                  "deep" + " " + "ind" + "igo", "딥" + " " + "인디" + "고")
        files = list(BRAND.glob("*.svg")) + [
            BRAND / "README.md", ROOT / "README.md", ROOT / "dashboard.html",
            ROOT / "make-icons.py", ROOT / "manifest.webmanifest", ROOT / "sw.js",
            ROOT / "docs/assets/hero.svg", ROOT / "gateway.py",
        ]
        for path in files:
            text = path.read_text(encoding="utf-8")
            for token in banned:
                self.assertNotIn(token, text, f"{path.name}: {token}")

    def test_hero_uses_a2_accent(self):
        hero = (ROOT / "docs/assets/hero.svg").read_text(encoding="utf-8")
        self.assertIn("#FF9A2E", hero)
        self.assertIn("#FF4F6D", hero)
        self.assertNotIn("#22d3ee", hero)  # old cool cyan accent
        self.assertNotIn("#a3e635", hero)

    def test_png_sources_match_their_sizes(self):
        for size in ICON_SIZES:
            data = (BRAND / f"pocketcrew-icon-{size}.png").read_bytes()
            self.assertEqual(png_size(data), (size, size))

    def test_brand_files_and_icons_are_served_publicly(self):
        for name in SVG_FILES:
            status, headers, body = self.get(f"/brand/{name}")
            self.assertEqual(status, 200, name)
            self.assertEqual(headers.get("Content-Type"), "image/svg+xml")
            self.assertEqual(body, (BRAND / name).read_bytes())
            csp = headers.get("Content-Security-Policy", "")
            self.assertIn("default-src 'self'", csp)
            self.assertNotIn("sandbox", csp)

        for size in ICON_SIZES:
            status, headers, body = self.get(f"/icon-{size}.png")
            self.assertEqual(status, 200, size)
            self.assertEqual(headers.get("Content-Type"), "image/png")
            self.assertEqual(body, (BRAND / f"pocketcrew-icon-{size}.png").read_bytes())

        status, _, _ = self.get("/brand/unknown.svg")
        self.assertIn(status, (401, 404))  # not a public asset
        status, _, _ = self.get("/brand/%2e%2e/gateway.py")
        self.assertIn(status, (401, 404))  # never served (auth gate or not found)

    def test_dashboard_header_and_favicons_use_brand_assets(self):
        html = (ROOT / "dashboard.html").read_text(encoding="utf-8")
        logo = re.search(r'<div class="logo">.*?</div></div>', html, re.S)
        self.assertIsNotNone(logo)
        self.assertIn("/brand/pocketcrew-symbol.svg", logo.group(0))
        self.assertIn("/brand/pocketcrew-wordmark-dark.svg", logo.group(0))
        self.assertIn("에이전트 그룹웨어", logo.group(0))
        self.assertNotIn("🤖", logo.group(0))
        self.assertIn('rel="apple-touch-icon" sizes="180x180" href="/icon-180.png"', html)
        self.assertIn('type="image/svg+xml" href="/brand/pocketcrew-symbol.svg"', html)
        self.assertIn('sizes="32x32" href="/icon-32.png"', html)
        self.assertIn('sizes="16x16" href="/icon-16.png"', html)

    def test_manifest_and_readme_reference_the_brand_set(self):
        manifest = json.loads((ROOT / "manifest.webmanifest").read_text(encoding="utf-8"))
        icons = {i["src"]: i["sizes"] for i in manifest["icons"]}
        self.assertEqual(icons, {f"/icon-{s}.png": f"{s}x{s}" for s in ICON_SIZES})

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        head = readme[:1200]
        self.assertIn("brand/pocketcrew-lockup-light-transparent.svg", head)
        self.assertIn("brand/pocketcrew-lockup-dark-transparent.svg", head)
        self.assertIn("prefers-color-scheme: dark", head)
        self.assertIn('width="440"', head)
        for name in ("pocketcrew-lockup-light-transparent.svg", "pocketcrew-lockup-dark-transparent.svg"):
            self.assertTrue((ROOT / "brand" / name).is_file())


if __name__ == "__main__":
    unittest.main()
