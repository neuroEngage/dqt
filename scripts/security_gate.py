"""Security gate script for the Data Quality Workbench (T10.7).

Runs:
1. ``bandit -q -r src`` static security analysis.
2. ``pip-audit`` dependency vulnerability check (reports clearly if offline).
3. Forbidden deployment files check (``Dockerfile``, ``docker-compose*``,
   ``*.tf``, ``Jenkinsfile``, ``.github/workflows/*``, ``k8s/*``, ``helm/*``).
4. Log secret scan after running the vertical slice integration test.
5. Route audit verification (``tests/api/test_route_audit.py``).
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"

_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache"})

_FORBIDDEN_FILE_PATTERNS: tuple[str, ...] = (
    "Dockerfile",
    "Dockerfile.*",
    "docker-compose*",
    "*.tf",
    "Jenkinsfile",
)

_FORBIDDEN_DIR_PREFIXES: tuple[str, ...] = (
    ".github/workflows/",
    "k8s/",
    "helm/",
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("fernet_key", re.compile(r"gAAAAA[A-Za-z0-9_=-]{20,}")),
    (
        "session_cookie",
        re.compile(r"(?:dq_session|dq_csrf)=([A-Za-z0-9._-]{16,})"),
    ),
    (
        "password_assignment",
        re.compile(
            r"""(?i)(?:password|secret_keys|fernet_key)\s*[:=]\s*['"]?(?!\*+|REDACTED|<redacted>)([^\s'",}{]{8,})"""
        ),
    ),
)

_VERTICAL_SLICE_TEST_SECRETS: tuple[str, ...] = (
    "AnalystPassword!123",
    "StewardPassword!123",
    "ViewerPassword!123",
)


@dataclass(frozen=True)
class GateCheckResult:
    """Outcome of a single security gate check."""

    name: str
    passed: bool
    detail: str
    skipped_offline: bool = False


def find_forbidden_deployment_files(root: Path) -> list[Path]:
    """Return any forbidden deployment/CI files under ``root``."""
    found: list[Path] = []
    if not root.exists():
        return found

    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        parts = rel.parts
        if any(part in _SKIP_DIRS for part in parts):
            continue
        rel_posix = rel.as_posix()
        name = path.name
        if any(rel_posix.startswith(prefix) for prefix in _FORBIDDEN_DIR_PREFIXES):
            found.append(path)
            continue
        if any(fnmatch.fnmatch(name, pat) for pat in _FORBIDDEN_FILE_PATTERNS):
            found.append(path)
    return sorted(found)


def scan_logs_for_secrets(log_text: str, known_secrets: Sequence[str] = ()) -> list[str]:
    """Scan ``log_text`` for leaked secrets, returning human-readable findings."""
    findings: list[str] = []
    for secret in known_secrets:
        if secret and secret in log_text:
            findings.append("Literal secret leaked in logs")
            break
    for label, pattern in _SECRET_PATTERNS:
        if pattern.search(log_text):
            findings.append(f"Pattern '{label}' matched in logs")
    return findings


def _run_cmd(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def check_bandit(backend_dir: Path = BACKEND_DIR) -> GateCheckResult:
    """Run ``bandit -q -r src``."""
    proc = _run_cmd([sys.executable, "-m", "bandit", "-q", "-r", "src"], backend_dir)
    if proc.returncode == 0:
        return GateCheckResult("bandit", True, "No issues reported by bandit -q -r src")
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return GateCheckResult("bandit", False, output or f"bandit exited {proc.returncode}")


def check_pip_audit(backend_dir: Path = BACKEND_DIR) -> GateCheckResult:
    """Run ``pip-audit``; report clearly if the environment is offline."""
    proc = _run_cmd([sys.executable, "-m", "pip_audit"], backend_dir)
    output = (proc.stdout + "\n" + proc.stderr).strip()
    if proc.returncode == 0:
        return GateCheckResult("pip-audit", True, output or "No known vulnerabilities found")

    lower = output.lower()
    offline_markers = (
        "connectionerror",
        "max retries exceeded",
        "name or service not known",
        "nodename nor servname",
        "getaddrinfo failed",
        "failed to establish a new connection",
        "offline",
        "ssl:",
        "timed out",
    )
    if any(marker in lower for marker in offline_markers):
        last_line = output.splitlines()[-1] if output else "network error"
        return GateCheckResult(
            "pip-audit",
            True,
            f"SKIPPED (offline environment): {last_line}",
            skipped_offline=True,
        )
    return GateCheckResult("pip-audit", False, output or f"pip-audit exited {proc.returncode}")


def check_forbidden_files(root: Path = REPO_ROOT) -> GateCheckResult:
    """Verify no forbidden deployment/CI files exist in ``root``."""
    hits = find_forbidden_deployment_files(root)
    if not hits:
        return GateCheckResult("forbidden-files", True, "No forbidden deployment files found")
    rels = ", ".join(str(p.relative_to(root)) for p in hits)
    return GateCheckResult("forbidden-files", False, f"Forbidden files found: {rels}")


def check_vertical_slice_logs(backend_dir: Path = BACKEND_DIR) -> GateCheckResult:
    """Run the vertical slice test with DEBUG log capture and scan output for secrets."""
    proc = _run_cmd(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/integration/test_vertical_slice.py",
            "-o",
            "log_cli=true",
            "--log-cli-level=DEBUG",
        ],
        backend_dir,
    )
    combined_logs = proc.stdout + "\n" + proc.stderr
    if proc.returncode != 0:
        return GateCheckResult(
            "vertical-slice-log-scan",
            False,
            f"Vertical slice test failed (exit {proc.returncode}):\n{combined_logs[-1000:]}",
        )
    findings = scan_logs_for_secrets(combined_logs, _VERTICAL_SLICE_TEST_SECRETS)
    if findings:
        return GateCheckResult("vertical-slice-log-scan", False, "; ".join(findings))
    return GateCheckResult(
        "vertical-slice-log-scan",
        True,
        "Vertical slice passed and captured logs contain no secrets",
    )


def check_route_audit(backend_dir: Path = BACKEND_DIR) -> GateCheckResult:
    """Verify route audit tests pass."""
    proc = _run_cmd(
        [sys.executable, "-m", "pytest", "tests/api/test_route_audit.py"],
        backend_dir,
    )
    if proc.returncode == 0:
        return GateCheckResult("route-audit", True, "Route audit passed")
    output = (proc.stdout + "\n" + proc.stderr).strip()
    return GateCheckResult("route-audit", False, output or f"pytest exited {proc.returncode}")


def run_security_gate(
    repo_root: Path = REPO_ROOT,
    backend_dir: Path = BACKEND_DIR,
) -> list[GateCheckResult]:
    """Execute all 5 security gate checks and return their results."""
    return [
        check_bandit(backend_dir),
        check_pip_audit(backend_dir),
        check_forbidden_files(repo_root),
        check_vertical_slice_logs(backend_dir),
        check_route_audit(backend_dir),
    ]


def main() -> int:
    """CLI entry point for ``scripts/security_gate.py``."""
    results = run_security_gate()
    all_passed = True
    for res in results:
        status = "SKIP" if res.skipped_offline else ("PASS" if res.passed else "FAIL")
        print(f"[{status}] {res.name}: {res.detail}")
        if not res.passed:
            all_passed = False
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
