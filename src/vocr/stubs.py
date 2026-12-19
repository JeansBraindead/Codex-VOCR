"""Stub workspace: full files for the task, signature-only skeletons for context.

In strict isolation a worker gets a directory containing only the files it may
change (byte-exact copies) plus skeletons of the files it needs to know about
(signatures, docstrings, imports; bodies omitted). Afterwards `collect_changes`
diffs the workspace against the manifest and `apply_changes` writes the result
into the real worktree. Skeletons are never synced back.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

MANIFEST_NAME = ".vocr_stub_manifest.json"
IGNORED_DIRS = {".vocr", ".git", "__pycache__"}
UNKNOWN_HEAD_LINES = 40
MAX_CONST_CHARS = 120
MAX_DOCSTRING_LINES = 15

_HASH_COMMENT = {".py", ".pyi", ".rb", ".sh", ".bash", ".ps1", ".r", ".pl", ".toml", ".yaml", ".yml"}
_BRACE_LANGS = {
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".kts", ".scala", ".cs",
    ".c", ".h", ".cpp", ".cc", ".cxx", ".hpp", ".hh", ".swift", ".php", ".dart",
}  # fmt: skip
_LINE_LANGS = {".rb", ".sh", ".bash", ".ps1", ".lua", ".ex", ".exs"}

_IMPORT_RE = re.compile(
    r"^\s*(?:import\b|from\s+\S+\s+import\b|export\s+\*|export\s+\{|export\s+(?:default\s+)?[\w$]+\s*;?\s*$|"
    r"use\s|using\s|package\s|namespace\s+[\w.]+\s*;|#\s*include\b|require(?:_relative)?\b|"
    r"(?:const|let|var)\s+[\w${}\s,]+=\s*require\()"
)
_CONTAINER_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:pub(?:\([\w:]+\))?\s+)?"
    r"(?:(?:public|private|protected|internal|static|abstract|final|sealed|partial|data|open|unsafe)\s+)*"
    r"(?:class|interface|enum|struct|trait|impl|namespace|module|object|record|union|"
    r"type\s+\w+\s+(?:struct|interface))\b"
)
_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:pub(?:\([\w:]+\))?\s+)?"
    r"(?:(?:public|private|protected|internal|static|abstract|final|override|virtual|async|unsafe|const|"
    r"extern|inline|suspend|open)\s+)*"
    r"(?:function\b|func\b|fn\b|def\b)"
)
_TYPE_ALIAS_RE = re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?type\s+\w+.*=")
_ARROW_RE = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+[\w$]+\s*(?::[^=]+)?=\s*(?:async\s+)?(?:\([^)]*\)|[\w$]+)\s*(?::[^=]+)?=>")
_METHOD_RE = re.compile(
    r"^\s*(?:@\w+\s+)?(?:(?:public|private|protected|internal|static|abstract|final|override|virtual|async|"
    r"readonly|get|set|synchronized|native|extern|inline|const|unsafe|suspend|open|operator)\s+)*"
    r"(?:[\w$<>\[\],.?*&:]+\s+)*[\w$~]+\s*(?:<[^>]*>)?\s*\([^;]*$"
)
_CONTROL = {"if", "for", "while", "switch", "catch", "return", "else", "do", "try", "with", "foreach", "using", "lock", "new", "throw", "await", "sizeof", "typeof", "delete", "case"}  # fmt: skip
_LINE_DECL_RE = re.compile(r"^\s*(?:def|class|module|function|func|fn)\b|^\s*[\w-]+\s*\(\)\s*\{")


# --------------------------------------------------------------------------- skeletons


def skeleton(path: Path, text: str) -> str:
    """Signature-only view of a source file (bodies omitted). Untrusted data, like the source."""
    suffix = path.suffix.lower()
    if suffix in {".py", ".pyi"}:
        result = _python_skeleton(text)
        if result is not None:
            return result
        return _with_header("#", _line_skeleton(text))
    if suffix in _BRACE_LANGS:
        return _with_header("//", _brace_skeleton(text))
    if suffix in _LINE_LANGS:
        return _with_header("#", _line_skeleton(text))
    lines = text.splitlines()
    head = "\n".join(lines[:UNKNOWN_HEAD_LINES])
    if len(lines) > UNKNOWN_HEAD_LINES:
        head += f"\n... [VOCR skeleton: {len(lines) - UNKNOWN_HEAD_LINES} more lines omitted]"
    return head + "\n"


def _with_header(comment: str, body: str) -> str:
    return f"{comment} VOCR skeleton: bodies omitted\n{body}".rstrip("\n") + "\n"


def _docstring_node(body: list[ast.stmt]) -> ast.stmt | None:
    first = body[0] if body else None
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        doc = first.value.value
        lines = doc.splitlines()
        if len(lines) > MAX_DOCSTRING_LINES:
            doc = "\n".join(lines[:MAX_DOCSTRING_LINES]) + "\n..."
        return ast.Expr(value=ast.Constant(value=doc))
    return None


def _ellipsis() -> ast.stmt:
    return ast.Expr(value=ast.Constant(value=Ellipsis))


def _short(node: ast.stmt, text: str) -> bool:
    segment = ast.get_source_segment(text, node) or ""
    return len(segment) <= MAX_CONST_CHARS and "\n" not in segment


def _skeleton_body(body: list[ast.stmt], text: str, *, in_class: bool) -> list[ast.stmt]:
    out: list[ast.stmt] = []
    doc = _docstring_node(body)
    if doc is not None:
        out.append(doc)
        body = body[1:]
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            node.body = _function_body(node.body)
            out.append(node)
        elif isinstance(node, ast.ClassDef):
            node.body = _skeleton_body(node.body, text, in_class=True) or [_ellipsis()]
            out.append(node)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            out.append(node)
        elif isinstance(node, ast.AnnAssign) and in_class and not _short(node, text):
            node.value = ast.Constant(value=Ellipsis) if node.value is not None else None
            out.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and _short(node, text):
            out.append(node)
        elif isinstance(node, (ast.If, ast.Try)) and not in_class:
            imports = [n for n in ast.walk(node) if isinstance(n, (ast.Import, ast.ImportFrom))]
            out.extend(imports)
    return out


def _function_body(body: list[ast.stmt]) -> list[ast.stmt]:
    doc = _docstring_node(body)
    return [doc, _ellipsis()] if doc is not None else [_ellipsis()]


def _python_skeleton(text: str) -> str | None:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    tree.body = _skeleton_body(tree.body, text, in_class=False)
    rendered = ast.unparse(ast.fix_missing_locations(tree))
    return _with_header("#", rendered)


def _line_skeleton(text: str) -> str:
    out = [ln.rstrip() for ln in text.splitlines() if _LINE_DECL_RE.match(ln) or _IMPORT_RE.match(ln)]
    return "\n".join(out)


def _strip_strings(line: str) -> str:
    line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`(?:\\.|[^`\\])*`', '""', line)
    return line.split("//", 1)[0]


def _is_function_decl(code: str) -> bool:
    if _FUNC_RE.match(code) or _ARROW_RE.match(code):
        return True
    match = _METHOD_RE.match(code)
    if not match:
        return False
    head = code.split("(", 1)[0].split()
    return bool(head) and head[-1] not in _CONTROL and head[0] not in _CONTROL and "=" not in code.split("(", 1)[0]


def _brace_skeleton(text: str) -> str:
    """Best-effort skeleton for brace languages: imports, declarations, signatures."""
    out: list[str] = []
    stack: list[str] = []  # "keep" (container body) or "skip" (function / other body)
    in_block_comment = False
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        raw = lines[index].rstrip()
        index += 1
        code = raw
        if in_block_comment:
            if "*/" not in code:
                continue
            code = code.split("*/", 1)[1]
            in_block_comment = False
        code = re.sub(r"/\*.*?\*/", " ", code)
        if "/*" in code:
            in_block_comment = True
            code = code.split("/*", 1)[0]
        code = _strip_strings(code)
        opens, closes = code.count("{"), code.count("}")
        if any(kind == "skip" for kind in stack):
            _apply_braces(stack, opens, closes, "skip")
            continue
        stripped = code.strip()
        if not stripped:
            continue
        if stripped.startswith("}") and stack:
            _apply_braces(stack, opens, closes, "skip")
            out.append(raw[: len(raw) - len(raw.lstrip())] + "}")
            continue
        if _CONTAINER_RE.match(code):
            out.append(raw)
            _apply_braces(stack, opens, closes, "keep")
            continue
        if _is_function_decl(code):
            signature = [raw]
            # Multi-line parameter lists: collect until the body opens or the declaration ends.
            while "{" not in code and ";" not in code and not code.rstrip().endswith("=>") and index < len(lines):
                if code.count("(") <= code.count(")") and "(" in "".join(signature):
                    break
                nxt = lines[index].rstrip()
                index += 1
                signature.append(nxt)
                code += " " + _strip_strings(nxt)
            opens, closes = code.count("{"), code.count("}")
            if opens > closes:
                head = "\n".join(signature)
                cut = head.rfind("{")
                out.append(head[: cut + 1] + " ... }")
                _apply_braces(stack, opens, closes, "skip")
            elif opens and len(signature) == 1:
                out.append(raw[: raw.find("{") + 1] + " ... }")  # one-line body
            else:
                out.extend(signature)
            continue
        if _IMPORT_RE.match(code) or _TYPE_ALIAS_RE.match(code):
            out.append(raw)
            _apply_braces(stack, opens, closes, "skip")
            continue
        if stack and stack[-1] == "keep" and opens == closes and (stripped.endswith((";", ",")) or "(" not in stripped):
            out.append(raw)  # field / property / enum member
            continue
        _apply_braces(stack, opens, closes, "skip")
    return "\n".join(out)


def _apply_braces(stack: list[str], opens: int, closes: int, kind: str) -> None:
    net = opens - closes
    if net > 0:
        stack.extend([kind] * net)
    else:
        for _ in range(-net):
            if stack:
                stack.pop()


# --------------------------------------------------------------------------- workspace


def _safe_rel(rel: str) -> str:
    """Normalize a repo-relative path; reject absolute paths, drives and '..'."""
    if not isinstance(rel, str) or not rel.strip() or "\0" in rel:
        raise ValueError(f"invalid path: {rel!r}")
    norm = rel.replace("\\", "/")
    if PurePosixPath(norm).is_absolute() or PureWindowsPath(rel).is_absolute() or PureWindowsPath(rel).drive:
        raise ValueError(f"absolute path not allowed: {rel!r}")
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError(f"path traversal not allowed: {rel!r}")
    return "/".join(parts)


def _inside(root: Path, rel: str) -> Path:
    """Resolved path of rel under root; raises if it (or a symlink on the way) escapes root."""
    base = root.resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"path escapes root: {rel!r}")
    return target


def _ignored(rel: str) -> bool:
    parts = rel.split("/")
    return rel == MANIFEST_NAME or any(part in IGNORED_DIRS for part in parts)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_stub_workspace(src_root: Path, dest: Path, full_files: list[str], stub_files: list[str]) -> dict:
    """Copy full_files byte-exact and skeletons of stub_files into dest; write and return the manifest.

    Manifest keys: full (copied paths), stub (skeleton paths), hashes (sha256 of each
    copied full file), stub_hashes (sha256 of each written skeleton). Files missing
    in src_root are skipped (a worker creating them shows up as a new file).
    """
    dest.mkdir(parents=True, exist_ok=True)
    full = sorted({_safe_rel(rel) for rel in full_files})
    stubs = sorted({_safe_rel(rel) for rel in stub_files} - set(full))
    manifest: dict = {"full": [], "stub": [], "hashes": {}, "stub_hashes": {}}
    for rel in full + stubs:
        if _ignored(rel):
            raise ValueError(f"protected path not allowed: {rel!r}")
        source = _inside(src_root, rel)
        if not source.is_file():
            continue
        data = source.read_bytes()
        out = _inside(dest, rel)
        out.parent.mkdir(parents=True, exist_ok=True)
        if rel in full:
            out.write_bytes(data)
            manifest["full"].append(rel)
            manifest["hashes"][rel] = _sha(data)
        else:
            stub = skeleton(Path(rel), data.decode("utf-8", errors="replace")).encode("utf-8")
            out.write_bytes(stub)
            manifest["stub"].append(rel)
            manifest["stub_hashes"][rel] = _sha(stub)
    (dest / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return manifest


def collect_changes(dest: Path, manifest: dict) -> tuple[dict[str, bytes | None], list[str]]:
    """Diff the workspace against the manifest.

    Returns ({rel: new bytes, or None if deleted} for changed/deleted full files and
    files the worker created, [stub files the worker modified or deleted]). Stub
    edits are never part of the changes. Symlinks created in the workspace are ignored.
    """
    full = set(manifest.get("full", []))
    stubs = set(manifest.get("stub", []))
    hashes: dict[str, str] = manifest.get("hashes", {})
    stub_hashes: dict[str, str] = manifest.get("stub_hashes", {})
    changes: dict[str, bytes | None] = {}
    touched_stubs: set[str] = set()
    seen: set[str] = set()
    base = dest.resolve()
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS and not os.path.islink(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            absolute = Path(dirpath) / name
            rel = absolute.relative_to(base).as_posix()
            if _ignored(rel) or absolute.is_symlink():
                continue
            seen.add(rel)
            data = absolute.read_bytes()
            if rel in stubs:
                if stub_hashes.get(rel) != _sha(data):
                    touched_stubs.add(rel)
            elif rel in full:
                if hashes.get(rel) != _sha(data):
                    changes[rel] = data
            else:
                changes[rel] = data
    for rel in full - seen:
        changes[rel] = None
    touched_stubs.update(stubs - seen)
    return dict(sorted(changes.items())), sorted(touched_stubs)


def apply_changes(target_root: Path, changes: dict[str, bytes | None]) -> list[str]:
    """Write/delete changes into the real worktree. All paths are validated before anything is written.

    Rejects absolute paths, '..', protected dirs (.git/, .vocr/) and symlink escapes.
    Returns the applied repo-relative paths.
    """
    planned: list[tuple[str, Path, bytes | None]] = []
    for rel, data in changes.items():
        clean = _safe_rel(rel)
        if _ignored(clean):
            raise ValueError(f"protected path not allowed: {rel!r}")
        planned.append((clean, _inside(target_root, clean), data))
    applied: list[str] = []
    for rel, target, data in planned:
        if data is None:
            if target.is_file():
                target.unlink()
            applied.append(rel)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".vocr-tmp")
        tmp.write_bytes(data)
        tmp.replace(target)
        applied.append(rel)
    return applied
