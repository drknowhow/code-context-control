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
    """~/.claude/CLAUDE.md is the user's: C3 renames it when all of it is C3's, and never edits or deletes it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.md = Path(folder.name) / "CLAUDE.md"

    def _others(self) -> list:
        return [p.read_bytes() for p in self.md.parent.iterdir() if p != self.md]

    def test_no_file_means_nothing_to_do(self):
        self.assertEqual(global_claude_md.retire(self.md), "")
        self.assertFalse(self.md.exists())

    def test_a_file_that_is_all_ours_goes(self):
        for text in (OLD, OLD + "\n", MARKED + "\n", "\ufeff" + OLD, (MARKED + "\n").replace("\n", "\r\n")):
            self.md.write_bytes(text.encode("utf-8"))
            self.assertIn("Renamed", global_claude_md.retire(self.md))
            self.assertFalse(self.md.exists())
            self.assertEqual(self._others(), [text.encode("utf-8")])
            self.assertEqual(global_claude_md.retire(self.md), "")
            next(self.md.parent.iterdir()).unlink()

    def test_a_file_with_anything_else_keeps_every_byte(self):
        told = (
            f"{OLD}\n\n## Personal\nKeep me",
            f"# Mine\n\n{MARKED}\n\n    indented\n",
            f"{MARKED}\n\nKeep me\n\n{MARKED}\n",
            f"{MARKED}\n{MARKED}\n",
            f"~~~~\n~~~\n{OLD}\n~~~~\n",
            f"{C3_BLOCK_BEGIN}\n{OLD}\nmine, inside the markers\n{C3_BLOCK_END}\n",
            OLD.replace("Tool Discipline", "My Discipline"),
            OLD.replace("\n## Tool", "\n\ufeff## Tool"),
            f"\ufeff{OLD}\n   \nmine\n",
        )
        not_ours = ("# C3 - Global Enforcement notes\n\nmine\n", "I like `# C3 - Global Enforcement`.\n", "")
        for text in told + not_ours:
            with self.subTest(text[:50]):
                self.md.write_bytes(text.encode("utf-8"))
                said = global_claude_md.retire(self.md)
                self.assertEqual(said[:5], "Note:" if text in told else "")
                self.assertEqual(self.md.read_bytes(), text.encode("utf-8"))
                self.assertEqual(self._others(), [])

    def test_a_file_that_is_not_utf8_is_not_touched(self):
        raw = OLD.encode("utf-8") + b"\n\xff\xfe mine"
        self.md.write_bytes(raw)
        with self.assertRaises(UnicodeError):
            global_claude_md.retire(self.md)
        self.assertEqual(self.md.read_bytes(), raw)

    def test_a_link_and_its_target_stay(self):
        target = self.md.with_name("dotfiles.md")
        for link in (os.symlink, os.link):
            with self.subTest(link.__name__):
                self.md.unlink(missing_ok=True)
                target.write_text(MARKED, encoding="utf-8")
                try:
                    link(target, self.md)
                except OSError:
                    self.skipTest("this account may not make links")
                self.assertIn("Note:", global_claude_md.retire(self.md))
                self.assertEqual(self.md.read_bytes(), target.read_bytes())

    def test_a_save_just_before_the_move_is_put_back(self):
        real = os.rename

        def saved_first(src, dst):
            self.md.write_bytes(b"typed just now")
            real(src, dst)

        self.md.write_text(MARKED, encoding="utf-8")
        with mock.patch.object(global_claude_md.os, "rename", saved_first):
            global_claude_md.retire(self.md)
        self.assertEqual(self.md.read_bytes(), b"typed just now")
        self.assertEqual(self._others(), [])

    def test_two_saves_around_the_move_are_both_kept(self):
        real = os.rename

        def saved_twice(src, dst):
            self.md.write_bytes(b"first")
            real(src, dst)
            self.md.write_bytes(b"second")

        self.md.write_text(MARKED, encoding="utf-8")
        with mock.patch.object(global_claude_md.os, "rename", saved_twice):
            self.assertIn("Warning", global_claude_md.retire(self.md))
        self.assertEqual(self.md.read_bytes(), b"second")
        self.assertEqual(self._others(), [b"first"])

    def test_a_save_after_the_move_is_kept(self):
        real = os.rename

        def saved_after(src, dst):
            real(src, dst)
            self.md.write_bytes(b"typed just now")

        self.md.write_text(MARKED, encoding="utf-8")
        with mock.patch.object(global_claude_md.os, "rename", saved_after):
            global_claude_md.retire(self.md)
        self.assertEqual(self.md.read_bytes(), b"typed just now")

    def test_what_an_open_program_writes_after_the_check_is_kept(self):
        real = os.rename

        def written_later(src, dst):
            real(src, dst)
            self.moved = Path(dst)

        self.md.write_text(MARKED, encoding="utf-8")
        with mock.patch.object(global_claude_md.os, "rename", written_later):
            global_claude_md.retire(self.md)
        with open(self.moved, "ab") as f:  # where a handle opened before the move writes to
            f.write(b"my note")
        self.assertIn(b"my note", self._others()[0])

    def test_eight_installs_at_once(self):
        # Windows may refuse a move while another install reads the file; the
        # next install then does it. Text of the user's is never at stake here.
        for text, gone in ((MARKED, True), (f"{MARKED}\n\nkeep me\n", False)):
            self.md.write_bytes(text.encode("utf-8"))
            gate, odd = threading.Barrier(8), []

            def install():
                gate.wait()
                try:
                    global_claude_md.retire(self.md)
                except PermissionError:
                    pass
                except Exception as e:  # noqa: BLE001
                    odd.append(e)

            threads = [threading.Thread(target=install) for _ in range(8)]
            [t.start() for t in threads]
            [t.join() for t in threads]
            global_claude_md.retire(self.md)
            self.assertEqual(odd, [])
            self.assertEqual(self.md.exists(), not gone)
            self.assertEqual(self._others(), [MARKED.encode("utf-8")])
        self.assertEqual(self.md.read_bytes(), text.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
