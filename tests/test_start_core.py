"""What a session pays for C3 before its first prompt, and where each rule went.

The rules live once, in C3_CORE, which the MCP server sends as its
instructions. A rule for one tool lives in that tool's description, and a rule
for one refusal in the refusal's own text. These tests keep the core small and
keep the handed-off rules where the core says they are.
"""
import ast
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from services import global_claude_md
from services.claude_md import C3_BLOCK_BEGIN, C3_BLOCK_END, C3_CLAUDE_WORKFLOW, C3_CORE, ClaudeMdManager

REPO = Path(__file__).resolve().parents[1]
OLD = (REPO / "tests" / "fixtures" / "global_rules_2_164.txt").read_text(encoding="utf-8").strip()
MARKED = f"{C3_BLOCK_BEGIN}\n{OLD}\n{C3_BLOCK_END}"


def _descriptions() -> dict:
    """Each tool's description, read from the source: starting the server writes a .c3 folder."""
    tree = ast.parse((REPO / "cli" / "mcp_server.py").read_text(encoding="utf-8"))
    return {node.name: ast.get_docstring(node) or "" for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("c3_")}


class StartCost(unittest.TestCase):
    def test_the_core_and_the_claude_md_block_stay_small(self):
        self.assertLess(len(C3_CORE), 1600)
        self.assertLess(len(C3_CLAUDE_WORKFLOW), 400)

    def test_the_core_names_the_tools_of_the_daily_loop(self):
        for name in ("c3_search", "c3_read", "c3_impact", "c3_edit", "c3_validate", "c3_shell",
                     "c3_shell_job", "c3_filter", "c3_memory", "c3_session", "'snapshot' before /clear",
                     "[c3-access:confirm]", "[c3-mask:", "never from the shell", "never reveal", "types one into",
                     "env_creds", "Plan mode", ".c3/MAP.md"):
            self.assertIn(name, C3_CORE)

    def test_both_writers_put_the_short_text_in_claude_md(self):
        from cli.c3 import _CLAUDE_MD_CONTENT
        self.assertEqual(_CLAUDE_MD_CONTENT, C3_CLAUDE_WORKFLOW)
        manager = ClaudeMdManager(project_path=".", session_mgr=None, indexer=None, memory=None,
                                  instructions_file="CLAUDE.md", supports_hooks=True, supports_clear=True)
        for nano in (False, True):
            self.assertEqual(manager._build_c3_workflow(nano=nano), C3_CLAUDE_WORKFLOW)

    def test_the_file_that_an_install_writes_stays_small(self):
        from cli.c3 import _CLAUDE_MD_CONTENT
        from services.session_manager import SessionManager
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".c3").mkdir()
            SessionManager(tmp).save_claude_md("CLAUDE.md", template=_CLAUDE_MD_CONTENT)
            text = (Path(tmp) / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn(C3_CLAUDE_WORKFLOW, text)
        self.assertLess(len(text), 1100)

    def test_claude_md_says_what_to_do_without_the_server(self):
        # Not `c3 doctor`: it looks at Codex and Grok only.
        self.assertIn("`/mcp`", C3_CLAUDE_WORKFLOW)
        self.assertIn("as far as C3's hooks allow", C3_CLAUDE_WORKFLOW)


class HandedOffRules(unittest.TestCase):
    """The core sends the reader to a tool's description: the rule must be there."""

    RULES = {
        "c3_ci": ("FULL_CI_PASS", "PARTIAL_PASS", "allow_foreign", "SKIPPED"),
        "c3_credentials": ("env_creds", "do NOT reveal", "agent_readable", "dry_run=true", "{{cred:"),
        "c3_project": ("allow_write", "sub_link", "read-only"),
        "c3_delegate": ("tier", "scout", "write_paths", "host"),
        "c3_artifacts": ("restore", "history", "diff"),
        "c3_jira": ("parent=<EPIC-KEY>", "delete_subtasks", "create screen"),
        "c3_bitbucket": ("bitbucket login", "merge_pr"),
        "c3_override": ("wait", "request_id", "single-use"),
        "c3_session": ("stale", "note", "snapshot"),
    }

    def test_each_rule_is_in_the_description_of_its_tool(self):
        listed = _descriptions()
        for tool, needles in self.RULES.items():
            for needle in needles:
                self.assertIn(needle, listed[tool], f"{tool} no longer says {needle!r}")

    def test_a_masked_view_explains_itself(self):
        from services.access_guard import MaskRule, mask_header
        header = mask_header(mock.Mock(spec=MaskRule, preset="signatures_only"))
        for needle in ("[c3-mask:transformed]", "do not copy", "read-only", "completeness"):
            self.assertIn(needle, header)


class GlobalFile(unittest.TestCase):
    """~/.claude/CLAUDE.md is the user's: only C3's own text goes, and nothing is lost."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.md = Path(folder.name) / "CLAUDE.md"

    def _retire(self, text) -> str:
        self.md.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        return global_claude_md.retire(self.md)

    def _backups(self) -> list:
        return [p.read_bytes() for p in self.md.parent.glob("CLAUDE.md.c3-backup-*")]

    def test_no_file_means_nothing_to_do(self):
        self.assertEqual(global_claude_md.retire(self.md), "")
        self.assertFalse(self.md.exists())

    def test_a_file_that_held_only_our_text_goes(self):
        for text in (OLD, OLD + "\n", MARKED + "\n", "\ufeff" + OLD, MARKED.replace("\n", "\r\n"), f"{MARKED}\n\n{MARKED}\n"):
            self.assertIn("Deleted", self._retire(text))
            self.assertFalse(self.md.exists())
            self.assertEqual(self._backups(), [])

    def test_the_users_text_keeps_its_bytes(self):
        cases = {
            f"{OLD}\n\n## Personal\nKeep me": "## Personal\nKeep me",
            f"{OLD}\nplain prose": "plain prose",
            f"# Mine\n\none\n\n{MARKED}\n\n    indented code\n": "# Mine\n\none\n\n    indented code\n",
            f"{MARKED}\n\nKeep me\n\n{MARKED}\n": "Keep me\n\n",
            f"a\r\n\r\n{MARKED}\r\n\r\nb".replace("\r\n", "\n").replace("\n", "\r\n"): "a\r\n\r\nb",
            f"{OLD}\n<!-- YEP:BEGIN -->\nx\n<!-- YEP:END -->\n": "<!-- YEP:BEGIN -->\nx\n<!-- YEP:END -->\n",
        }
        for before, after in cases.items():
            with self.subTest(after):
                for old in self.md.parent.glob("CLAUDE.md*"):
                    old.unlink()
                self.assertIn("Updated", self._retire(before))
                self.assertEqual(self.md.read_bytes(), after.encode("utf-8"))
                self.assertEqual(self._backups(), [before.encode("utf-8")])
                self.assertEqual(global_claude_md.retire(self.md), "")

    def test_what_is_not_exactly_ours_stays(self):
        first, last = OLD.splitlines()[0], OLD.splitlines()[-1]
        cases = {
            "# C3 - Global Enforcement notes\n\nmine\n": "",
            "I like `# C3 - Global Enforcement` as a phrase.\n": "",
            OLD.replace("Tool Discipline", "My Discipline"): "were changed",
            f"{first}\nmine\n{last}\n": "were changed",
            f"{C3_BLOCK_BEGIN}\nmine\n{C3_BLOCK_END}\n": "were changed",
            f"{C3_BLOCK_END}\n{C3_BLOCK_BEGIN}\nmine\n": "were changed",
            f"```\n{OLD}\n```\nnotes\n": "were changed",
            f"{C3_BLOCK_BEGIN}\n{OLD}\nmine, inside the markers\n{C3_BLOCK_END}\n": None,
        }
        for text, said in cases.items():
            with self.subTest(text[:60]):
                result = self._retire(text)
                if said is None:
                    self.assertIn("mine, inside the markers", self.md.read_text(encoding="utf-8"))
                    continue
                self.assertEqual(self.md.read_bytes(), text.encode("utf-8"))
                self.assertIn(said, result) if said else self.assertEqual(result, "")
                self.assertEqual(self._backups(), [])

    def test_a_file_that_is_not_utf8_is_not_touched(self):
        raw = OLD.encode("utf-8") + b"\n\xff\xfe mine"
        with self.assertRaises(UnicodeError):
            self._retire(raw)
        self.assertEqual(self.md.read_bytes(), raw)

    def test_a_link_and_its_target_stay(self):
        target = self.md.with_name("dotfiles.md")
        target.write_text(MARKED + "\n\nmine\n", encoding="utf-8")
        before = target.read_bytes()
        try:
            os.symlink(target, self.md)
        except OSError:
            self.skipTest("this account may not make links")
        self.assertIn("it is a link", global_claude_md.retire(self.md))
        self.assertTrue(self.md.is_symlink())
        self.assertEqual(target.read_bytes(), before)

    def test_a_save_between_reading_and_moving_is_kept(self):
        real = os.replace

        def saved_first(src, dst):
            if Path(src) == self.md:
                self.md.write_bytes(b"typed just now")
            real(src, dst)

        with mock.patch.object(global_claude_md.os, "replace", saved_first):
            self.assertIn("Kept", self._retire(MARKED))
        self.assertEqual(self.md.read_bytes(), b"typed just now")
        self.assertEqual(self._backups(), [])

    def test_a_save_after_moving_is_kept_and_the_old_file_too(self):
        real, before = os.replace, f"{MARKED}\nmine\n"

        def saved_after(src, dst):
            real(src, dst)
            if Path(src) == self.md:
                self.md.write_bytes(b"typed just now")

        with mock.patch.object(global_claude_md.os, "replace", saved_after):
            self.assertIn("Warning", self._retire(before))
        self.assertEqual(self.md.read_bytes(), b"typed just now")
        self.assertEqual(self._backups(), [before.encode("utf-8")])

    def test_eight_installs_at_once_leave_the_users_text(self):
        self.md.write_text(f"# Mine\n\n{MARKED}\n\nkeep me\n", encoding="utf-8", newline="\n")
        gate, failed = threading.Barrier(8), []

        def install():
            gate.wait()
            try:
                global_claude_md.retire(self.md)
            except Exception as e:  # noqa: BLE001
                failed.append(e)

        threads = [threading.Thread(target=install) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(self.md.read_bytes(), b"# Mine\n\nkeep me\n")
        self.assertTrue(all(isinstance(e, PermissionError) for e in failed), failed)


if __name__ == "__main__":
    unittest.main()
