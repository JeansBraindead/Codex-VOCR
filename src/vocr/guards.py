"""Deterministic safety gates: scope globs, claims/waves, secret scan.

Glob semantics (used everywhere in VOCR):
- paths and globs are repo-relative POSIX strings;
- `**` as a whole segment matches zero or more segments, so `dir/**` matches
  `dir/a`, `dir/a/b` and also `dir` itself; `**` alone matches everything;
- `*`, `?` and `[...]` never match `/`.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from shutil import which

from vocr.models import Task, TaskStatus

_WHOLE_REPO = {"repo", "repository", "alles", "all", "whole repo", "gesamtes repo", "*", "**"}
_GLOB_CHARS = set("*?[")

# ----------------------------------------------------------------- scope


def normalize_scope(items: list[str]) -> list[str]:
    """Turn user/planner scope items into repo-relative POSIX globs (dropping junk)."""
    result: list[str] = []
    for raw in items:
        for part in re.split(r"[,;\n]", raw):
            for glob in _normalize_item(part):
                if glob not in result:
                    result.append(glob)
    return result


def _normalize_item(raw: str) -> list[str]:
    item = raw.strip().strip("`'\"").strip().rstrip(".:").replace("\\", "/")
    if not item:
        return []
    if item.lower() in _WHOLE_REPO:
        return ["**"]
    if item.startswith(("//", "~")) or re.match(r"^[A-Za-z]:", item):
        return []  # absolute / UNC / home paths
    if " " in item and "/" not in item and "." not in item:
        return []  # prose, not a path
    while item.startswith("./"):
        item = item[2:]
    item = item.lstrip("/")
    if not item or ".." in item.split("/"):
        return []
    if _GLOB_CHARS & set(item):
        return [item]
    is_dir = item.endswith("/")
    item = item.rstrip("/")
    last = item.rsplit("/", 1)[-1]
    has_suffix = "." in last.lstrip(".")
    if is_dir or not has_suffix:
        return [item, f"{item}/**"]
    return [item]


@lru_cache(maxsize=1024)
def _glob_regex(pattern: str) -> re.Pattern[str]:
    segments = pattern.split("/")
    out = ""
    pending_sep = False  # a previous `**/` already supplied the separator
    for index, seg in enumerate(segments):
        last = index == len(segments) - 1
        sep = "" if index == 0 or pending_sep else "/"
        if seg == "**":
            if last:
                out += ".*" if not sep else "(?:/.*)?"
            else:
                out += sep + "(?:.*/)?"
                pending_sep = True
            continue
        out += sep + _segment_regex(seg)
        pending_sep = False
    return re.compile(out + r"\Z", re.DOTALL)


def _segment_regex(seg: str) -> str:
    out, i = "", 0
    while i < len(seg):
        char = seg[i]
        if char == "*":
            out += "[^/]*"
        elif char == "?":
            out += "[^/]"
        elif char == "[":
            end = seg.find("]", i + 2 if seg[i + 1 : i + 2] in ("!", "^") else i + 1)
            if end < 0:
                out += re.escape(char)
            else:
                body = seg[i + 1 : end]
                negate = body[:1] in ("!", "^")
                body = body[1:] if negate else body
                body = body.replace("\\", "\\\\").replace("^", "\\^")
                out += f"(?!/)[{'^' if negate else ''}{body}]"
                i = end
        else:
            out += re.escape(char)
        i += 1
    return out


def _clean_path(path: str) -> str:
    path = path.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def glob_match(path: str, pattern: str) -> bool:
    return _glob_regex(_clean_path(pattern)).match(_clean_path(path)) is not None


def path_in_scope(path: str, globs: list[str]) -> bool:
    return any(glob_match(path, glob) for glob in globs)


_DENIED_DIRS = {".git", ".vocr", ".venv", "venv", "node_modules"}
_SECRET_FILES = ["*.pem", "*.key", "id_rsa*", "*.pfx", "*.p12", "credentials*.json"]
_ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}


def _denied_reason(path: str) -> str | None:
    parts = path.split("/")
    for part in parts:
        if part in _DENIED_DIRS:
            return f"geschuetzter Ordner {part}/"
    name = parts[-1].lower()
    if name not in _ENV_TEMPLATES and (name == ".env" or name.startswith(".env.")):
        return "Secret-Datei (.env)"
    if any(glob_match(name, pattern) for pattern in _SECRET_FILES):
        return "moegliche Secret-Datei"
    return None


def scope_violations(changed_files: list[str], globs: list[str]) -> list[str]:
    """German issue strings for changed files outside scope or on the denylist."""
    issues: list[str] = []
    for raw in changed_files:
        path = _clean_path(raw)
        if not path or "__pycache__" in path.split("/") or path.endswith(".pyc"):
            continue
        reason = _denied_reason(path)
        if reason:
            issues.append(f"{path}: gesperrter Pfad ({reason})")
        elif not globs:
            issues.append(f"{path}: Task hat keinen gueltigen Scope")
        elif not path_in_scope(path, globs):
            issues.append(f"{path}: ausserhalb des Scopes ({', '.join(globs)})")
    return issues


# ----------------------------------------------------------------- claims / waves


def _static_root(glob: str) -> str:
    """Longest wildcard-free directory prefix ('.' for top-level wildcards)."""
    positions = [glob.find(c) for c in _GLOB_CHARS if c in glob]
    if not positions:
        return glob.rstrip("/") or "."
    prefix = glob[: min(positions)]
    return prefix.rsplit("/", 1)[0] if "/" in prefix else "."


def _top_level_only(glob: str) -> bool:
    """Single-segment wildcard glob like '*.md': matches only top-level entries."""
    return "/" not in glob and "**" not in glob and bool(_GLOB_CHARS & set(glob))


def _globs_overlap(a: str, b: str) -> bool:
    a, b = _clean_path(a), _clean_path(b)
    for top, other in ((a, b), (b, a)):
        if _top_level_only(top):
            if _top_level_only(other):
                ext_a, ext_b = re.fullmatch(r"\*(\.\w+)", top), re.fullmatch(r"\*(\.\w+)", other)
                return not (ext_a and ext_b and ext_a.group(1).lower() != ext_b.group(1).lower())
            root = _static_root(other)
            if root == ".":
                return True  # e.g. "**/*.py": too hard to decide -> conservative
            # every path `other` matches is `root` or lies below it
            return "/" not in root and glob_match(root, top)
    ra, rb = _static_root(a), _static_root(b)
    if "." in (ra, rb):
        return True
    return ra == rb or ra.startswith(rb + "/") or rb.startswith(ra + "/")


def claims_overlap(a: list[str], b: list[str], repo_files: list[str] | None = None) -> bool:
    """Conservative: True when two scopes could touch the same file."""
    if not a or not b:
        return True  # unknown scope -> serialize
    for path in repo_files or []:
        if path_in_scope(path, a) and path_in_scope(path, b):
            return True
    return any(_globs_overlap(x, y) for x in a for y in b)


def plan_waves(tasks: list[Task], repo_files: list[str] | None = None) -> None:
    """Add depends_on edges so overlapping tasks never become ready together.

    Earlier tasks that are already promoted or aborted are ignored (they hold
    no claim, and depending on an aborted task would block forever).
    """
    by_id = {task.id: task for task in tasks}

    def ancestors(task: Task) -> set[str]:
        seen: set[str] = set()
        stack = list(task.depends_on)
        while stack:
            dep = stack.pop()
            if dep in seen:
                continue
            seen.add(dep)
            if dep in by_id:
                stack.extend(by_id[dep].depends_on)
        return seen

    for index, task in enumerate(tasks):
        for earlier in tasks[:index]:
            if earlier.status in (TaskStatus.promoted, TaskStatus.aborted):
                continue
            if earlier.id in ancestors(task):
                continue
            if claims_overlap(task.scope, earlier.scope, repo_files):
                task.depends_on.append(earlier.id)


def ready_tasks(tasks: list[Task]) -> list[Task]:
    status = {task.id: task.status for task in tasks}
    return [
        task
        for task in tasks
        if task.status == TaskStatus.planned
        and all(status.get(dep) == TaskStatus.promoted for dep in task.depends_on)
    ]


# ----------------------------------------------------------------- secrets

_SECRET_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("anthropic_api_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
]
_ASSIGN_RE = re.compile(
    r"(?i)(?:api[_-]?key|token|secret|password|passwd|credential)s?\b['\"]?\s*[:=]\s*(['\"]?)([^'\"\s,;]{8,})"
)
_PLACEHOLDER_RE = re.compile(
    r"(?i)^(?:<.*>|\$\{.*\}|\{\{.*\}\}|\$[A-Z_]+|%\w+%|your[_-].*)$|xxx|changeme|example|placeholder|dummy|redacted|\*\*\*"
)
_HUNK_RE = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _generic_secret(line: str) -> bool:
    for match in _ASSIGN_RE.finditer(line):
        quote, value = match.group(1), match.group(2)
        if _PLACEHOLDER_RE.search(value):
            continue
        if not quote and (re.search(r"[().\[\]{}]", value) or re.fullmatch(r"[a-z_]+", value)):
            continue  # code expression (os.getenv(...), self.token, Optional[str], token_value)
        return True
    return False


FIXTURE_HINT = (
    " (Test-Fixture? Das Literal nie ausschreiben, sondern zur Laufzeit zusammensetzen,"
    " z. B. 'xoxb-' + 'x' * 24 - der Scan bleibt aktiv.)"
)


def _is_test_path(path: str) -> bool:
    parts = path.replace("\\", "/").lower().split("/")
    name = parts[-1]
    return any(p in {"test", "tests", "spec", "__tests__"} for p in parts[:-1]) or name.startswith("test_") or ".test." in name or name.endswith("_test.py")


def _line_rule(line: str) -> str | None:
    for rule, pattern in _SECRET_RULES:
        if pattern.search(line):
            return rule
    return "generic_secret" if _generic_secret(line) else None


def scan_secrets(diff_text: str) -> list[str]:
    """Scan ADDED lines of a unified diff. Never returns the secret value."""
    issues: list[str] = []
    path: str | None = None
    new_line = old_left = new_left = 0
    for raw in diff_text.splitlines():
        if old_left <= 0 and new_left <= 0:  # outside a hunk: headers only
            if raw.startswith("+++ "):
                target = raw[4:].strip().split("\t")[0]
                path = None if target == "/dev/null" else re.sub(r"^b/", "", target)
            elif hunk := _HUNK_RE.match(raw):
                old_left = int(hunk.group(1) or 1)
                new_line = int(hunk.group(2))
                new_left = int(hunk.group(3) or 1)
            continue
        if raw.startswith("\\"):
            continue  # "\ No newline at end of file"
        if raw.startswith("+"):
            rule = _line_rule(raw[1:])
            if rule:
                issue = f"Moegliches Secret ({rule}) in {path or '?'}:{new_line}"
                if path and _is_test_path(path):
                    issue += FIXTURE_HINT
                issues.append(issue)
            new_line += 1
            new_left -= 1
        elif raw.startswith("-"):
            old_left -= 1
        else:
            new_line += 1
            new_left -= 1
            old_left -= 1
    return issues


def scan_with_gitleaks(repo_dir: Path, log_opts: str | None = None) -> list[str] | None:
    """Optional gitleaks scan. None if gitleaks is not installed.

    Without `log_opts` the working tree is scanned (`--no-git`); pass e.g.
    `"base..HEAD"` to scan only the task commits.
    """
    exe = which("gitleaks")
    if exe is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [exe, "detect", "--no-banner", "--redact", "--exit-code", "1", "--source", str(repo_dir),
               "--report-format", "json", "--report-path", str(report)]
        if log_opts:
            if log_opts.startswith("-"):
                return ["gitleaks: ungueltige log_opts"]
            cmd.append(f"--log-opts={log_opts}")
        else:
            cmd.append("--no-git")
        try:
            result = subprocess.run(
                cmd,
                cwd=repo_dir,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ["gitleaks: Zeitlimit (120s) ueberschritten, bitte manuell pruefen"]
        except OSError as exc:
            return [f"gitleaks konnte nicht gestartet werden ({type(exc).__name__})"]
        if result.returncode == 0:
            return []
        try:
            findings = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [f"gitleaks fehlgeschlagen (Exit-Code {result.returncode}), bitte manuell pruefen"]
    if not isinstance(findings, list):
        return [f"gitleaks lieferte unerwartetes JSON-Format (Exit-Code {result.returncode}), bitte manuell pruefen"]
    issues = [
        f"Moegliches Secret (gitleaks:{item.get('RuleID', '?')}) in {item.get('File', '?')}:{item.get('StartLine', '?')}"
        for item in findings if isinstance(item, dict)
    ]
    return issues or [f"gitleaks fehlgeschlagen (Exit-Code {result.returncode}), bitte manuell pruefen"]
