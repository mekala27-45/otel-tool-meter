"""Exercise the generated report with an installed Chrome, without a web server."""

from html import escape
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from otel_tool_meter.capture_example import _experiment, _report


CHROME = shutil.which("google-chrome")

# Keep JavaScript in the test page. The report itself stays script-free.
CHECK = """
window.addEventListener("load", () => {
    const frame = document.querySelector("iframe");
    const doc = frame.contentDocument;
    const calls = [...doc.querySelectorAll("details")];
    const results = [];
    const fail = message => { document.body.textContent = "layout failure: " + message; };
    if (calls.length !== 3 || !calls[0].open || calls[1].open || calls[2].open) return fail("initial state");
    for (const width of [320, 390, 1280]) {
        frame.width = width;
        frame.getBoundingClientRect();
        const root = doc.documentElement;
        if (root.clientWidth !== width) return fail("viewport " + root.clientWidth);
        for (const call of calls) {
            if (!call.open) call.querySelector("summary").click();
            if (!call.open || !call.querySelector("table").checkVisibility()) {
                return fail("expand " + width + " " + call.querySelector("summary").textContent);
            }
        }
        const overflow = [...doc.querySelectorAll("th,td,summary")].find(
            el => el.scrollWidth > el.clientWidth + 1
        );
        if (overflow) return fail(width + "px " + overflow.textContent);
        if (root.scrollWidth > width) return fail(width + "px page width " + root.scrollWidth);
        for (const call of calls) {
            // A collapsed details element can retain its table's layout width.
            const expandedHeight = call.offsetHeight;
            call.querySelector("summary").click();
            if (call.open || call.offsetHeight >= expandedHeight) {
                return fail("collapse " + width + " " + call.querySelector("summary").textContent);
            }
        }
        results.push(width);
    }
    document.body.textContent = "checked " + results.join(",");
});
"""


class CaptureLayoutTests(unittest.TestCase):
    @unittest.skipUnless(CHROME, "Chrome is not installed")
    def test_capture_layout_and_disclosures_at_phone_and_desktop_widths(self):
        report = _report(_experiment(True), _experiment(False))
        with TemporaryDirectory() as folder:
            page = Path(folder) / "check.html"
            page.write_text(
                '<!doctype html><meta charset="utf-8"><iframe height="4000" '
                f'srcdoc="{escape(report)}"></iframe><script>{CHECK}</script>',
                encoding="utf-8",
            )
            result = subprocess.run(
                [CHROME, "--headless", "--disable-background-networking", "--no-first-run",
                 f"--user-data-dir={folder}/profile", "--dump-dom", page.as_uri()],
                capture_output=True, text=True, timeout=30, check=True,
            )
            self.assertIn("<body>checked 320,390,1280</body>", result.stdout[-200:])
