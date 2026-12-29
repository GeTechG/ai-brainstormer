"""Offline tests of the report-to-evidence contract."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import check_sources as cs


URL = "https://example.org/docs_(v2)?lang=ru#rate"


def claim(cid="C1", source=URL, status="supported"):
    check = None if status == "unchecked" else dict(
        reviewer="R2", source=source, verdict=status, reason="Checked release 2")
    return dict(id=cid, claim="TTL is 60", scope="v2", author="R1", sources=[source],
                status=status, verification=check)


class SourceCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "config.py").write_text("# default\nTTL = 60\n")

    def check(self, report, *claims):
        return cs.check_report(report, {"version": 1, "claims": list(claims)}, self.root)

    def test_links_and_local_lines(self):
        report = (f"Подтверждено [C1] [описание]({URL}).\n"
                  "Настройки [C2] `config.py:1-2`.\n"
                  "```python\nlink = 'https://example.org/example'\n```\n")
        result = self.check(report, claim(), claim("C2", "config.py:1-2"), claim("C3"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["uncited"], ["C3"])
        for text in (f"<{URL}>", f"{URL}.", f"({URL})", f"[link]({URL} \"title\")"):
            self.assertTrue(self.check(f"[C1] {text}", claim())["ok"])

    def test_new_links_unattributed_sources_and_wrong_claims(self):
        for report in ("No citations", "[C1]", "[C9] " + URL, "[C2] " + URL,
                       f"[C1] {URL}\n[ref]: https://unknown.org/",
                       f"[C1] {URL} https://another.org", f"[C1] {URL}\nconfig.py:2",
                       f"[C1] {URL}\n~~~\n", "[C1] https://example.org/docs"):
            with self.subTest(report=report):
                self.assertFalse(self.check(report, claim(), claim("C2", "config.py:2"))["ok"])

    def test_local_source_must_be_an_existing_line_in_project(self):
        (self.root / "outside").symlink_to(self.root.parent)
        for path in ("missing:1", "config.py:0", "config.py:2-1", "config.py:3",
                     "../other:1", str(self.root / "config.py") + ":1", "outside/file:1"):
            with self.subTest(path=path):
                self.assertFalse(self.check(f"[C1] `{path}`", claim(source=path))["ok"])

    def test_explicit_limits_and_decisive_source(self):
        for status in ("contradicted", "unresolved", "unchecked"):
            item = claim(status=status)
            self.assertFalse(self.check(f"[C1] {URL}", item)["ok"])
            self.assertTrue(self.check(f"[C1:{status}] {URL}", item)["ok"])
        item = claim(status="contradicted")
        item["sources"].append("config.py:1")
        self.assertFalse(self.check("[C1:contradicted] config.py:1", item)["ok"])
        item = dict(claim(status="unchecked"), sources=[])
        self.assertTrue(self.check("[C1:unchecked] No source accessible", item)["ok"])

    def test_inconsistent_verification_or_duplicate_id(self):
        for items in ([claim(), claim()], [dict(claim(), author="R2")],
                      [dict(claim(), verification=None)], [dict(claim(), status="unresolved")],
                      [dict(claim(), sources=[])], [dict(claim(), id="")]):
            with self.assertRaises(ValueError):
                self.check("[C1] " + URL, *items)

    def test_default_project_root_and_exit_status(self):
        run = self.root / "brainstorms" / "ttl"
        run.mkdir(parents=True)
        (run / "final-plan.md").write_text("[C1] config.py:2")
        evidence = run / "evidence.json"
        with patch("sys.argv", ["check_sources.py", str(run)]):
            for content, code in [("broken", 1), (json.dumps({"version": 1,
                    "claims": [claim(source="config.py:2")]}), 0)]:
                evidence.write_text(content)
                with patch("sys.stdout", io.StringIO()) as out:
                    self.assertEqual(cs.main(), code)
                    self.assertEqual(json.loads(out.getvalue())["ok"], code == 0)


if __name__ == "__main__":
    unittest.main()
