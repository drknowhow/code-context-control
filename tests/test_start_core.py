"""What a session pays for C3 before its first prompt, and where each rule went.

The rules live once, in C3_CORE, which the MCP server sends as its
instructions. A rule for one tool lives in that tool's description, and a rule
for one refusal in the refusal's own text. These tests keep the core small and
keep the handed-off rules where the core says they are.
"""
import asyncio
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.claude_md import (
    C3_BLOCK_BEGIN,
    C3_BLOCK_END,
    C3_CLAUDE_WORKFLOW,
    C3_CORE,
    ClaudeMdManager,
)


def _server():
    with mock.patch.object(sys, "argv", ["c3-mcp"]):
        import cli.mcp_server as server
    return server


class StartCost(unittest.TestCase):
    def test_the_core_and_the_claude_md_block_stay_small(self):
        self.assertLess(len(C3_CORE), 1300)
        self.assertLess(len(C3_CLAUDE_WORKFLOW), 400)

    def test_the_core_names_the_tools_of_the_daily_loop(self):
        for name in ("c3_search", "c3_read", "c3_impact", "c3_edit", "c3_validate", "c3_shell",
                     "c3_shell_job", "c3_memory", "c3_session", "[c3-access:confirm]", "[c3-mask:",
                     "env_creds", ".c3/MAP.md"):
            self.assertIn(name, C3_CORE)

    def test_the_server_sends_the_core_to_every_host(self):
        server = _server()
        for host in ("claude-code", "codex", "grok", "vscode"):
            self.assertTrue(server._build_instructions(host).startswith(C3_CORE), host)
        self.assertIn("Agent call", server._build_instructions("claude-code"))
        self.assertNotIn("Agent call", server._build_instructions("codex"))

    def test_both_writers_put_the_short_text_in_claude_md(self):
        from cli.c3 import _CLAUDE_MD_CONTENT
        self.assertEqual(_CLAUDE_MD_CONTENT, C3_CLAUDE_WORKFLOW)
        manager = ClaudeMdManager(project_path=".", session_mgr=None, indexer=None, memory=None,
                                  instructions_file="CLAUDE.md", supports_hooks=True, supports_clear=True)
        for nano in (False, True):
            self.assertEqual(manager._build_c3_workflow(nano=nano), C3_CLAUDE_WORKFLOW)

    def test_claude_md_says_what_to_do_without_the_server(self):
        self.assertIn("c3 doctor", C3_CLAUDE_WORKFLOW)
        self.assertIn("native tools", C3_CLAUDE_WORKFLOW)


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
        server = _server()
        listed = asyncio.run(_tools(server.mcp))
        for tool, needles in self.RULES.items():
            for needle in needles:
                self.assertIn(needle, listed[tool], f"{tool} no longer says {needle!r}")

    def test_a_masked_view_and_a_masked_write_explain_themselves(self):
        source = Path(__file__).resolve().parents[1].joinpath("services", "access_guard.py").read_text(encoding="utf-8")
        self.assertIn("do not copy", source)
        self.assertIn("route around it", source)


async def _tools(mcp) -> dict:
    from fastmcp import Client
    async with Client(mcp) as client:
        return {tool.name: tool.description or "" for tool in await client.list_tools()}


class RetiredGlobalBlock(unittest.TestCase):
    OLD = "# C3 - Global Enforcement (applies to all projects with C3 installed)\n\n## Tool Discipline\nold rules\n"

    def _run(self, text):
        from cli import c3
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp) / ".claude" / "CLAUDE.md"
            md.parent.mkdir()
            if text is not None:
                md.write_text(text, encoding="utf-8")
            out = io.StringIO()
            with mock.patch.object(Path, "home", return_value=Path(tmp)), contextlib.redirect_stdout(out):
                c3._retire_global_claude_md()
                c3._retire_global_claude_md()
            return (md.read_text(encoding="utf-8") if md.exists() else None), out.getvalue()

    def test_no_file_is_created(self):
        self.assertEqual(self._run(None), (None, ""))

    def test_a_file_that_was_all_ours_goes(self):
        for text in (self.OLD, f"{C3_BLOCK_BEGIN}\n{self.OLD}{C3_BLOCK_END}\n"):
            left, said = self._run(text)
            self.assertIsNone(left)
            self.assertIn("Deleted", said)

    def test_the_users_text_stays_on_both_sides(self):
        block = f"{C3_BLOCK_BEGIN}\n{self.OLD}{C3_BLOCK_END}"
        for middle in (block, self.OLD.strip()):
            left, _ = self._run(f"# Mine\n\nkeep one\n\n{middle}\n\n# Also mine: C3 notes\n\nkeep two\n")
            self.assertEqual(left, "# Mine\n\nkeep one\n\n# Also mine: C3 notes\n\nkeep two\n")

    def test_a_file_without_our_block_is_left_alone(self):
        text = "# Mine\n\nI like `# C3 - Global Enforcement` as a phrase.\n"
        self.assertEqual(self._run(text), (text, ""))

    def test_damaged_markers_are_reported_and_nothing_is_cut(self):
        text = f"{C3_BLOCK_END}\nmine\n{C3_BLOCK_BEGIN}\n"
        left, said = self._run(text)
        self.assertEqual(left, text)
        self.assertIn("by hand", said)


if __name__ == "__main__":
    unittest.main()
