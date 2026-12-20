"""Static integrity checks for dashboard.html and sw.js (zero external deps)."""
import re
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_HTML = ROOT / "dashboard.html"
SW_JS = ROOT / "sw.js"

REQUIRED_SW_API_BYPASS = {
    "/insights", "/templates", "/planning", "/health", "/usage", "/harness",
    "/jobs", "/agents", "/files", "/collab", "/graph", "/pair",
    "/session", "/whoami", "/export", "/updates", "/links", "/logout",
    "/rooms", "/search",
}

JS_BUILTINS = {
    "if", "for", "while", "switch", "return", "typeof", "void", "delete",
    "Number", "String", "Boolean", "Array", "Object", "JSON", "Math", "Date",
    "parseInt", "parseFloat", "isNaN", "encodeURIComponent", "decodeURIComponent",
    "setTimeout", "clearTimeout", "setInterval", "clearInterval",
    "fetch", "URL", "URLSearchParams",
}

EVENT_ATTRS = {
    "onclick", "onchange", "oninput", "onsubmit",
    "onkeydown", "onkeyup", "onfocus", "onblur",
}


class StaticEventCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self._in_script = False
        self.handlers = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self._in_script = True
            return
        if self._in_script:
            return
        line = self.getpos()[0]
        for k, v in attrs:
            if k.lower() in EVENT_ATTRS and v:
                self.handlers.append((line, tag, k.lower(), v))

    def handle_endtag(self, tag):
        if tag.lower() == "script":
            self._in_script = False


def extract_scripts(html_text):
    return [
        (html_text[:m.start()].count("\n") + 1, m.group(1))
        for m in re.finditer(r"<script(?:\s[^>]*)?>(.*?)</script>", html_text, re.S | re.I)
    ]


def collect_defined_js_functions(js_text):
    fns = set(re.findall(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", js_text))
    fns |= set(re.findall(
        r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?"
        r"(?:function\b|debounce\s*\(|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)",
        js_text,
    ))
    fns |= set(re.findall(r"window\.([A-Za-z_$][\w$]*)\s*=", js_text))
    return fns


class StaticIntegrityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = DASHBOARD_HTML.read_text(encoding="utf-8")
        cls.sw = SW_JS.read_text(encoding="utf-8")
        cls.scripts = extract_scripts(cls.html)
        cls.js_all = "\n".join(body for _, body in cls.scripts)
        cls.defined_fns = collect_defined_js_functions(cls.js_all)
        cls.node_bin = shutil.which("node")

    def test_dashboard_script_syntax_valid(self):
        self.assertGreaterEqual(len(self.scripts), 1, "dashboard.html must contain <script>")
        if not self.node_bin:
            self.skipTest("node not installed")
        for idx, (start_line, body) in enumerate(self.scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=True) as f:
                f.write(body)
                f.flush()
                res = subprocess.run([self.node_bin, "--check", f.name],
                                     capture_output=True, text=True)
                self.assertEqual(
                    res.returncode, 0,
                    f"<script> #{idx} (line {start_line}) JS syntax error:\n{res.stderr}",
                )

    def test_sw_js_syntax_valid(self):
        if not self.node_bin:
            self.skipTest("node not installed")
        res = subprocess.run([self.node_bin, "--check", str(SW_JS)],
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, f"sw.js syntax error:\n{res.stderr}")

    def test_no_unsafe_json_stringify_in_inline_event_handlers(self):
        bad = [
            f"L{i}: {line.strip()[:140]}"
            for i, line in enumerate(self.html.splitlines(), 1)
            if re.search(r"\bon\w+\s*=[^\n>]*JSON\.stringify", line, re.I)
        ]
        self.assertEqual(bad, [], "Unsafe JSON.stringify inside inline on* attribute:\n" + "\n".join(bad))

    def test_no_unescaped_html_entity_quotes_in_inline_js_strings(self):
        bad = [
            f"L{i}: {line.strip()[:140]}"
            for i, line in enumerate(self.html.splitlines(), 1)
            if re.search(r"""\bon\w+\s*=\s*"[^"]*'\$\{\s*esc\(""", line, re.I)
        ]
        self.assertEqual(
            bad, [],
            "Unsafe '${esc(...)}' inside inline on* JS string:\n" + "\n".join(bad),
        )

    def test_all_static_inline_handler_functions_exist(self):
        parser = StaticEventCollector()
        parser.feed(self.html)
        missing = []
        for line, tag, attr, expr in parser.handlers:
            stripped = re.sub(r"'[^']*'|\"[^\"]*\"", "''", expr)
            for fn in re.findall(r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(", stripped):
                if fn not in self.defined_fns and fn not in JS_BUILTINS:
                    missing.append(f"L{line} <{tag} {attr}> calls undefined {fn}() in {expr!r}")
        self.assertEqual(missing, [], "\n".join(missing))

    def test_sw_js_bypasses_all_api_endpoints(self):
        prefixes = set(re.findall(r"""['"](/[a-z0-9_-]+)['"]""", self.sw))
        missing = sorted(REQUIRED_SW_API_BYPASS - prefixes)
        self.assertEqual(
            missing, [],
            f"sw.js API bypass list is missing endpoints: {missing} (found: {sorted(prefixes)})",
        )

    def test_sw_js_covers_every_api_prefix_called_by_dashboard(self):
        sw_prefixes = set(re.findall(r"""['"](/[a-z0-9_-]+)['"]""", self.sw))
        called = set()
        for m in re.finditer(r"""(?:api|fetch)\s*\(\s*[`'"](/[a-z0-9_-]+)""", self.js_all):
            called.add(m.group(1))
        uncovered = sorted(called - sw_prefixes)
        self.assertEqual(
            uncovered, [],
            f"dashboard.html calls API prefixes not bypassed in sw.js: {uncovered}",
        )
