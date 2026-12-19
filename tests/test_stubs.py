from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from vocr.stubs import MANIFEST_NAME, apply_changes, build_stub_workspace, collect_changes, skeleton

PY_SOURCE = '''"""Payment service module."""

from __future__ import annotations

import functools
from dataclasses import dataclass

TIMEOUT = 30
BIG = {"a": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35]}

try:
    import ujson as json_impl
except ImportError:
    import json as json_impl


@dataclass(frozen=True)
class Payment:
    """A payment."""

    amount: int
    currency: str = "EUR"

    class Meta:
        ordering = "amount"

        def describe(self) -> str:
            return "meta"

    @property
    def cents(self) -> int:
        return self.amount * 100


@functools.lru_cache(maxsize=None)
async def charge(payment: Payment, *, retries: int = 3) -> dict[str, int]:
    """Charge a payment.

    Retries on failure.
    """
    for _ in range(retries):
        secret_body_marker = 1
    return {"ok": secret_body_marker}


def _helper(x):
    def inner():
        return x
    return inner()


if __name__ == "__main__":
    charge(Payment(1))
'''

TS_SOURCE = '''import { Db } from "./db";

export interface User {
  id: string;
  name?: string;
}

export class UserRepo {
  constructor(private db: Db) {
    this.db.connect();
  }

  async find(id: string): Promise<User | null> {
    const secretBodyMarker = await this.db.get(id);
    return secretBodyMarker;
  }
}

export function makeRepo(db: Db): UserRepo {
  return new UserRepo(db);
}
'''


def test_python_skeleton_is_valid_and_bodyless() -> None:
    out = skeleton(Path("pay.py"), PY_SOURCE)
    assert out.startswith("# VOCR skeleton: bodies omitted\n")
    tree = ast.parse(out)
    assert ast.get_docstring(tree) == "Payment service module."
    assert "secret_body_marker" not in out and "return inner()" not in out
    assert "@dataclass(frozen=True)" in out
    assert "@functools.lru_cache(maxsize=None)" in out
    assert "async def charge(payment: Payment, *, retries: int=3) -> dict[str, int]:" in out
    assert "Retries on failure." in out
    assert "TIMEOUT = 30" in out and "BIG =" not in out
    assert "import ujson as json_impl" in out
    assert "class Meta:" in out and "def describe(self) -> str:" in out
    assert "def cents(self) -> int:" in out and "@property" in out
    assert "amount: int" in out and "currency: str = 'EUR'" in out
    assert "__main__" not in out
    meta = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "Meta")
    assert any(isinstance(n, ast.FunctionDef) and n.name == "describe" for n in meta.body)


def test_python_skeleton_falls_back_on_syntax_error() -> None:
    out = skeleton(Path("broken.py"), "import os\ndef ok(:\n    pass\nclass A:\n")
    assert out.startswith("# VOCR skeleton")
    assert "import os" in out and "class A:" in out


def test_ts_skeleton() -> None:
    out = skeleton(Path("repo.ts"), TS_SOURCE)
    assert out.startswith("// VOCR skeleton: bodies omitted\n")
    assert 'import { Db } from "./db";' in out
    assert "export interface User {" in out and "  id: string;" in out
    assert "export class UserRepo {" in out
    assert "  constructor(private db: Db) { ... }" in out
    assert "  async find(id: string): Promise<User | null> { ... }" in out
    assert "export function makeRepo(db: Db): UserRepo { ... }" in out
    assert "secretBodyMarker" not in out and "connect" not in out


def test_unknown_file_head() -> None:
    text = "\n".join(f"line {i}" for i in range(100))
    out = skeleton(Path("notes.md"), text)
    assert "line 39" in out and "line 40" not in out and "60 more lines omitted" in out
    assert skeleton(Path("short.md"), "a\nb\n") == "a\nb\n"


def _src(tmp_path: Path) -> Path:
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "edit.py").write_bytes(b"def edit():\r\n    return 1\r\n")
    (src / "pkg" / "gone.py").write_bytes(b"x = 1\n")
    (src / "pkg" / "same.py").write_bytes(b"y = 2\n")
    (src / "pkg" / "dep.py").write_text(PY_SOURCE, encoding="utf-8")
    (src / "web").mkdir()
    (src / "web" / "repo.ts").write_text(TS_SOURCE, encoding="utf-8")
    return src


def test_workspace_roundtrip(tmp_path: Path) -> None:
    src = _src(tmp_path)
    dest = tmp_path / "ws"
    manifest = build_stub_workspace(
        src, dest, ["pkg/edit.py", "pkg/gone.py", "pkg/same.py", "pkg/new_missing.py"], ["pkg/dep.py", "web/repo.ts", "pkg/same.py"]
    )
    assert manifest["full"] == ["pkg/edit.py", "pkg/gone.py", "pkg/same.py"]
    assert manifest["stub"] == ["pkg/dep.py", "web/repo.ts"]
    assert set(manifest["hashes"]) == set(manifest["full"])
    assert json.loads((dest / MANIFEST_NAME).read_text(encoding="utf-8"))["full"] == manifest["full"]
    assert (dest / "pkg/edit.py").read_bytes() == b"def edit():\r\n    return 1\r\n"  # byte exact
    assert "secret_body_marker" not in (dest / "pkg/dep.py").read_text(encoding="utf-8")

    # worker edits
    (dest / "pkg/edit.py").write_bytes(b"def edit():\r\n    return 2\r\n")
    (dest / "pkg/gone.py").unlink()
    (dest / "pkg/brand_new.py").write_bytes(b"z = 3\n")
    (dest / "pkg/dep.py").write_text("hacked = True\n", encoding="utf-8")
    (dest / "web/repo.ts").unlink()
    (dest / "pkg/__pycache__").mkdir()
    (dest / "pkg/__pycache__/edit.pyc").write_bytes(b"\0")
    (dest / ".vocr").mkdir()
    (dest / ".vocr/VOCR_TASK.json").write_text("{}", encoding="utf-8")

    changes, touched = collect_changes(dest, manifest)
    assert changes == {
        "pkg/brand_new.py": b"z = 3\n",
        "pkg/edit.py": b"def edit():\r\n    return 2\r\n",
        "pkg/gone.py": None,
    }
    assert touched == ["pkg/dep.py", "web/repo.ts"]

    applied = apply_changes(src, changes)
    assert sorted(applied) == ["pkg/brand_new.py", "pkg/edit.py", "pkg/gone.py"]
    assert (src / "pkg/edit.py").read_bytes() == b"def edit():\r\n    return 2\r\n"
    assert (src / "pkg/brand_new.py").read_bytes() == b"z = 3\n"
    assert not (src / "pkg/gone.py").exists()
    assert "secret_body_marker" in (src / "pkg/dep.py").read_text(encoding="utf-8")  # stub never synced
    assert (src / "web/repo.ts").exists()


@pytest.mark.parametrize("bad", ["../evil.py", "a/../../evil.py", "/etc/passwd", "C:/Windows/x.py", "C:\\x.py", "", ".git/config"])
def test_path_traversal_rejected(tmp_path: Path, bad: str) -> None:
    src = _src(tmp_path)
    with pytest.raises(ValueError):
        build_stub_workspace(src, tmp_path / "ws", [bad], [])
    with pytest.raises(ValueError):
        build_stub_workspace(src, tmp_path / "ws2", [], [bad])
    with pytest.raises(ValueError):
        apply_changes(src, {"pkg/ok.py": b"1", bad: b"x"})
    assert not (src / "pkg/ok.py").exists()  # validated before any write


def test_symlink_escape_rejected(tmp_path: Path) -> None:
    src = _src(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("s", encoding="utf-8")
    try:
        (src / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks not permitted")
    with pytest.raises(ValueError):
        build_stub_workspace(src, tmp_path / "ws", ["link/secret.txt"], [])
    with pytest.raises(ValueError):
        apply_changes(src, {"link/secret.txt": b"x"})
