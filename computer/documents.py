"""File, folder and document operations used by the execution engine.

Reading supports text, PDF, Word (.docx) and Excel (.xlsx). Writing supports
text, Word, Excel and folders. System folders are protected from writes.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".py", ".js", ".ts",
    ".html", ".htm", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".rst", ".sql",
}
SUPPORTED_READ_EXTENSIONS = TEXT_EXTENSIONS | {".pdf", ".docx", ".xlsx", ".xlsm"}

_SKIP_DIR_NAMES = {
    "appdata", "node_modules", ".git", ".venv", "venv", "__pycache__", "$recycle.bin",
    "system volume information", "windows", "program files", "program files (x86)",
    "programdata", "intel", "amd", "nvidia", "msocache", "perflogs", "recovery",
    ".vscode", ".cache", "site-packages",
}


class DocumentError(RuntimeError):
    pass


def desktop_dir() -> Path:
    """Real Desktop folder (handles OneDrive redirection through the registry)."""
    home = Path.home()
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "Desktop")
                candidate = Path(os.path.expandvars(str(value)))
                if candidate.is_dir():
                    return candidate
        except Exception:
            pass
    for candidate in (home / "Desktop", home / "OneDrive" / "Desktop"):
        if candidate.is_dir():
            return candidate
    return home / "Desktop"


def documents_dir() -> Path:
    home = Path.home()
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                value, _ = winreg.QueryValueEx(key, "Personal")
                candidate = Path(os.path.expandvars(str(value)))
                if candidate.is_dir():
                    return candidate
        except Exception:
            pass
    return home / "Documents"


def _special_dirs() -> dict[str, Path]:
    home = Path.home()
    return {
        "desktop": desktop_dir(),
        "documents": documents_dir(),
        "docs": documents_dir(),
        "downloads": home / "Downloads",
        "pictures": home / "Pictures",
        "music": home / "Music",
        "videos": home / "Videos",
    }


def resolve_path(raw: Any) -> Path:
    """Turn a user/plan path into an absolute Path. Supports 'Desktop/...'."""
    text = str(raw if raw is not None else "").strip().strip('"').strip("'")
    if not text:
        raise DocumentError("No file or folder path was given.")
    lowered = text.replace("\\", "/").rstrip("/").lower()
    specials = _special_dirs()
    if lowered in specials or lowered in ("~", "home", "userprofile"):
        return (Path.home() if lowered in ("~", "home", "userprofile") else specials[lowered]).resolve()
    normalized = text.replace("\\", "/")
    expanded = os.path.expandvars(os.path.expanduser(normalized))
    first, sep, rest = expanded.partition("/")
    if first.lower() in specials:
        base = specials[first.lower()]
        return (base / rest).resolve() if rest else base.resolve()
    path = Path(expanded)
    if not path.is_absolute():
        path = Path.home() / path
    return path.resolve()


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def assert_writable_path(path: Path) -> None:
    """Refuse writes into Windows, Program Files, ProgramData and startup folders."""
    env = os.environ
    protected: list[Path] = []
    for key in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        value = env.get(key)
        if value:
            protected.append(Path(value))
    for extra in (
        Path(env.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup",
        Path(env.get("PROGRAMDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup",
    ):
        if str(extra) not in ("", "."):
            protected.append(extra)
    if os.name != "nt":
        protected.extend([Path("/etc"), Path("/usr"), Path("/bin"), Path("/boot")])
    resolved = path.resolve()
    for root in protected:
        if _is_under(resolved, root):
            raise DocumentError(f"Writing inside the protected system folder '{root}' is not allowed.")
    # Never write directly to a drive root (e.g. C:\).
    if resolved.parent == resolved:
        raise DocumentError("Writing directly to a drive root is not allowed.")


def ensure_file_extension(path: Path, suffix: str) -> Path:
    return path if path.suffix.lower() == suffix else path.with_suffix(suffix)


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------
def _read_text_file(path: Path, max_chars: int) -> str:
    data = path.read_bytes()[: max(4096, max_chars * 4)]
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)[:max_chars]
        except Exception:
            continue
    return data.decode("utf-8", errors="replace")[:max_chars]


def _read_docx(path: Path, max_chars: int) -> str:
    try:
        import docx  # type: ignore
    except Exception as exc:
        raise DocumentError("Word reading needs the python-docx package.") from exc
    document = docx.Document(str(path))
    lines: list[str] = []
    for paragraph in document.paragraphs:
        if paragraph.text.strip():
            lines.append(paragraph.text.strip())
    for table in document.tables:
        for row in table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(lines)[:max_chars]


def _cell_to_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _read_xlsx(path: Path, max_chars: int) -> str:
    try:
        import openpyxl  # type: ignore
    except Exception as exc:
        raise DocumentError("Excel reading needs the openpyxl package.") from exc
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    out: list[str] = []
    try:
        for sheet in wb.worksheets:
            out.append(f"### Sheet: {sheet.title}")
            for row in sheet.iter_rows(values_only=True):
                if row is None:
                    continue
                cells = [_cell_to_text(v) for v in row]
                if any(c.strip() for c in cells):
                    out.append("\t".join(cells).rstrip())
                if sum(len(line) for line in out) >= max_chars:
                    break
            if sum(len(line) for line in out) >= max_chars:
                break
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return "\n".join(out)[:max_chars]


def _read_pdf(path: Path, max_chars: int) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except Exception as exc:
        raise DocumentError("PDF reading needs the pypdf package.") from exc
    reader = PdfReader(str(path))
    out: list[str] = []
    total = 0
    for index, page in enumerate(reader.pages[:40]):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        out.append(f"### Page {index + 1}\n{text.strip()}")
        total += len(text)
        if total >= max_chars:
            break
    joined = "\n".join(out).strip()
    if not joined:
        raise DocumentError("No text could be extracted. The PDF may be scanned images.")
    return joined[:max_chars]


def read_document(path_value: Any, max_chars: int = 12000) -> str:
    path = resolve_path(path_value)
    if not path.exists():
        raise DocumentError(f"File not found: {path}")
    if path.is_dir():
        raise DocumentError(f"'{path}' is a folder, not a document.")
    suffix = path.suffix.lower()
    limit = max(200, min(int(max_chars or 12000), 40000))
    if suffix in TEXT_EXTENSIONS or suffix == "":
        return _read_text_file(path, limit)
    if suffix == ".docx":
        return _read_docx(path, limit)
    if suffix in (".xlsx", ".xlsm"):
        return _read_xlsx(path, limit)
    if suffix == ".pdf":
        return _read_pdf(path, limit)
    raise DocumentError(f"Unsupported document type '{suffix}'. Supported: PDF, DOCX, XLSX and text files.")


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------
def write_text_file(path_value: Any, content: str) -> Path:
    path = resolve_path(path_value)
    assert_writable_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Always write '\n' line endings so text reads back exactly as written.
    path.write_text(str(content), encoding="utf-8", newline="\n")
    return path


def create_document(path_value: Any, content: str, title: str = "") -> Path:
    """Create a Word (.docx) document. Lines starting with '# ' become headings,
    lines starting with '- ' become list items."""
    path = ensure_file_extension(resolve_path(path_value), ".docx")
    assert_writable_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import docx  # type: ignore
    except Exception as exc:
        raise DocumentError("Word writing needs the python-docx package.") from exc
    document = docx.Document()
    if title:
        document.core_properties.title = title
        document.add_heading(title, level=0)
    for raw_line in str(content or "").splitlines():
        line = raw_line.rstrip()
        if not line.strip():
            continue
        if line.startswith("### "):
            document.add_heading(line[4:].strip(), level=3)
        elif line.startswith("## "):
            document.add_heading(line[3:].strip(), level=2)
        elif line.startswith("# "):
            document.add_heading(line[2:].strip(), level=1)
        elif re.match(r"^\s*[-*]\s+", line):
            document.add_paragraph(re.sub(r"^\s*[-*]\s+", "", line), style="List Bullet")
        else:
            document.add_paragraph(line)
    if not document.paragraphs:
        document.add_paragraph(" ")
    document.save(str(path))
    return path


def create_spreadsheet(path_value: Any, sheets: Iterable[dict[str, Any]]) -> Path:
    """Create an Excel (.xlsx) workbook. Each sheet: {name, rows: [[...], ...]}."""
    path = ensure_file_extension(resolve_path(path_value), ".xlsx")
    assert_writable_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import openpyxl  # type: ignore
    except Exception as exc:
        raise DocumentError("Excel writing needs the openpyxl package.") from exc
    sheet_list = list(sheets or [])
    if not sheet_list:
        raise DocumentError("A spreadsheet needs at least one sheet with rows.")
    wb = openpyxl.Workbook()
    default_sheet = wb.active
    first = True
    for index, sheet in enumerate(sheet_list[:20]):
        name = re.sub(r"[\[\]:*?/\\]", " ", str(sheet.get("name") or f"Sheet{index + 1}")).strip()[:31] or f"Sheet{index + 1}"
        rows = sheet.get("rows") or []
        if first:
            ws = default_sheet
            ws.title = name
            first = False
        else:
            ws = wb.create_sheet(title=name)
        for row in rows:
            if isinstance(row, (list, tuple)):
                values = list(row)
            else:
                values = [row]
            ws.append([_excel_safe(v) for v in values])
        # Simple, readable formatting: bold first row, sized columns.
        if ws.max_row >= 1:
            for cell in ws[1]:
                cell.font = openpyxl.styles.Font(bold=True)
        for column_cells in ws.columns:
            width = 10
            for cell in list(column_cells)[:60]:
                width = max(width, min(48, len(_cell_to_text(cell.value)) + 2))
            column_letter = getattr(column_cells[0], "column_letter", None)
            if column_letter:
                ws.column_dimensions[column_letter].width = width
    wb.save(str(path))
    return path


def _excel_safe(value: Any) -> Any:
    """Never let text starting with '=' become a formula in the workbook."""
    if isinstance(value, str):
        if value.startswith(("=", "+", "-", "@")) and len(value) > 1:
            # Keep negative numbers numeric-looking, escape text formulas.
            if not re.match(r"^-\d[\d,.]*$", value):
                return "'" + value
        return value[:32000]
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, (list, tuple, dict)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def create_folder(path_value: Any) -> Path:
    path = resolve_path(path_value)
    assert_writable_path(path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def move_file(source_value: Any, destination_value: Any) -> Path:
    source = resolve_path(source_value)
    destination = resolve_path(destination_value)
    if not source.exists():
        raise DocumentError(f"Source not found: {source}")
    assert_writable_path(destination)
    if destination.is_dir():
        destination = destination / source.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and destination.resolve() != source.resolve():
        raise DocumentError(f"Destination already exists: {destination}")
    if destination.resolve() == source.resolve():
        raise DocumentError("Source and destination are the same.")
    source.rename(destination)
    return destination


def rename_file(path_value: Any, new_name: str) -> Path:
    source = resolve_path(path_value)
    if not source.exists():
        raise DocumentError(f"File not found: {source}")
    new_name = str(new_name or "").strip()
    if not new_name or any(ch in new_name for ch in '\\/:*?"<>|') or new_name in (".", ".."):
        raise DocumentError("The new name is not valid.")
    destination = source.with_name(new_name)
    assert_writable_path(destination)
    if destination.exists():
        raise DocumentError(f"A file named '{new_name}' already exists in that folder.")
    source.rename(destination)
    return destination


def _clear_readonly_and_retry(func: Any, path: str, _exc: Any) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def delete_file(path_value: Any, recursive: bool = False) -> Path:
    """Delete one file, or one folder when recursive is true (folder and all contents)."""
    path = resolve_path(path_value)
    assert_writable_path(path)
    if not path.exists():
        raise DocumentError(f"Path not found: {path}")
    if path.is_dir():
        if not recursive:
            raise DocumentError(
                f"'{path}' is a folder. To delete this folder and all its contents, call delete_file again "
                "with the same path and recursive: true."
            )
        shutil.rmtree(path, onexc=_clear_readonly_and_retry)
        return path
    path.unlink()
    return path


# --------------------------------------------------------------------------
# Discovery
# --------------------------------------------------------------------------
def list_dir(path_value: Any, limit: int = 200) -> list[dict[str, Any]]:
    path = resolve_path(path_value)
    if not path.exists():
        raise DocumentError(f"Folder not found: {path}")
    if not path.is_dir():
        raise DocumentError(f"'{path}' is not a folder.")
    entries: list[dict[str, Any]] = []
    for child in sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[: max(1, min(limit, 500))]:
        try:
            stat = child.stat()
            entries.append(
                {
                    "name": child.name,
                    "path": str(child),
                    "type": "folder" if child.is_dir() else "file",
                    "extension": child.suffix.lower(),
                    "size": stat.st_size,
                    "modified": int(stat.st_mtime),
                }
            )
        except OSError:
            continue
    return entries


def format_size(num_bytes: Any) -> str:
    """Readable size text, for example '1.2 GB'."""
    try:
        size = float(num_bytes or 0)
    except (TypeError, ValueError):
        size = 0.0
    if size < 1024:
        return f"{int(size)} bytes"
    value = size
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} TB"


def _is_link(path: Path) -> bool:
    """True for a symbolic link or a Windows junction/reparse point."""
    try:
        if path.is_symlink():
            return True
        info = path.lstat()
        flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(getattr(info, "st_file_attributes", 0) & flag)
    except OSError:
        return False


def _folder_size(path: Path, deadline: float, workers: int = 8) -> tuple[int, int, bool]:
    """Total bytes and file count under path. complete=False when cut short.

    Folders are read in parallel so slow disks do not make the task look stuck.
    """
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    cancel = threading.Event()
    lock = threading.Lock()
    totals = {"size": 0, "files": 0, "complete": True}

    def work(root: Path) -> list[Path]:
        size = 0
        files = 0
        subdirs: list[Path] = []
        stack = [root]
        while stack:
            if cancel.is_set() or time.monotonic() >= deadline:
                cancel.set()
                break
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        if cancel.is_set() or time.monotonic() >= deadline:
                            cancel.set()
                            break
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                info = entry.stat(follow_symlinks=False)
                                if getattr(info, "st_file_attributes", 0) & flag:
                                    continue
                                subdirs.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                size += entry.stat(follow_symlinks=False).st_size
                                files += 1
                        except OSError:
                            with lock:
                                totals["complete"] = False
            except OSError:
                with lock:
                    totals["complete"] = False
        with lock:
            totals["size"] += size
            totals["files"] += files
        return subdirs

    level = [path]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        while level and not cancel.is_set() and time.monotonic() < deadline:
            found: list[Path] = []
            for subdirs in pool.map(work, level):
                found.extend(subdirs)
            if found and len(found) > 4000:
                with lock:
                    totals["complete"] = False
            level = found[:4000]
    complete = bool(totals["complete"]) and not cancel.is_set()
    return int(totals["size"]), int(totals["files"]), complete


def _robocopy_folder_size(path: Path, timeout: float) -> tuple[int, int, bool] | None:
    """(bytes, files, complete) from 'robocopy /L' (list only, no copy). None if not usable."""
    if os.name != "nt":
        return None
    exe = shutil.which("robocopy") or str(
        Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "robocopy.exe"
    )
    if not Path(exe).is_file():
        return None
    cmd = [
        exe, str(path), "NULL", "/L", "/E", "/BYTES", "/NFL", "/NDL", "/NJH",
        "/XJ", "/R:0", "/W:0", "/NC", "/NS",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=max(1.0, timeout),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return None
    # The last three summary rows are always Dirs, Files, Bytes (any UI language).
    rows = re.findall(r"^\s*\S[^:\r\n]*:\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s*$", proc.stdout, re.M)
    if len(rows) < 3:
        return None
    _dirs, files, size = rows[-3][0], int(rows[-2][0]), int(rows[-1][0])
    # Robocopy exit codes 0-7 are normal list results; 8 and above mean errors.
    return size, files, proc.returncode < 8


def folder_sizes(path_value: Any, *, time_budget: float = 120.0, max_folders: int = 60) -> dict[str, Any]:
    """Size of every folder directly inside path_value, largest first."""
    root = resolve_path(path_value)
    if not root.exists():
        raise DocumentError(f"Folder not found: {root}")
    if not root.is_dir():
        raise DocumentError(f"'{root}' is not a folder.")
    try:
        budget = max(1.0, min(float(time_budget or 120.0), 300.0))
    except (TypeError, ValueError):
        budget = 120.0
    deadline = time.monotonic() + budget
    folders: list[dict[str, Any]] = []
    links = 0
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise DocumentError(f"Could not read the folder {root}: {exc}") from exc
    def add_unmeasured(child: Path) -> None:
        folders.append(
            {
                "name": child.name,
                "path": str(child),
                "size": 0,
                "size_text": "not measured",
                "files": 0,
                "complete": False,
                "measured": False,
            }
        )

    for child in children:
        if len(folders) >= max(1, min(int(max_folders or 60), 200)):
            break
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        if _is_link(child):
            links += 1
            continue
        remaining = deadline - time.monotonic()
        fast = _robocopy_folder_size(child, remaining) if remaining > 0 else None
        if fast is None and (remaining <= 0 or time.monotonic() >= deadline):
            add_unmeasured(child)
            continue
        if fast is not None:
            size, files, complete = fast
        else:
            size, files, complete = _folder_size(child, deadline)
        folders.append(
            {
                "name": child.name,
                "path": str(child),
                "size": size,
                "size_text": format_size(size),
                "files": files,
                "complete": complete,
                "measured": True,
            }
        )
    folders.sort(key=lambda item: (-int(item["size"]), str(item["name"]).lower()))
    total = sum(int(item["size"]) for item in folders)
    return {
        "path": str(root),
        "folders": folders,
        "total_size": total,
        "total_text": format_size(total),
        "total_files": sum(int(item["files"]) for item in folders),
        "complete": all(item["complete"] for item in folders),
        "links_skipped": links,
    }


def find_files(
    query: str = "",
    extensions: Iterable[str] | None = None,
    directory: Any = None,
    max_results: int = 25,
    max_depth: int = 5,
) -> list[dict[str, Any]]:
    """Search files by name tokens and optional extensions under a folder."""
    root = resolve_path(directory) if directory else Path.home()
    if not root.is_dir():
        raise DocumentError(f"Search folder not found: {root}")
    tokens = [t for t in re.split(r"\s+", (query or "").strip().lower()) if t and t not in ("the", "a", "an", "and", "latest", "my", "on", "in")]
    exts = {("." + e.lower().lstrip(".")) if not e.startswith(".") else e.lower() for e in (extensions or [])}
    limit = max(1, min(int(max_results or 25), 100))
    root_depth = len(root.parts)
    candidates: list[tuple[int, float, dict[str, Any]]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        if len(current.parts) - root_depth >= max_depth:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if d.lower() not in _SKIP_DIR_NAMES and not d.startswith(".")]
        for filename in filenames:
            scanned += 1
            if scanned > 120000:
                break
            lower = filename.lower()
            suffix = Path(lower).suffix
            if exts and suffix not in exts:
                continue
            if tokens:
                if not any(token in lower for token in tokens):
                    continue
            if tokens and all(token in lower for token in tokens):
                score = 0
            elif tokens and any(token in lower for token in tokens):
                score = 1
            else:
                score = 2
            full = current / filename
            try:
                stat = full.stat()
            except OSError:
                continue
            candidates.append(
                (
                    score,
                    -stat.st_mtime,
                    {
                        "name": filename,
                        "path": str(full),
                        "folder": str(current),
                        "extension": suffix,
                        "size": stat.st_size,
                        "modified": int(stat.st_mtime),
                    },
                )
            )
        if scanned > 120000:
            break
    candidates.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in candidates[:limit]]


def summarize_csv(text: str) -> str:  # small helper used by tests and tools
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)[:50]
    return "\n".join(", ".join(row) for row in rows)
