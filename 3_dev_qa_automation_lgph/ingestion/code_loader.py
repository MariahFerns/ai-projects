"""Walk a code repo and chunk it: Python by top-level function/class, everything else by line windows."""

from __future__ import annotations

import ast
from pathlib import Path

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist", "target",
             ".idea", ".vscode", ".pytest_cache", "site-packages", "coverage"}
CODE_EXTS = {".py", ".java", ".kt", ".js", ".ts", ".tsx", ".jsx", ".cs", ".go", ".rb", ".sql",
             ".yaml", ".yml", ".json", ".xml", ".properties", ".ini", ".toml", ".cfg", ".feature", ".md"}
MAX_FILE_BYTES = 300_000
WINDOW_LINES = 80


def iter_code_files(root: Path):
    for path in sorted(root.rglob("*")):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_file() and path.suffix.lower() in CODE_EXTS and path.stat().st_size <= MAX_FILE_BYTES:
            yield path


def chunk_code_repo(root: Path) -> list[dict]:
    chunks = []
    for path in iter_code_files(root):
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if not text.strip():
            continue
        pieces = _python_pieces(text) if path.suffix == ".py" else None
        if pieces is None:
            pieces = _line_windows(text)
        for i, (label, body) in enumerate(pieces):
            chunks.append({
                "id": f"{rel}#{i}",
                "source": rel,
                "section": label,
                # File path is part of the text so retrieval can match on module names too.
                "text": f"# File: {rel} ({label})\n{body}",
            })
    return chunks


def _python_pieces(text: str) -> list[tuple[str, str]] | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    lines = text.splitlines()
    pieces, covered = [], set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            start = min([d.lineno for d in node.decorator_list] + [node.lineno]) - 1
            end = node.end_lineno or start + 1
            body = "\n".join(lines[start:end])
            kind = "class" if isinstance(node, ast.ClassDef) else "def"
            for j, window in enumerate(_line_windows(body, WINDOW_LINES * 2)):
                pieces.append((f"{kind} {node.name}" + (f" part {j + 1}" if j else ""), window[1]))
            covered.update(range(start, end))
    # Module-level code (imports, constants, fixtures config) as one extra piece.
    rest = "\n".join(line for i, line in enumerate(lines) if i not in covered).strip()
    if rest:
        pieces.insert(0, ("module", rest[:6000]))
    return pieces


def _line_windows(text: str, size: int = WINDOW_LINES) -> list[tuple[str, str]]:
    lines = text.splitlines()
    return [(f"lines {i + 1}-{min(i + size, len(lines))}", "\n".join(lines[i:i + size]))
            for i in range(0, len(lines), size)]


def repo_tree(root: Path, max_lines: int = 200) -> str:
    """Compact directory listing used to show the automation framework's layout to the LLM."""
    out = []
    for path in iter_code_files(root):
        out.append(path.relative_to(root).as_posix())
        if len(out) >= max_lines:
            out.append("... (truncated)")
            break
    return "\n".join(out)
