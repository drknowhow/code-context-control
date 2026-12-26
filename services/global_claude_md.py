"""Take C3's old rules out of the user's ~/.claude/CLAUDE.md.

Up to 2.164 ``c3 install-mcp`` kept a copy of C3's rules in that file. The MCP
server sends them now, where C3 runs, so the copy only costs tokens in every
session of every project. The file is the user's, so C3 never edits or deletes
it: it renames the file when all of it is a text that C3 is known to have
written, and otherwise only says that the old rules may be there.
"""
import hashlib
import os
import uuid
from pathlib import Path

from services.claude_md import C3_BLOCK_BEGIN, C3_BLOCK_END

_HEADING = "# C3 - Global Enforcement (applies to all projects with C3 installed)"

# sha256 (first 16 digits) of every text C3 ever wrote there, from the history
# of cli/c3.py. No version writes one any more, so the list is complete.
_KNOWN = frozenset((
    "63a147f17816530e", "1b105d86a8bf9d41", "2e83bb42c6580813", "baf3b9128cf6aa2b", "1697245e2dd8268c",
    "9d4251ab167d0bd1", "0bc81112843f421a", "16531ce9392c4ac8", "523e9c4ecbbd9b8a", "66897f097e172d8d",
    "af8c84a134b5e9b7", "ad13ff8d03e179be", "bb1f990e95840e5e", "0db2caa661755538",
))


def is_all_ours(text: str) -> bool:
    """True when ``text`` is one known C3 text, with or without its markers, and nothing else."""
    body = text.removeprefix("\ufeff").replace("\r\n", "\n").strip("\n")
    if body.startswith(C3_BLOCK_BEGIN + "\n") and body.endswith("\n" + C3_BLOCK_END):
        body = body[len(C3_BLOCK_BEGIN):-len(C3_BLOCK_END)].strip("\n")
    return hashlib.sha256(body.encode()).hexdigest()[:16] in _KNOWN


def retire(path: Path) -> str:
    """Rename the file at ``path`` if all of it is C3's; says what was done, "" for nothing."""
    try:
        linked = path.is_symlink() or path.stat().st_nlink > 1
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    text = raw.decode("utf-8")
    if _HEADING not in text.removeprefix("\ufeff").splitlines():
        return ""
    if linked or not is_all_ours(text):
        return (f"Note: {path} may hold old rules of C3's (\"{_HEADING}\"). It was left as it is. "
                "The MCP server sends the rules now, so you can remove what you recognise as C3's.")

    # Installs run side by side, and a program that has the file open can still
    # write to it after the move. So the moved file stays, and nothing is lost.
    aside = path.with_name(f"{path.name}.c3-old-{uuid.uuid4().hex[:8]}")
    try:
        os.rename(path, aside)
        if aside.read_bytes() == raw:
            return f"Renamed {path} to {aside.name}  (it held only C3's old rules, which the MCP server sends now)"
        os.link(aside, path)  # unlike a rename, never replaces a file that is there by now
        aside.unlink()
        return ""
    except FileNotFoundError:
        # Another install has it. On Windows both moves can succeed, and then
        # the file is where the later one put it.
        return ""
    except OSError as e:
        if not aside.exists():
            raise
        return f"Warning: {path} was in use ({e.strerror}). Its text is in {aside}"
