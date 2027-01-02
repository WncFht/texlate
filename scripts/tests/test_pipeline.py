"""验证链接发现、暂存快照和可信历史保护的真实行为。"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
from check_archive import check as check_archive  # noqa: E402
from check_docs import SKILLS, check, check_docs_navigation  # noqa: E402


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        for name in SKILLS:
            skill = self.root / ".agents/skills" / name
            (skill / "agents").mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: 测试\n---\n\n# 技能\n"
            )
            (skill / "agents/openai.yaml").write_text(
                "interface:\n  display_name: 测试\n  short_description: 测试说明\n"
            )
        (self.root / ".agents/notes").mkdir()
        (self.root / ".agents/notes/README.md").write_text("# 记录入口\n")

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def test_links_references_images_hidden_and_code(self):
        page = self.root / "README.md"
        page.write_text(
            "# 测试\n\n[说明][ref]\n\n[ref]: .agents/target.md\n\n"
            "![图片](asset.png)\n\n```text\n[非链接](not-a-file.md)\n```\n"
        )
        (self.root / ".agents/target.md").write_text("# 目标\n")
        (self.root / "asset.png").write_bytes(b"fixture")
        self.assertEqual(check(self.root), [])
        (self.root / ".agents/target.md").unlink()
        self.assertTrue(any("target.md" in error for error in check(self.root)))
        page.write_text("# 测试\n\n[越界](../outside.md)\n")
        self.assertTrue(any("越出" in error for error in check(self.root)))

    def test_local_files_ignored_but_research_links_checked(self):
        for folder in ("tmp", ".zcode", ".crossnote"):
            path = self.root / folder / "old.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# 现场\n\n[历史](missing.md)\n")
        self.assertEqual(check(self.root), [])
        page = self.root / "docs/research/current.md"
        page.parent.mkdir(parents=True)
        page.write_text("# 当前\n\n[断链](missing.md)\n")
        self.assertTrue(any("missing.md" in error for error in check(self.root)))

    def test_frozen_links_ignored_and_extra_skill_rejected(self):
        archived = self.root / ".agents/notes/archived/process"
        archived.mkdir(parents=True)
        (archived / "2026-10-15-old.md").write_text("# 旧记录\n\n[旧路径](gone.md)\n")
        self.assertEqual(check(self.root), [])
        extra = self.root / ".agents/skills/extra"
        extra.mkdir()
        (extra / "SKILL.md").write_text("# 额外技能\n")
        self.assertTrue(check(self.root))

    def test_docs_navigation_rejects_unreachable_cycle(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "README.md").write_text("# 入口\n")
        (docs / "a.md").write_text("# A\n\n[下一页](b.md)\n")
        (docs / "b.md").write_text("# B\n\n[上一页](a.md)\n")
        errors = check_docs_navigation(docs)
        self.assertTrue(errors)
        joined = "\n".join(errors)
        self.assertIn("a.md", joined)
        self.assertIn("b.md", joined)
        (docs / "README.md").write_text("# 入口\n\n[主题](a.md)\n")
        self.assertEqual(check_docs_navigation(docs), [])

    def test_docs_navigation_parses_reference_and_spaced_links(self):
        docs = self.root / "docs"
        docs.mkdir()
        (docs / "README.md").write_text(
            "# 入口\n\n[主题][ref]\n\n[ref]: <a b.md>\n\n"
            "```text\n[非链接](missing.md)\n```\n"
        )
        (docs / "a b.md").write_text("# 内容\n")
        self.assertEqual(check_docs_navigation(docs), [])
        (docs / "a b.md").write_text("# 内容\n\n![图片](missing.png)\n")
        errors = check_docs_navigation(docs)
        self.assertTrue(errors)
        self.assertIn("missing.png", "\n".join(errors))

    def test_docs_single_scan_local_dir_readme_and_outside_abs(self):
        docs = self.root / "docs"
        topic = docs / "topic"
        topic.mkdir(parents=True)
        (topic / "README.md").write_text("# 主题\n")
        (docs / "README.md").write_text("# 入口\n\n[主题](topic/)\n")
        (docs / "local").mkdir()
        (docs / "local/note.md").write_text("# 本地笔记\n\n[断链](missing-local.md)\n")
        self.assertEqual(check(self.root), [])
        self.assertEqual(check_docs_navigation(docs), [])

        # Symlinked dir and ignored dir inside docs/ are skipped.
        ignored = docs / "node_modules"
        ignored.mkdir()
        (ignored / "pkg.md").write_text("[断链](missing-pkg.md)\n")
        ext = self.root / "external_docs"
        ext.mkdir()
        (ext / "ext.md").write_text("[断链](missing-ext.md)\n")
        (docs / "linked").symlink_to(ext, target_is_directory=True)
        self.assertEqual(check_docs_navigation(docs), [])

        # Broken link inside docs/ is reported once (not duplicated by navigation check).
        (topic / "README.md").write_text("# 主题\n\n[断链](broken-once.md)\n")
        broken_errors = [e for e in check(self.root) if "broken-once.md" in e]
        self.assertEqual(len(broken_errors), 1, broken_errors)

        # Absolute path outside repo root is rejected by both check() and check_docs_navigation().
        (topic / "README.md").write_text("# 主题\n\n[系统](/etc/passwd)\n")
        self.assertTrue(
            any("/etc/passwd" in e and "越出" in e for e in check(self.root))
        )
        self.assertTrue(
            any("/etc/passwd" in e and "越出" in e for e in check_docs_navigation(docs))
        )

    def test_staged_broken_link_not_hidden_by_unstaged_fix(self):
        destination = self.root / "scripts"
        destination.mkdir()
        for name in (
            "check_docs.py",
            "notes_guard.py",
            "check_archive.py",
            "staged_checks.py",
        ):
            shutil.copy2(SCRIPTS / name, destination / name)
        page = self.root / "README.md"
        page.write_text("# 基线\n")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        page.write_text("# 测试\n\n[断链](missing.md)\n")
        self.git("add", "README.md")
        page.write_text("# 未暂存修复\n")
        result = subprocess.run(
            [sys.executable, str(destination / "staged_checks.py")],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing.md", result.stdout)
        self.assertEqual(page.read_text(), "# 未暂存修复\n")
        self.git("add", "README.md")
        result = subprocess.run(
            [sys.executable, str(destination / "staged_checks.py")],
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_baseline_rejects_body_and_hash_rewrite(self):
        relative = "archived/process/2026-10-15-fixture.md"
        note = self.root / ".agents/notes" / relative
        note.parent.mkdir(parents=True)
        note.write_text("冻结字节\n")
        manifest = self.root / ".agents/notes/archive-seals.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "files": {relative: hashlib.sha256(note.read_bytes()).hexdigest()},
                }
            )
        )
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        base = self.git("rev-parse", "HEAD")
        self.assertEqual(check_archive(self.root, self.root, base), [])
        note.write_text("重写正文\n")
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "files": {relative: hashlib.sha256(note.read_bytes()).hexdigest()},
                }
            )
        )
        self.assertTrue(check_archive(self.root, self.root, base))


if __name__ == "__main__":
    unittest.main()
