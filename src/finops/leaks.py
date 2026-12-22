"""Deterministic leak scanner for public-repo safety and Git pre-commit hooks."""

from __future__ import annotations

import json
import pathlib
import re
import subprocess

import click

from finops import console
from finops.config import (
    Workspace,
    legacy_config_path,
    read_csv_rows,
    resolve_workspace_path,
)

ALLOWED_EMAIL_DOMAINS = frozenset({"example.org", "example.com", "example.net"})
ALLOWED_EXAMPLE_IDS = frozenset(
    {
        "1111-2222-3333-4444",
        "01AAAA-BBBBBB-CCCCCC",
        "123456789012",
        "234567890123",
    }
)
FORBIDDEN_DIR_PREFIXES = ("data/", "raw_stage/", "out/", ".credentials/")
FORBIDDEN_EXACT_PATHS = frozenset(
    {
        "drive_state.json",
        "reconciliation.json",
        ".finops-root.json",
        ".credentials",
        ".finops-token.json",
        "token.json",
    }
)
FORBIDDEN_BINARY_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg", ".webp", ".xlsx", ".xls")

EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,}))\b")
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
OAUTH_REFRESH_TOKEN_RE = re.compile(r"\b1//[A-Za-z0-9_-]{20,}\b")
OAUTH_CLIENT_SECRET_RE = re.compile(r'"client_secret"\s*:\s*"([^"]{8,})"')
GCP_PAYMENTS_RE = re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{4}\b")
GCP_BILLING_RE = re.compile(r"\b[0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6}\b")


def is_forbidden_path(rel_path: str) -> str | None:
    """Return a reason string if `rel_path` must never be committed, else None."""
    norm = re.sub(r"^(?:\./)+", "", pathlib.PurePosixPath(rel_path.replace("\\", "/")).as_posix())
    name = pathlib.PurePosixPath(norm).name

    if norm in FORBIDDEN_EXACT_PATHS:
        return "local runtime state file"
    if any(norm.startswith(prefix) for prefix in FORBIDDEN_DIR_PREFIXES):
        return "local data/output directory"
    if (name == ".env" or name.startswith(".env.")) and name != ".env.example":
        return "secret environment file"
    if name.endswith(".key.json") or (
        name.endswith(".json")
        and name.startswith(("credentials", "client_secret", "oauth_client", "token."))
    ):
        return "credential JSON file"
    if norm.startswith("config/"):
        if name.endswith((".yaml", ".yml")):
            return "private YAML config file"
        if name.endswith(".csv"):
            return "private CSV config file"
    if name.lower().endswith(".csv"):
        return "private CSV file"
    if name.lower().endswith(FORBIDDEN_BINARY_SUFFIXES):
        return "financial document/image/spreadsheet"
    return None


def _parse_dotenv_values(env_path: pathlib.Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k and v:
            values[k] = v
    return values


def collect_local_secrets(ws: Workspace) -> dict[str, str]:
    """Read sensitive values from gitignored local files without hardcoding them in Git."""
    secrets: dict[str, str] = {}

    env_vals = _parse_dotenv_values(ws.env_path)
    for key in ("FINOPS_GDRIVE_ACCOUNT", "FINOPS_DRIVE_ROOT_ID", "FINOPS_DRIVE_OWNER_EMAIL"):
        val = env_vals.get(key, "").strip()
        if len(val) >= 6 and not val.endswith(("@example.org", "@example.com")):
            secrets[val] = f".env:{key}"

    token_candidates: list[pathlib.Path] = []
    token_raw = env_vals.get("FINOPS_TOKEN_FILE", ".credentials/token.json").strip()
    if token_raw:
        token_candidates.append(resolve_workspace_path(ws.root, token_raw))
    if ws.credentials_dir.is_file():
        token_candidates.append(ws.credentials_dir)
    elif ws.credentials_dir.is_dir():
        token_candidates.extend(sorted(ws.credentials_dir.glob("*.json")))

    seen_paths: set[pathlib.Path] = set()
    for cred_path in token_candidates:
        resolved = cred_path.resolve()
        if resolved in seen_paths or not cred_path.is_file():
            continue
        seen_paths.add(resolved)
        try:
            cred_data = json.loads(cred_path.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            cred_data = None
        if isinstance(cred_data, dict):
            for field in ("refresh_token", "client_secret", "private_key_id"):
                val = str(cred_data.get(field) or "").strip()
                if len(val) >= 10:
                    secrets[val] = f"{cred_path.name}:{field}"

    for state_path, state_label in (
        (ws.drive_state_path, "data/.drive_state.json"),
        (ws.root / "drive_state.json", "drive_state.json"),
    ):
        if not state_path.exists():
            continue
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except OSError, json.JSONDecodeError:
            continue
        if not isinstance(state, dict):
            continue
        root_id = str(state.get("folders", {}).get("root", "")).strip()
        if len(root_id) >= 10:
            secrets[root_id] = f"{state_label}:folders.root"
        sheet_id = str(state.get("sheet_id") or "").strip()
        if len(sheet_id) >= 10:
            secrets[sheet_id] = f"{state_label}:sheet_id"
        reg_sheet_id = str(state.get("registry_sheet_id") or "").strip()
        if len(reg_sheet_id) >= 10:
            secrets[reg_sheet_id] = f"{state_label}:registry_sheet_id"

    for reg_path, label in (
        (ws.registry_path, "data/_config/registry.csv"),
        (legacy_config_path(ws, "registry.csv"), "config/registry.csv"),
    ):
        for row in read_csv_rows(reg_path):
            for col in ("account_id", "billing_account_id"):
                val = row.get(col, "").strip()
                if len(val) >= 6 and not val.startswith("saas-") and val not in ALLOWED_EXAMPLE_IDS:
                    secrets[val] = f"{label}:{col}"

    return secrets


def scan_text(rel_path: str, text: str, local_secrets: dict[str, str]) -> list[str]:
    """Scan a single file's text for local secrets, real emails, keys, or cloud IDs."""
    findings: list[str] = []
    norm = rel_path.replace("\\", "/")

    for secret_val, source in local_secrets.items():
        if secret_val in text:
            findings.append(f"{norm}: contains value from {source}")

    if PRIVATE_KEY_RE.search(text):
        findings.append(f"{norm}: contains private key header")

    if OAUTH_REFRESH_TOKEN_RE.search(text):
        findings.append(f"{norm}: contains Google OAuth refresh token")

    for match in OAUTH_CLIENT_SECRET_RE.finditer(text):
        secret_candidate = match.group(1)
        lowered = secret_candidate.lower()
        if "example" in lowered or "your_client_secret" in lowered or "placeholder" in lowered:
            continue
        findings.append(f"{norm}: contains OAuth client_secret")

    for match in EMAIL_RE.finditer(text):
        domain = match.group(2).lower()
        if domain not in ALLOWED_EMAIL_DOMAINS:
            findings.append(f"{norm}: contains non-placeholder email domain '@{domain}'")

    skip_id_scan = norm == "uv.lock" or norm.startswith("tests/")
    if not skip_id_scan:
        for match in GCP_PAYMENTS_RE.finditer(text):
            if match.group(0) not in ALLOWED_EXAMPLE_IDS:
                findings.append(f"{norm}: contains potential GCP payments account ID")
        for match in GCP_BILLING_RE.finditer(text):
            if match.group(0) not in ALLOWED_EXAMPLE_IDS:
                findings.append(f"{norm}: contains potential GCP billing account ID")

    return findings


def _git_lines(root: pathlib.Path, *args: str) -> list[str]:
    res = subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in res.stdout.splitlines() if line]


def get_staged_files(root: pathlib.Path) -> list[str]:
    return _git_lines(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR")


def get_staged_content(root: pathlib.Path, rel_path: str) -> str | None:
    res = subprocess.run(
        ["git", "show", f":{rel_path}"],
        cwd=root,
        capture_output=True,
        check=True,
    )
    try:
        return res.stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None


def get_repo_files(root: pathlib.Path) -> list[str]:
    return _git_lines(root, "ls-files", "--cached", "--others", "--exclude-standard")


def run_leak_check(ws: Workspace, *, staged_only: bool = False) -> list[str]:
    """Check staged or non-ignored repository files for accidental data leaks."""
    local_secrets = collect_local_secrets(ws)
    files = get_staged_files(ws.root) if staged_only else get_repo_files(ws.root)
    findings: list[str] = []

    for rel_path in files:
        reason = is_forbidden_path(rel_path)
        if reason is not None:
            findings.append(f"{rel_path}: forbidden file ({reason})")
            continue

        if staged_only:
            text = get_staged_content(ws.root, rel_path)
        else:
            fpath = ws.root / rel_path
            if not fpath.is_file():
                continue
            try:
                text = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue

        if text is not None:
            findings.extend(scan_text(rel_path, text, local_secrets))

    scope = "staged files" if staged_only else "repository files"
    if findings:
        console.fail(f"Leak check found {len(findings)} issue(s) in {scope}:")
        for item in findings:
            click.secho(f"  - {item}", fg="red")
    else:
        console.ok(f"Leak check clean across {len(files)} {scope}.")
    return findings
