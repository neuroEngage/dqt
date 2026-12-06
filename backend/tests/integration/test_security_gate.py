"""Unit/integration tests for ``scripts/security_gate.py`` (T10.7)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS_DIR = Path(__file__).resolve().parents[3] / "scripts"
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import security_gate  # noqa: E402


@pytest.mark.unit
def test_find_forbidden_deployment_files_detects_all_patterns(tmp_path: Path) -> None:
    # Allowed files
    (tmp_path / "README.md").write_text("ok", encoding="utf-8")
    (tmp_path / "backend" / "src").mkdir(parents=True)
    (tmp_path / "backend" / "src" / "app.py").write_text("ok", encoding="utf-8")
    # Skipped directories (e.g. .venv) should be ignored
    (tmp_path / ".venv" / "k8s").mkdir(parents=True)
    (tmp_path / ".venv" / "k8s" / "deploy.yaml").write_text("ignored", encoding="utf-8")
    assert security_gate.find_forbidden_deployment_files(tmp_path) == []

    # Forbidden files
    forbidden = [
        tmp_path / "Dockerfile",
        tmp_path / "docker-compose.yml",
        tmp_path / "infra" / "main.tf",
        tmp_path / "Jenkinsfile",
        tmp_path / ".github" / "workflows" / "ci.yml",
        tmp_path / "k8s" / "deployment.yaml",
        tmp_path / "helm" / "Chart.yaml",
    ]
    for path in forbidden:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("forbidden", encoding="utf-8")

    found = security_gate.find_forbidden_deployment_files(tmp_path)
    assert len(found) == len(forbidden)
    assert set(found) == set(forbidden)


@pytest.mark.unit
def test_scan_logs_for_secrets_detects_leaks_and_passes_clean_logs() -> None:
    clean_log = (
        "2026-06-01T12:00:00Z [info] request_completed path=/api/v1/auth/login status=200\n"
        '2026-06-01T12:00:01Z [info] password="***REDACTED***" token=REDACTED\n'
    )
    assert security_gate.scan_logs_for_secrets(clean_log, ["SuperSecret!123"]) == []

    leaked_literal = clean_log + "debug: user logged in with SuperSecret!123\n"
    assert security_gate.scan_logs_for_secrets(leaked_literal, ["SuperSecret!123"])

    leaked_fernet = "secret_key=gAAAAABl1234567890abcdefghijklmnopqr=="
    assert security_gate.scan_logs_for_secrets(leaked_fernet)

    leaked_cookie = "Set-Cookie: dq_session=abcdef1234567890abcdef1234567890; HttpOnly"
    assert security_gate.scan_logs_for_secrets(leaked_cookie)

    leaked_pw = 'login payload: password="MyPlaintextPassword99"'
    assert security_gate.scan_logs_for_secrets(leaked_pw)


@pytest.mark.unit
def test_repo_has_no_forbidden_deployment_files() -> None:
    res = security_gate.check_forbidden_files()
    assert res.passed, res.detail
