from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from vocr.config import Paths, Settings, VocrError, find_repo_root, load_settings, save_setting, write_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in Settings.model_fields:
        monkeypatch.delenv(f"VOCR_{key.upper()}", raising=False)


def test_defaults(tmp_path):
    settings = load_settings(Paths(tmp_path))
    assert settings.provider == "codex"
    assert settings.reviewer == "auto"
    assert settings.workers == 0
    assert settings.approve_all is False
    assert settings.sandbox == "workspace-write"
    assert settings.prompt_mode == "inline"
    assert settings.planner_model == ""
    assert settings.reviewer_model == ""
    assert settings.planner_effort == ""
    assert settings.reviewer_effort == ""
    assert settings.token_budget_factor == 4.0
    assert settings.load_project_docs is True


def test_new_env_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("VOCR_PROMPT_MODE", "files")
    monkeypatch.setenv("VOCR_TOKEN_BUDGET_FACTOR", "2.5")
    monkeypatch.setenv("VOCR_LOAD_PROJECT_DOCS", "false")
    settings = load_settings(Paths(tmp_path))
    assert settings.prompt_mode == "files"
    assert settings.token_budget_factor == 2.5
    assert settings.load_project_docs is False
    monkeypatch.setenv("VOCR_TOKEN_BUDGET_FACTOR", "-1")
    with pytest.raises(VocrError):
        load_settings(Paths(tmp_path))


def test_paths(tmp_path):
    paths = Paths(tmp_path)
    assert paths.ledger == tmp_path.resolve() / ".vocr" / "ledger.jsonl"
    assert paths.worktrees.name == f"{tmp_path.name}.vocr-worktrees"


def test_json_file_and_unknown_keys(tmp_path):
    paths = Paths(tmp_path)
    paths.home.mkdir()
    paths.config.write_text(json.dumps({"provider": "claude", "workers": 2, "legacy_key": 1}), encoding="utf-8")
    settings = load_settings(paths)
    assert settings.provider == "claude"
    assert settings.workers == 2


def test_env_override(tmp_path, monkeypatch):
    paths = Paths(tmp_path)
    write_settings(paths, Settings(workers=1))
    monkeypatch.setenv("VOCR_WORKERS", "4")
    monkeypatch.setenv("VOCR_APPROVE_ALL", "ja")
    settings = load_settings(paths)
    assert settings.workers == 4
    assert settings.approve_all is True
    monkeypatch.setenv("VOCR_APPROVE_ALL", "0")
    assert load_settings(paths).approve_all is False


@pytest.mark.parametrize(
    "key,value",
    [("VOCR_WORKERS", "viele"), ("VOCR_WORKERS", "99"), ("VOCR_PROVIDER", "gpt"), ("VOCR_TIMEOUT", "5")],
)
def test_invalid_env_values(tmp_path, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises(VocrError):
        load_settings(Paths(tmp_path))


def test_invalid_json_file(tmp_path):
    paths = Paths(tmp_path)
    paths.home.mkdir()
    paths.config.write_text("{kaputt", encoding="utf-8")
    with pytest.raises(VocrError, match="kein gueltiges JSON"):
        load_settings(paths)


def test_save_setting(tmp_path):
    paths = Paths(tmp_path)
    settings = save_setting(paths, "workers", "3")
    assert settings.workers == 3
    save_setting(paths, "provider", "claude")
    data = json.loads(paths.config.read_text(encoding="utf-8"))
    assert data["workers"] == 3 and data["provider"] == "claude"
    assert load_settings(paths).provider == "claude"


def test_save_setting_rejects_bad_input(tmp_path):
    paths = Paths(tmp_path)
    with pytest.raises(VocrError, match="Unbekannter"):
        save_setting(paths, "nope", "1")
    with pytest.raises(VocrError, match="Ungueltiger Wert"):
        save_setting(paths, "provider", "gpt")
    with pytest.raises(VocrError):
        save_setting(paths, "workers", "abc")
    assert not paths.config.exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_find_repo_root(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    assert find_repo_root(sub) == tmp_path.resolve()


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_find_repo_root_outside_repo(tmp_path):
    with pytest.raises(VocrError, match="kein Git-Repository"):
        find_repo_root(tmp_path)
