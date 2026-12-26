"""Code workspace helpers: search, read with line numbers, write with a diff
preview and run one approved command."""
from __future__ import annotations

import difflib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from computer import documents

CODE_EXTENSIONS = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".c", ".h", ".cpp", ".hpp", ".cs",
    ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".sql", ".sh", ".ps1", ".bat", ".cmd",
    ".html", ".css", ".scss", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".md",
    ".txt", ".xml",
}
SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", "dist", "build", "site-packages", ".idea", ".next", ".cache",
}
MAX_FILE_BYTES = 1_500_000
MAX_OUTPUT_CHARS = 8000

# Local guard, independent of the model and the user's approval.
_BLOCKED_COMMAND_RE = re.compile(
    r"(?i)(?:\brunas\b|-verb\s+runas|\bformat\s+[a-z]:|\bdiskpart\b|\bvssadmin\b|"
    r"\bbcdedit\b|\bcipher\s+/w|\breg\s+delete\b|\bshutdown\b|\brestart-computer\b|"
    r"\bstop-computer\b|\brm\s+-rf\s+/(?:\s|$)|\bdel\s+[^\n]*/s[^\n]*\\windows\b)"
)


class CodeWorkspaceError(RuntimeError):
    pass


def _is_text(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return b"\0" not in fh.read(1024)
    except OSError:
        return False


def search_code(
    query: Any,
    directory: Any = None,
    extensions: list[str] | None = None,
    max_results: int = 40,
) -> dict[str, Any]:
    """Find lines that contain the query text under a folder."""
    needle = str(query or "").strip()
    if not needle:
        raise CodeWorkspaceError("search_code needs 'query'.")
    root = documents.resolve_path(directory or "~")
    if not root.is_dir():
        raise CodeWorkspaceError(f"Folder not found: {root}")
    wanted = {e.lower() if str(e).startswith(".") else "." + str(e).lower() for e in (extensions or [])}
    limit = max(1, min(int(max_results or 40), 100))
    needle_lower = needle.lower()
    matches: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d.lower() not in SKIP_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            suffix = path.suffix.lower()
            if suffix not in CODE_EXTENSIONS:
                continue
            if wanted and suffix not in wanted:
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES or not _is_text(path):
                    continue
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                if needle_lower in line.lower():
                    matches.append({"path": str(path), "line": number, "text": line.strip()[:200]})
                    if len(matches) >= limit:
                        return {"root": str(root), "matches": matches, "truncated": True, "query": needle}
    return {"root": str(root), "matches": matches, "truncated": False, "query": needle}


def read_code_file(path_value: Any, start_line: int = 1, max_lines: int = 200) -> dict[str, Any]:
    path = documents.resolve_path(path_value)
    if not path.is_file():
        raise CodeWorkspaceError(f"File not found: {path}")
    if not _is_text(path):
        raise CodeWorkspaceError(f"'{path.name}' is a binary file, not a code or text file.")
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    start = max(1, int(start_line or 1))
    count = max(1, min(int(max_lines or 200), 400))
    shown = lines[start - 1 : start - 1 + count]
    numbered = "\n".join(f"{number:>5} | {line}" for number, line in enumerate(shown, start))
    return {
        "path": str(path),
        "start_line": start,
        "end_line": start + len(shown) - 1 if shown else start,
        "total_lines": total,
        "truncated": start - 1 + len(shown) < total,
        "text": numbered,
    }


def _diff(old: str, new: str, name: str, existed: bool) -> str:
    lines = list(
        difflib.unified_diff(
            old.splitlines(),
            new.splitlines(),
            fromfile=f"before/{name}" if existed else "/dev/null",
            tofile=f"after/{name}",
            lineterm="",
            n=2,
        )
    )
    text = "\n".join(lines) or "(no text change)"
    return text[:6000]


def preview_write(path_value: Any, content: Any) -> dict[str, Any]:
    """Show what write_code_file would change, without writing."""
    path = documents.resolve_path(path_value)
    existed = path.is_file()
    old = path.read_text(encoding="utf-8", errors="replace") if existed else ""
    new = str(content if content is not None else "")
    return {
        "path": str(path),
        "created": not existed,
        "changed": old != new,
        "diff": _diff(old, new, path.name, existed),
    }


def write_code_file(path_value: Any, content: Any) -> dict[str, Any]:
    preview = preview_write(path_value, content)
    path = documents.resolve_path(path_value)
    documents.assert_writable_path(path)
    new = str(content if content is not None else "")
    if preview["changed"] or preview["created"]:
        documents.write_text_file(path, new)
    return preview


def run_command(command: Any, cwd: Any = None, timeout: int = 60) -> dict[str, Any]:
    """Run one command in a folder and return exit code and output."""
    cmd = str(command or "").strip()
    if not cmd:
        raise CodeWorkspaceError("run_command needs 'command'.")
    if _BLOCKED_COMMAND_RE.search(cmd):
        raise CodeWorkspaceError("This command is blocked by Auren's local safety rules (system, disk or elevation commands are not allowed).")
    workdir = documents.resolve_path(cwd) if cwd else Path.home()
    if not workdir.is_dir():
        raise CodeWorkspaceError(f"Folder not found: {workdir}")
    seconds = max(1, min(int(timeout or 60), 120))
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=str(workdir),
            capture_output=True,
            timeout=seconds,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        return {
            "command": cmd,
            "cwd": str(workdir),
            "exit_code": None,
            "timed_out": True,
            "output": f"The command did not finish within {seconds} seconds and was stopped.",
        }
    raw = (proc.stdout or b"") + b"\n" + (proc.stderr or b"")
    output = raw.decode("utf-8", errors="replace").strip()[:MAX_OUTPUT_CHARS]
    return {
        "command": cmd,
        "cwd": str(workdir),
        "exit_code": proc.returncode,
        "timed_out": False,
        "output": output,
    }
