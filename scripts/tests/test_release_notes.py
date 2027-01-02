"""extract_release_notes.py 单元测试。"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extract_release_notes as ern


class ReleaseNotesTests(unittest.TestCase):
    def test_extracts_exact_bracketed_section_and_stops_at_next_heading(self) -> None:
        text = """# Changelog

## [Unreleased]

- pending

## [0.2.0-rc1] - 2027-01-01

- rc item

## [10.2.0] - 2027-01-02

- wrong major

## [0.2.0] - 2027-01-03

### Added

- New onboarding flow

### Breaking

- Docker defaults to server mode

## [0.1.1] - 2026-10-04

- old fix
"""
        body = ern.extract_section(text, "v0.2.0")
        self.assertEqual(
            body,
            "### Added\n\n- New onboarding flow\n\n### Breaking\n\n- Docker defaults to server mode",
        )

    def test_extracts_plain_heading_without_brackets(self) -> None:
        text = "## 0.2.0 (2027-01-03)\n\n- Plain heading note\n\n## 0.1.1\n\n- Old\n"
        self.assertEqual(ern.extract_section(text, "0.2.0"), "- Plain heading note")

    def test_fails_on_missing_or_empty_section(self) -> None:
        with self.assertRaisesRegex(ValueError, "未找到版本 0.3.0"):  # noqa: PT027 -- stdlib unittest
            ern.extract_section("## [0.2.0]\n\n- note\n", "0.3.0")
        with self.assertRaisesRegex(ValueError, "段落为空"):  # noqa: PT027 -- stdlib unittest
            ern.extract_section("## [0.2.0]\n\n## [0.1.1]\n\n- old\n", "0.2.0")

    def test_appends_compare_link_skipping_current_and_non_v_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            changelog = Path(tmp) / "CHANGELOG.md"
            changelog.write_text(
                "## [0.2.0] - 2027-01-03\n\n- Hello\n", encoding="utf-8"
            )
            fake = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="v0.2.0\nv0.1.1\nv0.1.0\n", stderr=""
            )
            with mock.patch.object(ern.subprocess, "run", return_value=fake) as run:
                notes = ern.build_release_notes(
                    changelog, "v0.2.0", repo="WncFht/texlate"
                )
            self.assertEqual(
                run.call_args.args[0],
                ["git", "tag", "--list", "v*", "--sort=-v:refname"],
            )
            self.assertIn(
                "**Full Changelog**: https://github.com/WncFht/texlate/compare/v0.1.1...v0.2.0",
                notes,
            )

    def test_first_release_omits_compare_link_and_cli_fails_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            changelog = Path(tmp) / "CHANGELOG.md"
            out = Path(tmp) / "notes.md"
            changelog.write_text("## [0.1.0]\n\n- Initial\n", encoding="utf-8")
            fake = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="v0.1.0\n", stderr=""
            )
            with mock.patch.object(ern.subprocess, "run", return_value=fake):
                rc = ern.main(
                    [
                        "--version",
                        "0.1.0",
                        "--changelog",
                        str(changelog),
                        "--repo",
                        "WncFht/texlate",
                        "--out",
                        str(out),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertEqual(out.read_text(encoding="utf-8"), "- Initial\n")
            rc_missing = ern.main(["--version", "0.9.9", "--changelog", str(changelog)])
            self.assertEqual(rc_missing, 1)


if __name__ == "__main__":
    unittest.main()
