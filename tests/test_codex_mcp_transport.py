"""Real stdio handshake and tool call, without starting an AI client or model.

Each host case runs in its own interpreter: a second stdio ClientSession inside
one pytest process intermittently never sees its initialize response on
Windows (asyncio proactor loop reuse), which is a client-harness artefact, not
a server defect. One process per session is also how real clients behave.
"""
import asyncio
import inspect
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _field(obj, *names):
    """mcp 1.x exposes camelCase result fields, mcp 2.x snake_case."""
    for name in names:
        if hasattr(obj, name):
            return getattr(obj, name)
    raise AttributeError(f"{type(obj).__name__} has none of {names}")


def _exercise(host: str, tmp_path: Path) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.types import Implementation

    sys.path.insert(0, str(REPO))  # this child runs from tests/, and a C3 may be installed
    from test_start_core import HandedOffRules

    from services.claude_md import C3_CORE

    project = tmp_path / "project with spaces"
    project.mkdir()
    c3 = project / ".c3"
    c3.mkdir()
    # Deliberately disagree with the caller: project preference cannot identify
    # the connecting client. Child configuration and all state are isolated.
    (c3 / "config.json").write_text(json.dumps({"ide": "claude-code" if host == "codex" else "codex",
        # A dead Ollama port: on a developer box with a live Ollama, session save
        # would otherwise wait on a cold model load and trip the read timeout.
        "hybrid": {"HYBRID_DISABLE_SLTM": True, "rag": {"enabled": False},
                   "ollama_base_url": "http://127.0.0.1:9"},
        "delegate": {"codex_enabled": False, "gemini_enabled": False}}))
    (project / "example.py").write_text("def answer():\n    return 42\n")
    home = tmp_path / "home"
    home.mkdir()
    env = dict(os.environ)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "CODEX_HOME": str(home / ".codex"),
                "C3_BENCHMARK_MODE": "1", "C3_TELEMETRY_OPT_IN": "0", "SENTRY_DSN": "",
                "CODEX_THREAD_ID": "synthetic-codex-thread", "CLAUDE_CODE_SESSION_ID": "synthetic-claude-thread"})
    params = StdioServerParameters(command=sys.executable,
        args=[str(REPO / "cli/mcp_server.py"), "--project", str(project), "--host", host],
        cwd=str(project), env=env)

    # mcp 1.x types read_timeout_seconds as a timedelta, mcp 2.x as a float.
    annotation = str(inspect.signature(ClientSession.__init__).parameters["read_timeout_seconds"].annotation)
    read_timeout = timedelta(seconds=30) if "timedelta" in annotation else 30.0

    async def run():
        with (tmp_path / "mcp-stderr.log").open("w", encoding="utf-8") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=read_timeout,
                                         client_info=Implementation(name=host, version="test")) as client:
                    initialized = await client.initialize()
                    assert "C3" in _field(initialized, "serverInfo", "server_info").name
                    extra = "\n- An Agent call with no model runs one tier below you; pass model= to choose."
                    assert initialized.instructions == C3_CORE + (extra if host == "claude-code" else "")
                    tools = await client.list_tools()
                    assert {"c3_shell", "c3_edit", "c3_memory"} <= {t.name for t in tools.tools}
                    described = {t.name: t.description for t in tools.tools}
                    for name, needles in HandedOffRules.RULES.items():
                        assert all(needle in described[name] for needle in needles), name
                    read_only = {
                        t.name for t in tools.tools
                        if t.annotations and _field(t.annotations, "readOnlyHint", "read_only_hint")
                    }
                    assert read_only == {"c3_read", "c3_search"}
                    response = await client.call_tool("c3_read", {"file_path": "example.py", "lines": [1, 2]})
                    assert not _field(response, "isError", "is_error")
                    assert "42" in "\n".join(getattr(c, "text", "") for c in response.content)
                    await client.call_tool("c3_session", {"action": "save", "summary": "Transport smoke test"})
        sessions = [json.loads(p.read_text(encoding="utf-8")) for p in (c3 / "sessions").glob("session_*.json")]
        assert sessions
        assert sessions[-1]["source_ide"] == host
        assert sessions[-1]["host_session_id"] == ("synthetic-codex-thread" if host == "codex" else "synthetic-claude-thread")

    asyncio.run(asyncio.wait_for(run(), timeout=55))


@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_stdio_host_session(tmp_path, host):
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), host, str(tmp_path)],
                            cwd=str(REPO), capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=120)
    assert result.returncode == 0, f"child failed for host={host}\n{result.stdout}\n{result.stderr}"


if __name__ == "__main__":
    _exercise(sys.argv[1], Path(sys.argv[2]))
