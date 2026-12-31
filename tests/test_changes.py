# SPDX-License-Identifier: MIT OR Apache-2.0
"""Tests for structured change-set extraction in the git REPL-Tool."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, cast, override

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import git_tool  # noqa: E402


class GitChangesTests(unittest.TestCase):
    @override
    def setUp(self) -> None:
        self._cwd = str(Path.cwd())
        self._tmp = tempfile.TemporaryDirectory(prefix="replen-git-changes-")
        self.repo = Path(self._tmp.name)
        os.chdir(self.repo)
        self._git("init", "-q", "-b", "main")
        self._git("config", "user.name", "Test User")
        self._git("config", "user.email", "test@example.invalid")
        (self.repo / "pkg").mkdir()
        (self.repo / "pkg" / "mod.py").write_text(
            "\n".join(f"line {number}" for number in range(1, 13)) + "\n",
            encoding="utf-8",
        )
        (self.repo / "pkg" / "rename_old.py").write_text(
            "def keep():\n    return 1\n", encoding="utf-8"
        )
        (self.repo / "old.txt").write_text("remove me\n", encoding="utf-8")
        (self.repo / "pkg" / "other.py").write_text("VALUE = 1\n", encoding="utf-8")
        self._commit("base")

    @override
    def tearDown(self) -> None:
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def _git(self, *args: str) -> str:
        env = os.environ.copy()
        env.update(
            {
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_CONFIG_SYSTEM": "/dev/null",
                "GIT_AUTHOR_NAME": "Test User",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Test User",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }
        )
        result = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout

    def _commit(self, message: str) -> None:
        self._git("add", "-A")
        self._git("commit", "-q", "-m", message)

    def test_modified_hunk_ranges_are_zero_context_and_inclusive(self) -> None:
        lines = (self.repo / "pkg" / "mod.py").read_text(encoding="utf-8").splitlines()
        lines[3:5] = ["changed 4", "changed 5"]
        (self.repo / "pkg" / "mod.py").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
        result = git_tool.changes(from_rev="HEAD")
        entry = next(item for item in result["changes"] if item["path"] == "pkg/mod.py")
        self.assertEqual(entry["status"], "modified")
        self.assertEqual(entry["old_ranges"], [[4, 5]])
        self.assertEqual(entry["new_ranges"], [[4, 5]])
        self.assertIsNone(entry["old_path"])
        self.assertFalse(entry["binary"])
        self.assertFalse(result["truncated"])

    def test_branch_diff_classifies_added_deleted_renamed_and_binary(self) -> None:
        self._git("checkout", "-q", "-b", "feature")
        added = self.repo / "pkg" / "new.py"
        added.write_text("def new_call():\n    return 1\n", encoding="utf-8")
        (self.repo / "old.txt").unlink()
        self._git("mv", "pkg/rename_old.py", "pkg/rename_new.py")
        renamed = self.repo / "pkg" / "rename_new.py"
        renamed.write_text(
            "def keep():\n    return 1\n# moved helper\n",
            encoding="utf-8",
        )
        (self.repo / "bin.dat").write_bytes(b"\x00\x01\x02binary")
        self._commit("feature")
        result = git_tool.changes(from_rev="main", to_rev="feature")
        by_path = {item["path"]: item for item in result["changes"]}
        self.assertEqual(by_path["pkg/new.py"]["status"], "added")
        self.assertEqual(by_path["old.txt"]["status"], "deleted")
        self.assertEqual(by_path["pkg/rename_new.py"]["status"], "renamed")
        self.assertEqual(by_path["pkg/rename_new.py"]["old_path"], "pkg/rename_old.py")
        self.assertTrue(by_path["pkg/rename_new.py"]["new_ranges"])
        self.assertTrue(by_path["bin.dat"]["binary"])
        self.assertIsNotNone(result["merge_base"])
        self.assertEqual(result["base_sha"], result["merge_base"])

    def test_merge_base_excludes_base_side_changes(self) -> None:
        self._git("checkout", "-q", "-b", "feature")
        (self.repo / "pkg" / "mod.py").write_text(
            (self.repo / "pkg" / "mod.py").read_text(encoding="utf-8")
            + "feature_line = 1\n",
            encoding="utf-8",
        )
        self._commit("feature edit")
        self._git("checkout", "-q", "main")
        (self.repo / "pkg" / "other.py").write_text("VALUE = 2\n", encoding="utf-8")
        self._commit("main side edit")
        merged = git_tool.changes(from_rev="main", to_rev="feature")
        self.assertEqual([item["path"] for item in merged["changes"]], ["pkg/mod.py"])
        direct = git_tool.changes(from_rev="main", to_rev="feature", merge_base=False)
        direct_paths = {item["path"] for item in direct["changes"]}
        self.assertIn("pkg/other.py", direct_paths)
        self.assertIn("pkg/mod.py", direct_paths)
        self.assertIsNone(direct["merge_base"])

    def test_paths_filter_staged_diff_and_max_hunks(self) -> None:
        mod = self.repo / "pkg" / "mod.py"
        mod.write_text(
            mod.read_text(encoding="utf-8").replace("line 2\n", "changed 2\n"),
            encoding="utf-8",
        )
        other = self.repo / "pkg" / "other.py"
        other.write_text("VALUE = 3\n", encoding="utf-8")
        self._git("add", "pkg/mod.py", "pkg/other.py")
        filtered = git_tool.changes(staged=True, paths=["pkg/mod.py"])
        self.assertEqual([item["path"] for item in filtered["changes"]], ["pkg/mod.py"])
        self.assertTrue(filtered["staged"])
        self.assertEqual(filtered["base_sha"], None)

    def test_max_hunks_truncation_marks_answer_truncated(self) -> None:
        mod = self.repo / "pkg" / "mod.py"
        lines = mod.read_text(encoding="utf-8").splitlines()
        lines[1] = "changed 2"
        lines[8] = "changed 9"
        mod.write_text("\n".join(lines) + "\n", encoding="utf-8")
        result = git_tool.changes(from_rev="HEAD", paths=["pkg/mod.py"], max_hunks=1)
        self.assertTrue(result["truncated"])
        entry = result["changes"][0]
        self.assertEqual(len(entry["old_ranges"]), 1)
        self.assertEqual(len(entry["new_ranges"]), 1)

    def test_hunk_content_that_looks_like_a_header_is_not_misread(self) -> None:
        notes = self.repo / "notes.txt"
        notes.write_text("-- alpha\n++ beta\n", encoding="utf-8")
        self._commit("notes")
        notes.write_text("-- gamma\n++ beta\n", encoding="utf-8")
        result = git_tool.changes(from_rev="HEAD", paths=["notes.txt"])
        self.assertEqual(len(result["changes"]), 1)
        entry = result["changes"][0]
        self.assertEqual(entry["path"], "notes.txt")
        self.assertEqual(entry["old_ranges"], [[1, 1]])
        self.assertEqual(entry["new_ranges"], [[1, 1]])

    def test_invalid_inputs_rejected(self) -> None:
        with self.assertRaises(ValueError):
            git_tool.changes(to_rev="HEAD")
        with self.assertRaises(ValueError):
            git_tool.changes(from_rev="HEAD", staged=True)
        with self.assertRaises(ValueError):
            git_tool.changes(from_rev="HEAD", max_hunks=0)
        with self.assertRaises(ValueError):
            git_tool.changes(from_rev="HEAD", staged=cast("Any", "yes"))
        with self.assertRaises(ValueError):
            git_tool.changes(from_rev="does-not-exist")
        with self.assertRaises(ValueError):
            git_tool.changes(paths=["../outside"])


if __name__ == "__main__":
    unittest.main()
