"""Workspace paths, environment settings, CSV config loaders, and Drive state."""

from __future__ import annotations

import csv
import json
import os
import pathlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from finops.models import split_semicolon

DEFAULT_RECEIPT_CATEGORIES = ("cloud", "github", "zoom", "subscriptions")
REGISTRY_SHEET_NAME = "Registry"
REGISTRY_TAB_NAME = "Registry"
REGISTRY_CACHE_HEADERS = (
    "account_id",
    "billing_account_id",
    "provider",
    "project",
    "currency",
    "from_month",
    "to_month",
    "grant",
    "budget_line",
    "aliases",
    "match_keywords",
)
CONFIG_FILES = ("registry.csv",)
LIVE_SHEET_TABS = ("Promissory_Notes", "Historical", "Statement_Notes")
PN_CACHE_HEADERS = (
    "pn_id",
    "pn_request_date",
    "month",
    "grant",
    "budget_line",
    "pn_requested_thb",
    "pn_received_thb",
    "settlement_date",
    "status",
    "notes",
)
HISTORICAL_CACHE_HEADERS = (
    "month",
    "invoice_date",
    "account_id",
    "provider",
    "invoice_file",
    "proof_files",
    "invoice_amount",
    "currency",
    "paid_thb",
    "payment_method",
    "status",
    "notes",
)
STATEMENT_NOTES_CACHE_HEADERS = ("ref_code", "action", "note")
MARKER_FILENAME = ".finops-root.json"
MARKER_APP = "finops"
MARKER_SCHEMA_VERSION = 1
DRIVE_README_FILENAME = "README.md"
DEFAULT_REPO_URL = "https://github.com/mosip-asia/finops"


def resolve_root() -> pathlib.Path:
    """Resolve the finops workspace directory (FINOPS_HOME or current directory)."""
    env_home = os.environ.get("FINOPS_HOME", "").strip()
    if env_home:
        return pathlib.Path(env_home).expanduser().resolve()
    return pathlib.Path.cwd().resolve()


def load_dotenv(env_path: pathlib.Path) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ if unset."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key or key in os.environ:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        os.environ[key] = val


@dataclass(frozen=True)
class Workspace:
    """All local paths derived from a single workspace root directory."""

    root: pathlib.Path
    env_path: pathlib.Path
    credentials_dir: pathlib.Path
    config_dir: pathlib.Path
    data_dir: pathlib.Path
    drive_config_dir: pathlib.Path
    registry_path: pathlib.Path
    ledger_dir: pathlib.Path
    promissory_notes_path: pathlib.Path
    historical_path: pathlib.Path
    statement_notes_path: pathlib.Path
    recon_json: pathlib.Path
    receipts_dir: pathlib.Path
    statements_dir: pathlib.Path
    card_proofs_dir: pathlib.Path
    pn_requests_dir: pathlib.Path
    pn_settlements_dir: pathlib.Path
    drive_state_path: pathlib.Path

    @classmethod
    def from_root(cls, root: pathlib.Path | None = None) -> Workspace:
        base = (root or resolve_root()).resolve()
        cfg = base / "config"
        data = base / "data"
        drive_cfg = data / "_config"
        ledger = data / "FinOps_Ledger"
        stmts = data / "statements"
        pn = data / "pn"
        return cls(
            root=base,
            env_path=base / ".env",
            credentials_dir=base / ".credentials",
            config_dir=cfg,
            data_dir=data,
            drive_config_dir=drive_cfg,
            registry_path=drive_cfg / "registry.csv",
            ledger_dir=ledger,
            promissory_notes_path=ledger / "promissory_notes.csv",
            historical_path=ledger / "historical.csv",
            statement_notes_path=ledger / "statement_notes.csv",
            recon_json=ledger / "reconciliation.json",
            receipts_dir=data / "receipts",
            statements_dir=stmts,
            card_proofs_dir=stmts / "card-proofs",
            pn_requests_dir=pn / "requests",
            pn_settlements_dir=pn / "settlements",
            drive_state_path=data / ".drive_state.json",
        )


def resolve_workspace_path(root: pathlib.Path, raw: str) -> pathlib.Path:
    """Resolve a path relative to the workspace root, expanding `~`."""
    p = pathlib.Path(raw).expanduser()
    if p.is_absolute():
        return p.resolve()
    return (root / p).resolve()


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    oauth_client_file: str
    token_file: str
    service_account_file: str
    drive_root_id: str
    drive_root_name: str
    drive_sheet_name: str
    drive_owner_email: str
    auto_transfer_ownership: bool
    auto_adopt_foreign: bool
    repo_url: str
    default_grant: str
    currency: str
    report_title: str
    report_footer: str
    partial_months: frozenset[str]

    @classmethod
    def from_env(cls) -> Settings:
        raw_partial = os.environ.get("FINOPS_PARTIAL_MONTHS", "")
        partial = frozenset(m.strip() for m in raw_partial.split(",") if m.strip())
        return cls(
            oauth_client_file=os.environ.get("FINOPS_OAUTH_CLIENT_FILE", "").strip(),
            token_file=(
                os.environ.get("FINOPS_TOKEN_FILE", ".credentials/token.json").strip()
                or ".credentials/token.json"
            ),
            service_account_file=os.environ.get("FINOPS_SERVICE_ACCOUNT_FILE", "").strip(),
            drive_root_id=os.environ.get("FINOPS_DRIVE_ROOT_ID", "").strip(),
            drive_root_name=os.environ.get("FINOPS_DRIVE_ROOT_NAME", "finops").strip() or "finops",
            drive_sheet_name=(
                os.environ.get("FINOPS_DRIVE_SHEET_NAME", "FinOps Ledger").strip()
                or "FinOps Ledger"
            ),
            drive_owner_email=os.environ.get("FINOPS_DRIVE_OWNER_EMAIL", "").strip(),
            auto_transfer_ownership=(
                os.environ.get("FINOPS_AUTO_TRANSFER_OWNERSHIP", "true").strip().lower()
                not in {"0", "false", "no", "off"}
            ),
            auto_adopt_foreign=(
                os.environ.get("FINOPS_AUTO_ADOPT_FOREIGN", "true").strip().lower()
                not in {"0", "false", "no", "off"}
            ),
            repo_url=(
                os.environ.get("FINOPS_REPO_URL", DEFAULT_REPO_URL).strip() or DEFAULT_REPO_URL
            ),
            default_grant=os.environ.get("FINOPS_DEFAULT_GRANT", "GRANT-A").strip() or "GRANT-A",
            currency=os.environ.get("FINOPS_CURRENCY", "THB").strip() or "THB",
            report_title=(
                os.environ.get("FINOPS_REPORT_TITLE", "Cloud Expense Settlement Summary").strip()
                or "Cloud Expense Settlement Summary"
            ),
            report_footer=(
                os.environ.get("FINOPS_REPORT_FOOTER", "FinOps Settlement Report").strip()
                or "FinOps Settlement Report"
            ),
            partial_months=partial,
        )


def read_csv_rows(path: pathlib.Path) -> list[dict[str, str]]:
    """Read a UTF-8 CSV file (Excel BOM safe), stripping headers/values and skipping blanks."""
    if not path.exists():
        return []
    rows: list[dict[str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw_row in reader:
            cleaned: dict[str, str] = {}
            for k, v in raw_row.items():
                if k is None:
                    continue
                cleaned[k.strip()] = (v or "").strip()
            if any(cleaned.values()):
                rows.append(cleaned)
    return rows


def load_registry_csv(
    path: pathlib.Path,
    *,
    default_currency: str = "THB",
    default_grant: str = "GRANT-A",
) -> dict[str, Any]:
    """Load flat registry.csv rows into effective-dated account structures."""
    accounts_by_id: dict[str, dict[str, Any]] = {}
    ordered_accounts: list[dict[str, Any]] = []
    budget_lines: list[str] = []

    for row in read_csv_rows(path):
        acct_id = row.get("account_id", "")
        if not acct_id:
            continue
        billing_id = row.get("billing_account_id", "") or acct_id
        provider = row.get("provider", "").lower()
        project = row.get("project", "") or acct_id
        currency = (row.get("currency", "") or default_currency).upper()
        from_month = row.get("from_month", "")
        to_month = row.get("to_month", "") or None
        grant = row.get("grant", "") or default_grant
        budget_line = row.get("budget_line", "")
        aliases = split_semicolon(row.get("aliases", ""))
        match_keywords = split_semicolon(row.get("match_keywords", ""))

        if budget_line and budget_line not in budget_lines:
            budget_lines.append(budget_line)

        acct = accounts_by_id.get(acct_id)
        if acct is None:
            new_acct: dict[str, Any] = {
                "id": acct_id,
                "billing_account_id": billing_id,
                "provider": provider,
                "project": project,
                "currency": currency,
                "aliases": [],
                "match_keywords": [],
                "assignments": [],
            }
            accounts_by_id[acct_id] = new_acct
            ordered_accounts.append(new_acct)
            acct = new_acct

        for alias in aliases:
            if alias not in acct["aliases"]:
                acct["aliases"].append(alias)
        for kw in match_keywords:
            if kw not in acct["match_keywords"]:
                acct["match_keywords"].append(kw)
        if grant or budget_line:
            acct["assignments"].append(
                {
                    "from": from_month,
                    "to": to_month,
                    "grant": grant,
                    "budget_line": budget_line,
                }
            )

    return {"budget_lines": budget_lines, "accounts": ordered_accounts}


def require_registry(ws: Workspace, settings: Settings) -> dict[str, Any]:
    """Load `data/cache/registry.csv` (or legacy `config/registry.csv`) or exit."""
    path = resolve_table_path(ws.registry_path, legacy_config_path(ws, "registry.csv"))
    if not path.exists():
        raise SystemExit(
            f"Missing {ws.registry_path}.\n"
            "Run `uv run finops pull-drive` to fetch private config from Google Drive, "
            "or `uv run finops seed` to generate starter files."
        )
    return load_registry_csv(
        path,
        default_currency=settings.currency,
        default_grant=settings.default_grant,
    )


def load_raw_registry_rows(ws: Workspace) -> list[dict[str, str]]:
    """Load raw 11-column registry rows from cache (or legacy `config/registry.csv`)."""
    path = resolve_table_path(ws.registry_path, legacy_config_path(ws, "registry.csv"))
    return read_csv_rows(path)


def legacy_config_path(ws: Workspace, filename: str) -> pathlib.Path:
    """Return the legacy `config/<filename>` path for backward-compatible reads."""
    return ws.config_dir / filename


def resolve_table_path(cache_path: pathlib.Path, legacy_path: pathlib.Path) -> pathlib.Path:
    """Prefer the synced Sheet cache under `data/cache/`, falling back to legacy `config/`."""
    return cache_path if cache_path.exists() else legacy_path


def parse_float_cell(val: Any) -> float:
    """Parse a CSV/Sheet numeric cell safely, stripping thousands separators."""
    if val is None or val == "":
        return 0.0
    if isinstance(val, int | float):
        return float(val)
    cleaned = str(val).replace(",", "").strip()
    return float(cleaned) if cleaned else 0.0


def write_csv_rows(
    path: pathlib.Path,
    headers: Sequence[str],
    rows: Sequence[dict[str, Any]],
) -> None:
    """Write normalized table rows to a UTF-8 CSV file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(headers), extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({h: row.get(h, "") for h in headers})


def load_historical_entries(ws: Workspace, settings: Settings) -> list[dict[str, Any]]:
    """Load historical invoice entries from `data/cache/historical.csv` (or legacy `config/`)."""
    path = resolve_table_path(ws.historical_path, legacy_config_path(ws, "historical.csv"))
    entries: list[dict[str, Any]] = []
    for row in read_csv_rows(path):
        if not row.get("month") or not row.get("invoice_file"):
            continue
        inv_amt = parse_float_cell(row.get("invoice_amount"))
        paid_raw = row.get("paid_thb", "")
        paid_thb = parse_float_cell(paid_raw) if paid_raw else inv_amt
        entries.append(
            {
                "month": row["month"],
                "invoice_date": row.get("invoice_date") or f"{row['month']}-01",
                "account_id": row.get("account_id", ""),
                "provider": row.get("provider", ""),
                "invoice_file": row["invoice_file"],
                "proof_files": split_semicolon(row.get("proof_files", "")),
                "invoice_amount": inv_amt,
                "currency": (row.get("currency") or settings.currency).upper(),
                "paid_thb": paid_thb,
                "payment_method": row.get("payment_method", ""),
                "status": row.get("status") or "pending",
                "notes": row.get("notes", ""),
            }
        )
    return entries


def load_promissory_notes(ws: Workspace, settings: Settings) -> list[dict[str, Any]]:
    """Load PN rows from `data/cache/promissory_notes.csv` (or legacy `config/`)."""
    path = resolve_table_path(
        ws.promissory_notes_path, legacy_config_path(ws, "promissory_notes.csv")
    )
    notes: list[dict[str, Any]] = []
    for row in read_csv_rows(path):
        pn_id = row.get("pn_id") or row.get("advance_id") or ""
        if not pn_id:
            continue
        notes.append(
            {
                "pn_id": pn_id,
                "pn_request_date": row.get("pn_request_date") or row.get("request_date", ""),
                "month": row.get("month", ""),
                "grant": row.get("grant") or settings.default_grant,
                "budget_line": row.get("budget_line") or "ALL",
                "pn_requested_thb": parse_float_cell(
                    row.get("pn_requested_thb") or row.get("requested_thb")
                ),
                "pn_received_thb": parse_float_cell(
                    row.get("pn_received_thb") or row.get("received_thb")
                ),
                "settlement_date": row.get("settlement_date", ""),
                "status": row.get("status") or "Open",
                "notes": row.get("notes", ""),
            }
        )
    return notes


def load_statement_rules(ws: Workspace) -> dict[str, dict[str, Any]]:
    """Load `Statement_Notes` rules (`note` / `ignore`) from mirror or legacy CSV."""
    path = resolve_table_path(
        ws.statement_notes_path, legacy_config_path(ws, "statement_notes.csv")
    )
    rules: dict[str, dict[str, Any]] = {}
    for row in read_csv_rows(path):
        ref = row.get("ref_code", "")
        if not ref:
            continue
        action = row.get("action", "").strip().lower()
        note = row.get("note", "").strip()
        is_ignored = (
            action in {"ignore", "ignored", "skip"}
            or note.lower() == "ignore"
            or note.lower().startswith("ignore:")
        )
        rules[ref] = {
            "action": "ignore" if is_ignored else (action or "note"),
            "ignore": is_ignored,
            "note": note,
        }
    return rules


def load_statement_notes(ws: Workspace) -> dict[str, str]:
    """Load optional unmatched-row notes from `data/FinOps_Ledger/statement_notes.csv`."""
    return {
        ref: str(rule["note"]) for ref, rule in load_statement_rules(ws).items() if rule["note"]
    }


def resolve_assignment(
    registry: dict[str, Any],
    account_id: str,
    month: str,
) -> tuple[str, str, str]:
    """Return (grant, budget_line, project) using effective-dated rules."""
    for acct in registry.get("accounts", []):
        ids = {str(acct.get("id", "")), str(acct.get("billing_account_id", ""))}
        ids.update(str(a) for a in acct.get("aliases", []))
        if str(account_id) in ids:
            for rule in acct.get("assignments", []):
                start = rule.get("from") or "0000-01"
                end = rule.get("to") or "9999-12"
                if start <= month <= end:
                    return str(rule["grant"]), str(rule["budget_line"]), str(acct["project"])
            if acct.get("assignments"):
                last = acct["assignments"][-1]
                return str(last["grant"]), str(last["budget_line"]), str(acct["project"])
    return "UNASSIGNED", "UNASSIGNED", f"Unknown ({account_id})"


def load_drive_state(ws: Workspace) -> dict[str, Any]:
    """Load `data/.drive_state.json` (or legacy root `drive_state.json`)."""
    for state_path in (ws.drive_state_path, ws.root / "drive_state.json"):
        if state_path.exists():
            loaded = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
    return {
        "folders": {},
        "months": {},
        "files": {},
        "config_files": {},
        "registry_sheet_id": None,
        "sheet_id": None,
        "reports": {},
    }


def save_drive_state(ws: Workspace, state: dict[str, Any]) -> None:
    """Persist Drive sync state to `data/.drive_state.json`."""
    ws.drive_state_path.parent.mkdir(parents=True, exist_ok=True)
    ws.drive_state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
