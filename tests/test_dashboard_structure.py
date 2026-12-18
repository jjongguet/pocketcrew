"""Dashboard HTML structure, accessibility, deep-link, and zero-native-dialog tests."""
import re
import unittest
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_HTML = ROOT / "dashboard.html"


class StructureParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_script = False
        self.tags = Counter()
        self.roles = Counter()
        self.ids = []
        self.by_id = {}
        self.nav_views = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        if t == "script":
            self._in_script = True
            return
        if self._in_script:
            return
        attr_map = {k.lower(): v for k, v in attrs}
        self.tags[t] += 1
        if "role" in attr_map:
            self.roles[attr_map["role"]] += 1
        if "id" in attr_map and attr_map["id"]:
            self.ids.append(attr_map["id"])
            self.by_id[attr_map["id"]] = (t, attr_map)
        if "data-view" in attr_map and t == "button":
            self.nav_views.append(attr_map["data-view"])

    def handle_endtag(self, tag):
        if tag.lower() == "script":
            self._in_script = False


def strip_js_comments_and_strings(js_text):
    pattern = re.compile(
        r"//[^\n]*|/\*.*?\*/|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`",
        re.S,
    )
    return pattern.sub(" ", js_text)


class DashboardStructureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = DASHBOARD_HTML.read_text(encoding="utf-8")
        cls.parsed = StructureParser()
        cls.parsed.feed(cls.html)
        cls.scripts = "\n".join(
            m.group(1) for m in re.finditer(r"<script(?:\s[^>]*)?>(.*?)</script>", cls.html, re.S | re.I)
        )

    def test_aria_landmarks_present(self):
        self.assertEqual(self.parsed.tags["main"], 1, "expected exactly one <main> landmark")
        self.assertEqual(self.parsed.tags["aside"], 1, "expected one <aside> landmark")
        self.assertGreaterEqual(
            self.parsed.tags["nav"] + self.parsed.roles["navigation"], 1,
            "expected a <nav> or role='navigation' landmark",
        )
        self.assertGreaterEqual(
            self.parsed.tags["header"] + self.parsed.roles["banner"], 1,
            "expected a <header> or role='banner' landmark",
        )
        self.assertGreaterEqual(self.parsed.tags["h1"], 1, "expected top-level <h1> heading")

    def test_dialog_and_modal_ids_and_aria_semantics(self):
        self.assertIn("drawer-wrap", self.parsed.by_id)
        self.assertIn("drawer", self.parsed.by_id)
        _, drawer_attrs = self.parsed.by_id["drawer"]
        self.assertEqual(drawer_attrs.get("role"), "dialog")
        self.assertEqual(drawer_attrs.get("aria-modal"), "true")
        self.assertTrue(drawer_attrs.get("aria-label") or drawer_attrs.get("aria-labelledby"))
        for mid in ("pv-modal", "cfm-modal", "cmdk-modal", "kbd-modal"):
            self.assertIn(mid, self.parsed.by_id, f"missing modal #{mid}")
            _, mattrs = self.parsed.by_id[mid]
            self.assertEqual(mattrs.get("aria-modal"), "true")

    def test_no_duplicate_static_ids_and_sidebar_views_match_sections(self):
        dups = [k for k, v in Counter(self.parsed.ids).items() if v > 1]
        self.assertEqual(dups, [], f"duplicate static HTML IDs: {dups}")
        self.assertGreaterEqual(len(self.parsed.nav_views), 7)
        for v in self.parsed.nav_views:
            self.assertIn(f"view-{v}", self.parsed.by_id, f"missing <section id='view-{v}'>")
        for req_id in ("search", "job-to", "job-title", "job-kind", "job-parent",
                       "job-blocked", "plan-title", "ag-id", "ag-name", "graph-svg",
                       "toast-stack", "conn-banner"):
            self.assertIn(req_id, self.parsed.by_id, f"missing required element #{req_id}")

    def test_deep_link_support_markers(self):
        for marker in ("URLSearchParams", "location.search", "replaceState", "pushState", "popstate"):
            self.assertIn(marker, self.scripts, f"missing deep-link marker: {marker}")
        self.assertRegex(self.scripts, r"""qs\.get\(['"]goal['"]\)""")
        self.assertRegex(self.scripts, r"""qs\.get\(['"]job['"]\)""")

    def test_zero_raw_browser_alert_confirm_prompt_calls(self):
        code_only = strip_js_comments_and_strings(self.scripts)
        hits = re.findall(r"(?<![.\w$])(?:window\.)?(alert|confirm|prompt)\s*\(", code_only)
        self.assertEqual(
            hits, [],
            f"Found {len(hits)} raw browser dialog calls ({Counter(hits)}). "
            "Use in-app toast/confirm modal instead.",
        )

    def test_global_sub_and_link_styles_defined(self):
        self.assertIn(".sub{", self.html)
        self.assertIn("color-scheme:dark", self.html)
        self.assertIn("a{color:var(--accent-text)", self.html)
