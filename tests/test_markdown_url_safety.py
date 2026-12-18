"""Markdown & URL safety regression tests (frontend JS + backend API)."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

from tests._harness import GatewayTestCase

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_HTML = ROOT / "dashboard.html"


def extract_md_block(html_text):
    esc_start = html_text.index("function esc(")
    esc_end = html_text.index("\n", esc_start) + 1
    md_start = html_text.index("function mdSafeUrl(")
    md_fn = html_text.index("function md(", md_start)
    depth = 0
    seen_open = False
    for idx in range(md_fn, len(html_text)):
        ch = html_text[idx]
        if ch == "{":
            depth += 1
            seen_open = True
        elif ch == "}":
            depth -= 1
            if seen_open and depth == 0:
                return html_text[esc_start:esc_end] + "\n" + html_text[md_start:idx + 1]
    raise AssertionError("could not locate closing brace of md()")


class FrontendMarkdownSafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = DASHBOARD_HTML.read_text(encoding="utf-8")
        cls.md_js = extract_md_block(cls.html)
        cls.node_bin = shutil.which("node")

    def _eval_node(self, expr_js):
        if not self.node_bin:
            self.skipTest("node not installed")
        script = f"{self.md_js}\nconsole.log(JSON.stringify({expr_js}));"
        res = subprocess.run([self.node_bin, "-e", script],
                             capture_output=True, text=True, check=True)
        return json.loads(res.stdout)

    def test_md_safe_url_blocks_dangerous_schemes(self):
        bad_urls = [
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "  javascript:alert(1)",
            "java\tscript:alert(1)",
            "java\nscript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
            "data:image/svg+xml,<svg onload=alert(1)>",
            "data:image/png;base64,iVBORw0KGgo=",
            "vbscript:msgbox(1)",
            "file:///etc/passwd",
            "blob:https://example.com/1",
            "//evil.example/phish",
            "",
            "   ",
        ]
        results = self._eval_node(
            f"{json.dumps(bad_urls)}.map(u => [u, mdSafeUrl(u, false), mdSafeUrl(u, true)])"
        )
        for url, link_ok, img_ok in results:
            self.assertFalse(link_ok, f"mdSafeUrl(link) must block {url!r}")
            self.assertFalse(img_ok, f"mdSafeUrl(img) must block {url!r}")

    def test_md_safe_url_allows_safe_schemes_and_blocks_mailto_in_img(self):
        link_cases = [
            ("https://example.com/a?b=1", True, True),
            ("http://127.0.0.1:8787/files/1", True, True),
            ("/files/42", True, True),
            ("mailto:owner@example.com", True, False),
            ("#section-1", True, False),
            ("./doc.md", True, False),
            ("../readme.md", True, False),
        ]
        urls = [c[0] for c in link_cases]
        results = self._eval_node(
            f"{json.dumps(urls)}.map(u => [mdSafeUrl(u, false), mdSafeUrl(u, true)])"
        )
        for (url, exp_link, exp_img), (got_link, got_img) in zip(link_cases, results):
            self.assertEqual(got_link, exp_link, f"link mismatch for {url!r}")
            self.assertEqual(got_img, exp_img, f"img mismatch for {url!r}")

    def test_md_renderer_neutralizes_xss_and_unsafe_links(self):
        payloads = [
            "[click](javascript:alert(1))",
            "[click](JAVASCRIPT:alert(1))",
            "[click](data:text/html,<script>alert(1)</script>)",
            "![img](javascript:alert(1))",
            "![img](data:image/svg+xml,<svg/onload=alert(1)>)",
            "<javascript:alert(1)>",
            "<script>alert(1)</script>",
            '<img src=x onerror="alert(1)">',
            '<a href="javascript:alert(1)">evil</a>',
            '[x](https://example.com/"onclick="alert(1))',
        ]
        rendered = self._eval_node(f"{json.dumps(payloads)}.map(p => md(p))")
        for src, html in zip(payloads, rendered):
            low = html.lower()
            self.assertNotIn("<script", low, f"raw <script> survived for {src!r}: {html}")
            self.assertNotRegex(low, r"<[a-z][^>]*\son[a-z]+\s*=", f"event handler attribute survived for {src!r}: {html}")
            self.assertNotIn('href="javascript:', low, f"javascript href for {src!r}: {html}")
            self.assertNotIn('href="data:', low, f"data href for {src!r}: {html}")
            self.assertNotIn('src="javascript:', low, f"javascript src for {src!r}: {html}")
            self.assertNotIn('src="data:', low, f"data src for {src!r}: {html}")
            self.assertNotIn('"onclick="', low, f"attribute breakout for {src!r}: {html}")

    def test_safe_link_html_and_md_links_use_noopener_noreferrer(self):
        out = self._eval_node("[md('[docs](https://example.com)'), safeLinkHtml('javascript:alert(1)', 'bad'), safeLinkHtml('https://example.com', 'ok')]")
        self.assertIn('href="https://example.com"', out[0])
        self.assertIn('rel="noopener noreferrer"', out[0])
        self.assertNotIn("href=", out[1])
        self.assertIn('rel="noopener noreferrer"', out[2])


class BackendUrlAndFileSafetyTest(GatewayTestCase):
    def test_update_url_blocks_javascript_and_data_schemes(self):
        code, r, _ = self.req("POST", "/jobs", {
            "to_agent": "coordinator", "kind": "goal",
            "title": "url test goal", "acceptance": "verified",
        })
        self.assertEqual(code, 201)
        jid = r["job"]["id"]
        for bad in (
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "ftp://example.com/a.txt",
            "https://example.com/bad url",
        ):
            c, body, _ = self.req("POST", f"/jobs/{jid}/updates", {
                "type": "output", "title": "bad", "url": bad,
            })
            self.assertEqual(c, 400, f"expected 400 for {bad!r}, got {c} {body}")

        c, body, _ = self.req("POST", f"/jobs/{jid}/updates", {
            "type": "output", "title": "ok", "url": "https://example.com/report",
        })
        self.assertEqual(c, 201, body)

    def test_html_file_upload_forced_attachment_and_sandbox_csp(self):
        code, r, _ = self.req("POST", "/jobs", {
            "to_agent": "coordinator", "kind": "goal",
            "title": "file xss goal", "acceptance": "verified",
        })
        self.assertEqual(code, 201)
        jid = r["job"]["id"]
        self._created_file_dirs.append(jid)
        c, up, _ = self.req("POST", f"/jobs/{jid}/files?name=evil.html", raw=b"<script>alert(1)</script>")
        self.assertEqual(c, 201)
        fid = up["update_id"]
        c, _, hdrs = self.req("GET", f"/files/{fid}?inline=1")
        self.assertEqual(c, 200)
        self.assertTrue(hdrs.get("Content-Disposition", "").startswith("attachment"))
        self.assertEqual(hdrs.get("Content-Type"), "application/octet-stream")
        self.assertIn("sandbox", hdrs.get("Content-Security-Policy", ""))
