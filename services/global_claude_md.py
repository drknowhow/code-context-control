"""Take C3's old rules out of the user's ~/.claude/CLAUDE.md.

Up to 2.164 ``c3 install-mcp`` kept a copy of C3's rules in that file.
The MCP server sends them now, where C3 runs, so the copy only costs tokens in
every session of every project. The file is the user's, so nothing is guessed:
only a text that C3 is known to have written is removed, everything else keeps
its bytes, and the file as it was stays beside it.
"""
import hashlib
import os
import time
from pathlib import Path

from services.claude_md import C3_BLOCK_BEGIN, C3_BLOCK_END

_FIRST_LINE = "# C3 - Global Enforcement (applies to all projects with C3 installed)"
_LAST_LINE = "the C3 workflow. Drift is the most common failure mode."

# sha256 (first 16 digits) of every text C3 ever wrote there, from the history
# of cli/c3.py. No version writes one any more, so the list is complete.
_KNOWN = frozenset((
    "63a147f17816530e", "1b105d86a8bf9d41", "2e83bb42c6580813", "baf3b9128cf6aa2b", "1697245e2dd8268c",
    "9d4251ab167d0bd1", "0bc81112843f421a", "16531ce9392c4ac8", "523e9c4ecbbd9b8a", "66897f097e172d8d",
    "af8c84a134b5e9b7", "ad13ff8d03e179be", "bb1f990e95840e5e", "0db2caa661755538",
))


def _bare(line: str) -> str:
    return line.lstrip("\ufeff").rstrip("\r\n")


def without_c3(text: str) -> str:
    """``text`` without each known C3 text in it, and without the markers around one."""
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    fenced = False
    at = 0
    while at < len(lines):
        bare = _bare(lines[at])
        if bare.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        start = at + 1 if bare == C3_BLOCK_BEGIN else at
        end = None if fenced else _end_of_known(lines, start)
        if end is not None and start > at:
            end = end + 1 if end < len(lines) and _bare(lines[end]) == C3_BLOCK_END else None
        if end is None:
            kept.append(lines[at])
            at += 1
            continue
        at = end
        if not kept or not kept[-1].strip():
            while at < len(lines) and not lines[at].strip():
                at += 1
    return "".join(kept)


def _end_of_known(lines: list[str], start: int) -> int | None:
    if start >= len(lines) or _bare(lines[start]) != _FIRST_LINE:
        return None
    for end in range(start + 1, len(lines)):
        if _bare(lines[end]) == _LAST_LINE:
            body = "\n".join(_bare(line) for line in lines[start:end + 1])
            return end + 1 if hashlib.sha256(body.encode()).hexdigest()[:16] in _KNOWN else None
    return None


def retire(path: Path) -> str:
    """Remove C3's text from the file at ``path``; says what was done, "" for nothing.

    Installs can run side by side and an editor may save meanwhile, so the file
    is first moved aside, which is one step, and checked again there.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    text = raw.decode("utf-8")
    left = without_c3(text)
    if left == text:
        if _FIRST_LINE in text or C3_BLOCK_BEGIN in text:
            return f"Kept  {path}  (C3's old rules in it were changed; C3 no longer needs them there, so you can delete them)"
        return ""
    if path.is_symlink():
        return f"Kept  {path}  (it is a link; C3's old rules in it are no longer needed, so you can delete them)"

    backup = path.with_name(f"{path.name}.c3-backup-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}")
    try:
        os.replace(path, backup)
    except FileNotFoundError:
        return ""
    try:
        if backup.read_bytes() != raw:
            raise OSError("it was saved by another program just now")
        if left.strip("\ufeff \t\r\n"):
            with open(path, "x", encoding="utf-8", newline="") as f:
                f.write(left)
    except OSError as e:
        if path.exists():
            return f"Warning: {path} was written by another program meanwhile; the file as it was is {backup}"
        os.replace(backup, path)
        return f"Kept  {path}  (C3's old rules are still in it: {e})"
    if path.exists():
        return f"Updated {path}  (removed C3's old rules, which the MCP server sends now; the file as it was: {backup.name})"
    backup.unlink()
    return f"Deleted {path}  (it held only C3's old rules, which the MCP server sends now)"
