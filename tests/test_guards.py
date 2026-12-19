from __future__ import annotations

import itertools

from vocr import guards

import pytest

from vocr.guards import (
    claims_overlap,
    glob_match,
    normalize_scope,
    path_in_scope,
    plan_waves,
    ready_tasks,
    scan_secrets,
    scan_with_gitleaks,
    scope_violations,
)
from vocr.models import Task, TaskStatus


def make_task(task_id: str, scope: list[str], deps: list[str] | None = None, status=TaskStatus.planned) -> Task:
    return Task(id=task_id, vision_id="V-1", title=task_id, scope=scope, depends_on=deps or [], status=status)


# ------------------------------------------------------------------ normalize_scope


@pytest.mark.parametrize("item", ["repo", "Repository", "alles", "ALL", "whole repo", "gesamtes Repo", "*", "**"])
def test_normalize_whole_repo(item):
    assert normalize_scope([item]) == ["**"]


def test_normalize_paths():
    assert normalize_scope(["`src/app/`"]) == ["src/app", "src/app/**"]
    assert normalize_scope(["./src\\app"]) == ["src/app", "src/app/**"]
    assert normalize_scope(["'/README.md'"]) == ["README.md"]
    assert normalize_scope(["src/**/*.py"]) == ["src/**/*.py"]
    assert normalize_scope(["Makefile"]) == ["Makefile", "Makefile/**"]
    assert normalize_scope([".github"]) == [".github", ".github/**"]
    assert normalize_scope(["  tests/test_a.py  "]) == ["tests/test_a.py"]


def test_normalize_rejects_and_dedupes():
    assert normalize_scope(["bitte nur das backend anfassen"]) == []
    assert normalize_scope(["C:/Users/x/a.py", "~/a.py", "//server/share", "../other", "src/../../x"]) == []
    assert normalize_scope(["", "  ", "``"]) == []
    assert normalize_scope(["src/", "src", "src/**"]) == ["src", "src/**"]


def test_normalize_splits_comma_lists():
    assert normalize_scope(["src/a.py, tests/"]) == ["src/a.py", "tests", "tests/**"]


# ------------------------------------------------------------------ glob_match


@pytest.mark.parametrize(
    "path,pattern,expected",
    [
        ("anything/at/all.txt", "**", True),
        ("a.txt", "**", True),
        ("src/a.py", "src/**", True),
        ("src/a/b/c.py", "src/**", True),
        ("src", "src/**", True),  # documented: dir/** also matches dir itself
        ("srcx/a.py", "src/**", False),
        ("a.py", "*.py", True),
        ("src/a.py", "*.py", False),  # * does not cross /
        ("src/a.py", "**/*.py", True),
        ("a.py", "**/*.py", True),  # ** matches zero segments
        ("src/x/y/a.py", "src/**/a.py", True),
        ("src/a.py", "src/**/a.py", True),
        ("src/a.pyc", "src/*.py", False),
        ("src/ab.py", "src/a?.py", True),
        ("src/a/b.py", "src/a?b.py", False),  # ? does not cross /
        ("src/a1.py", "src/a[0-9].py", True),
        ("src/ax.py", "src/a[0-9].py", False),
        ("src/ax.py", "src/a[!0-9].py", True),
        ("src/a[.py", "src/a[.py", True),  # unterminated class is literal
        ("src/a+b.py", "src/a+b.py", True),  # regex chars are escaped
        ("src\\win\\a.py", "src/**", True),
        ("./src/a.py", "src/*.py", True),
        ("a/b/c/d", "a/**/**/d", True),
        ("x/a.py", "**/a.py", True),
        ("README.md", "README.md", True),
        ("docs/README.md", "README.md", False),
    ],
)
def test_glob_match(path, pattern, expected):
    assert glob_match(path, pattern) is expected


def test_path_in_scope():
    assert path_in_scope("src/a.py", ["docs/**", "src/*.py"])
    assert not path_in_scope("lib/a.py", ["docs/**", "src/*.py"])
    assert not path_in_scope("src/a.py", [])


# ------------------------------------------------------------------ scope_violations


def test_scope_violations_in_and_out_of_scope():
    issues = scope_violations(["src/a.py", "lib/b.py"], ["src/**"])
    assert len(issues) == 1 and issues[0].startswith("lib/b.py: ausserhalb des Scopes")


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        ".vocr/VOCR_TASK.json",
        ".venv/lib/x.py",
        "venv/x.py",
        "node_modules/a/index.js",
        "web/node_modules/a.js",
        ".env",
        ".env.local",
        "config/.env.production",
        "certs/server.pem",
        "keys/app.key",
        "id_rsa",
        "id_rsa.pub",
        "store.pfx",
        "store.p12",
        "credentials.json",
        "credentials-prod.json",
    ],
)
def test_scope_violations_denylist_even_with_whole_repo(path):
    issues = scope_violations([path], ["**"])
    assert len(issues) == 1 and "gesperrter Pfad" in issues[0]


def test_env_example_allowed_only_if_in_scope():
    assert scope_violations([".env.example"], ["**"]) == []
    assert "ausserhalb" in scope_violations([".env.example"], ["src/**"])[0]


def test_scope_violations_ignores_bytecode():
    assert scope_violations(["src/__pycache__/a.cpython-311.pyc", "x.pyc"], ["docs/**"]) == []


def test_scope_violations_empty_scope():
    issues = scope_violations(["src/a.py", "b.py"], [])
    assert len(issues) == 2 and all("Task hat keinen gueltigen Scope" in i for i in issues)


# ------------------------------------------------------------------ claims_overlap


@pytest.mark.parametrize(
    "a,b,expected",
    [
        (["src/**"], ["tests/**"], False),
        (["src/**"], ["src/app/**"], True),
        (["src/app/a.py"], ["src/**"], True),
        (["src/a.py"], ["src/b.py"], False),
        (["**"], ["docs/**"], True),
        (["**/*.py"], ["docs/**"], True),  # conservative
        (["src/*.py"], ["src/*.md"], True),  # same root -> conservative
        (["srcx/**"], ["src/**"], False),
        # legacy bug: "*.md" must not collide with every directory root
        (["*.md"], ["src/**"], False),
        (["*.md"], ["docs/**", "docs"], False),
        (["*.md"], ["README.md"], True),
        (["*.md"], ["README.txt"], False),
        (["*.md"], ["*.md"], True),
        (["*.md"], ["*.py"], False),
        (["*.md"], ["README*"], True),
        (["*.md"], ["**"], True),
        (["*.md"], ["**/*.md"], True),
        (["*"], ["src/**"], True),  # "*" matches top-level dir name "src"
        ([], ["src/**"], True),  # unknown scope -> serialize
    ],
)
def test_claims_overlap(a, b, expected):
    assert claims_overlap(a, b) is expected
    assert claims_overlap(b, a) is expected


def test_claims_overlap_repo_files():
    # roots differ only by glob; concrete shared file proves overlap
    assert claims_overlap(["src/a.py"], ["src/a.py"], repo_files=["src/a.py"])
    assert not claims_overlap(["src/**"], ["tests/**"], repo_files=["src/a.py", "tests/b.py"])


# ------------------------------------------------------------------ plan_waves / ready_tasks


def _assert_ready_sets_disjoint(tasks: list[Task]) -> None:
    """Simulate promoting ready tasks one wave at a time."""
    rounds = 0
    while any(t.status == TaskStatus.planned for t in tasks):
        ready = ready_tasks(tasks)
        assert ready, "deadlock"
        for x, y in itertools.combinations(ready, 2):
            assert not claims_overlap(x.scope, y.scope), (x.id, y.id)
        for t in ready:
            t.status = TaskStatus.promoted
        rounds += 1
        assert rounds < 50


def test_plan_waves_serializes_overlaps():
    tasks = [
        make_task("T1", ["src/**"]),
        make_task("T2", ["tests/**"]),
        make_task("T3", ["src/app/**"]),
        make_task("T4", ["docs/**"]),
        make_task("T5", ["**"]),
        make_task("T6", ["*.md"]),
    ]
    plan_waves(tasks)
    deps = {t.id: t.depends_on for t in tasks}
    assert deps["T1"] == [] and deps["T2"] == [] and deps["T4"] == []
    assert deps["T3"] == ["T1"]
    assert deps["T5"] == ["T1", "T2", "T3", "T4"]
    assert deps["T6"] == ["T5"]
    assert [t.id for t in ready_tasks(tasks)] == ["T1", "T2", "T4"]
    _assert_ready_sets_disjoint(tasks)


def test_plan_waves_keeps_existing_deps_and_is_deterministic():
    def build():
        return [
            make_task("T1", ["a/**"]),
            make_task("T2", ["b/**"], deps=["T1"]),
            make_task("T3", ["a/x.py"]),
            make_task("T4", ["b/y.py", "a/z.py"]),
        ]

    first, second = build(), build()
    plan_waves(first)
    plan_waves(second)
    assert [t.depends_on for t in first] == [t.depends_on for t in second]
    assert first[1].depends_on == ["T1"]
    assert first[2].depends_on == ["T1"]
    assert first[3].depends_on == ["T1", "T2"]  # T3 (a/x.py) does not overlap a/z.py
    _assert_ready_sets_disjoint(first)


def test_plan_waves_ignores_finished_tasks():
    tasks = [
        make_task("T1", ["src/**"], status=TaskStatus.promoted),
        make_task("T2", ["src/**"], status=TaskStatus.aborted),
        make_task("T3", ["src/a.py"]),
    ]
    plan_waves(tasks)
    assert tasks[2].depends_on == []


def test_plan_waves_random_scopes_disjoint():
    import random

    pool = ["src/**", "src/a/**", "src/a/x.py", "tests/**", "docs/**", "*.md", "README.md", "**/*.py", "lib/b.py"]
    rng = random.Random(7)
    for _ in range(30):
        tasks = [make_task(f"T{i}", rng.sample(pool, rng.randint(1, 2))) for i in range(1, 8)]
        plan_waves(tasks)
        _assert_ready_sets_disjoint(tasks)


def test_ready_tasks():
    tasks = [
        make_task("T1", ["a"], status=TaskStatus.promoted),
        make_task("T2", ["b"], deps=["T1"]),
        make_task("T3", ["c"], deps=["T2"]),
        make_task("T4", ["d"], deps=["T9"]),  # unknown dep -> never ready
        make_task("T5", ["e"], status=TaskStatus.running),
        make_task("T6", ["f"], deps=["T1"], status=TaskStatus.accepted),
    ]
    assert [t.id for t in ready_tasks(tasks)] == ["T2"]


# ------------------------------------------------------------------ scan_secrets

OPENAI = "sk-" + "a1B2c3D4e5F6g7H8i9J0kLmN"
ANTHROPIC = "sk-ant-" + "api03-a1B2c3D4e5F6g7H8i9J0"
GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0kLmNoPqRsTuV"
AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def diff(path: str, added: list[str], start: int = 1, context_before: list[str] | None = None) -> str:
    ctx = context_before or []
    body = [f" {line}" for line in ctx] + [f"+{line}" for line in added]
    return "\n".join(
        [
            f"diff --git a/{path} b/{path}",
            "index 000..111 100644",
            f"--- a/{path}",
            f"+++ b/{path}",
            f"@@ -{start},{len(ctx)} +{start},{len(ctx) + len(added)} @@",
            *body,
        ]
    )


@pytest.mark.parametrize(
    "line,rule",
    [
        (f'KEY = "{OPENAI}"', "openai_api_key"),
        (f"client = Anthropic(api_key='{ANTHROPIC}')", "anthropic_api_key"),
        (f"token: {GITHUB}", "github_token"),
        (f"aws = {AWS}", "aws_access_key"),
        ("-----BEGIN RSA PRIVATE KEY-----", "private_key"),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "private_key"),
        ("slack = 'xoxb-" + "1234567890-abcdefghij'", "slack_token"),
        ('password = "hunter2hunter2"', "generic_secret"),
        ("API_KEY=9f8e7d6c5b4a3210", "generic_secret"),
        ('"client_secret": "Zq81mPx0Lw92"', "generic_secret"),
    ],
)
def test_scan_secrets_positive(line, rule):
    issues = scan_secrets(diff("src/a.py", [line]))
    assert issues == [f"Moegliches Secret ({rule}) in src/a.py:1"]


def test_scan_secrets_never_contains_value():
    issues = scan_secrets(diff("src/a.py", [f'KEY = "{OPENAI}"', 'password = "hunter2hunter2"']))
    joined = "\n".join(issues)
    assert OPENAI not in joined and "hunter2" not in joined


@pytest.mark.parametrize(
    "line",
    [
        'api_key = os.getenv("OPENAI_API_KEY")',
        "token = os.environ['GITHUB_TOKEN']",
        'password = "<your-password>"',
        "API_KEY=your_api_key_here",
        "SECRET=xxxxxxxxxxxx",
        "password: changeme123",
        "token = ${GITHUB_TOKEN}",
        'api_key = "example-key-123"',
        "password = ''",
        "token = self.settings.token",
        "password: Optional[str] = None",
        "token = token_value",
        "def get_api_key(self) -> str:",
        "max_tokens = 4096",
        "sk-short",
    ],
)
def test_scan_secrets_negative(line):
    assert scan_secrets(diff("src/a.py", [line])) == []


def test_scan_secrets_only_added_lines_and_line_numbers():
    text = "\n".join(
        [
            "diff --git a/app.py b/app.py",
            "--- a/app.py",
            "+++ b/app.py",
            "@@ -10,4 +10,5 @@ def f():",
            " context = 1",
            f'-old = "{OPENAI}"',
            "+new = 2",
            " more = 3",
            f'+leak = "{OPENAI}"',
            " tail = 4",
            "\\ No newline at end of file",
            "diff --git a/b.env b/b.env",
            "new file mode 100644",
            "--- /dev/null",
            "+++ b/b.env",
            "@@ -0,0 +1,2 @@",
            "+A=1",
            f"+{AWS}",
            "diff --git a/gone.py b/gone.py",
            "--- a/gone.py",
            "+++ /dev/null",
            "@@ -1 +0,0 @@",
            f"-{GITHUB}",
        ]
    )
    assert scan_secrets(text) == [
        "Moegliches Secret (openai_api_key) in app.py:13",
        "Moegliches Secret (aws_access_key) in b.env:2",
    ]


def test_scan_secrets_added_line_looking_like_header():
    # an added line whose content starts with "++ " must not be treated as a file header
    text = "\n".join(["--- a/x.py", "+++ b/x.py", "@@ -1,0 +1,2 @@", "+++ b/evil.py", f"+k = '{OPENAI}'"])
    assert scan_secrets(text) == ["Moegliches Secret (openai_api_key) in x.py:2"]


def test_scan_secrets_empty():
    assert scan_secrets("") == []


def test_gitleaks_missing(monkeypatch, tmp_path):
    monkeypatch.setattr("vocr.guards.which", lambda name: None)
    assert scan_with_gitleaks(tmp_path) is None


def test_gitleaks_invocation_and_findings(monkeypatch, tmp_path):
    import json
    import subprocess
    from pathlib import Path

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        report_idx = cmd.index("--report-path") + 1
        Path(cmd[report_idx]).write_text(
            json.dumps([{"RuleID": "generic-api-key", "File": "src/a.py", "StartLine": 4}]),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 1, "", "")

    monkeypatch.setattr("vocr.guards.which", lambda name: "gitleaks")
    monkeypatch.setattr("vocr.guards.subprocess.run", fake_run)
    issues = scan_with_gitleaks(tmp_path, "abc..def")
    assert issues == ["Moegliches Secret (gitleaks:generic-api-key) in src/a.py:4"]
    assert "--log-opts=abc..def" in captured["cmd"]
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    assert captured["kwargs"]["encoding"] == "utf-8"
    assert captured["kwargs"]["errors"] == "replace"
    assert "ungueltige" in scan_with_gitleaks(tmp_path, "-evil")[0]


def test_secret_in_test_file_gets_fixture_hint() -> None:
    token = "xoxb-" + "1234567890-abcdefghij"
    diff = f"diff --git a/tests/test_x.py b/tests/test_x.py\n+++ b/tests/test_x.py\n@@ -0,0 +1 @@\n+t = '{token}'\n"
    issues = guards.scan_secrets(diff)
    assert issues is not None
    assert any("zur Laufzeit zusammensetzen" in i for i in issues)
    src = diff.replace("tests/test_x.py", "src/app.py")
    assert not any("zur Laufzeit" in i for i in guards.scan_secrets(src))
