"""Starter workspace generator (`uv run finops seed`)."""

from __future__ import annotations

import pathlib
import shutil
from typing import Any

import click

from finops import console
from finops.config import (
    DEFAULT_RECEIPT_CATEGORIES,
    HISTORICAL_CACHE_HEADERS,
    PN_CACHE_HEADERS,
    REGISTRY_CACHE_HEADERS,
    STATEMENT_NOTES_CACHE_HEADERS,
    Settings,
    Workspace,
    write_csv_rows,
)

SEED_REGISTRY_ROWS: tuple[dict[str, str], ...] = (
    {
        "account_id": "1111-2222-3333-4444",
        "billing_account_id": "01AAAA-BBBBBB-CCCCCC",
        "provider": "gcp",
        "project": "GCP Core Platform",
        "currency": "THB",
        "from_month": "2026-01",
        "to_month": "",
        "grant": "GRANT-A",
        "budget_line": "BL-2: Core Infrastructure",
        "aliases": "",
        "match_keywords": "",
    },
    {
        "account_id": "123456789012",
        "billing_account_id": "123456789012",
        "provider": "aws",
        "project": "AWS Production Org",
        "currency": "USD",
        "from_month": "2026-01",
        "to_month": "",
        "grant": "GRANT-A",
        "budget_line": "BL-2: Core Infrastructure",
        "aliases": "",
        "match_keywords": "",
    },
    {
        "account_id": "saas-zoom",
        "billing_account_id": "saas-zoom",
        "provider": "saas",
        "project": "Zoom Workplace",
        "currency": "USD",
        "from_month": "2026-01",
        "to_month": "",
        "grant": "GRANT-A",
        "budget_line": "BL-3: Operations & SaaS",
        "aliases": "",
        "match_keywords": "zoom communications;zoom video communications;zoom.us",
    },
    {
        "account_id": "saas-github",
        "billing_account_id": "saas-github",
        "provider": "saas",
        "project": "GitHub Team",
        "currency": "USD",
        "from_month": "2026-01",
        "to_month": "",
        "grant": "GRANT-A",
        "budget_line": "BL-3: Operations & SaaS",
        "aliases": "",
        "match_keywords": "github, inc;github.com",
    },
)

SEED_PN_ROWS: tuple[dict[str, str], ...] = (
    {
        "pn_id": "PN-2026-01-01",
        "pn_request_date": "2026-01-05",
        "month": "2026-01",
        "grant": "GRANT-A",
        "budget_line": "ALL",
        "pn_requested_thb": "50000.00",
        "pn_received_thb": "50000.00",
        "settlement_date": "",
        "status": "Open",
        "notes": "Example promissory note (PN) entry",
    },
)

SEED_HISTORICAL_ROWS: tuple[dict[str, str], ...] = (
    {
        "month": "2026-01",
        "invoice_date": "2026-01-31",
        "account_id": "1111-2222-3333-4444",
        "provider": "gcp",
        "invoice_file": "1111222233334444_20260131.pdf",
        "proof_files": "",
        "invoice_amount": "1234.56",
        "currency": "THB",
        "paid_thb": "1234.56",
        "payment_method": "Corporate Debit Card",
        "status": "reimbursed",
        "notes": "Example GCP statement entry",
    },
    {
        "month": "2026-01",
        "invoice_date": "2026-01-01",
        "account_id": "123456789012",
        "provider": "aws",
        "invoice_file": "9000000001.pdf",
        "proof_files": "",
        "invoice_amount": "250.00",
        "currency": "USD",
        "paid_thb": "8625.00",
        "payment_method": "Corporate Debit Card",
        "status": "pending",
        "notes": "Example AWS consolidated invoice entry",
    },
    {
        "month": "2026-01",
        "invoice_date": "2026-01-10",
        "account_id": "saas-zoom",
        "provider": "saas",
        "invoice_file": "INV000001.pdf",
        "proof_files": "",
        "invoice_amount": "15.99",
        "currency": "USD",
        "paid_thb": "550.00",
        "payment_method": "Corporate Debit Card",
        "status": "pending",
        "notes": "Example SaaS receipt entry",
    },
)

SEED_STATEMENT_NOTES_ROWS: tuple[dict[str, str], ...] = (
    {
        "ref_code": "EDC00001",
        "action": "note",
        "note": "Example note for an unmatched bank row",
    },
    {
        "ref_code": "EDC00002",
        "action": "ignore",
        "note": "Example ignored card verification hold",
    },
)


def _display_rel(ws: Workspace, path: pathlib.Path) -> str:
    try:
        return path.relative_to(ws.root).as_posix()
    except ValueError:
        return str(path)


def run_seed(
    ws: Workspace,
    settings: Settings,
    *,
    force: bool = False,
) -> dict[str, list[pathlib.Path]]:
    """Create the `data/` mirror folder structure and safe starter CSV files."""
    _ = settings
    created: list[pathlib.Path] = []
    skipped: list[pathlib.Path] = []

    dirs = [
        ws.drive_config_dir,
        ws.ledger_dir,
        *(ws.receipts_dir / cat for cat in DEFAULT_RECEIPT_CATEGORIES),
        ws.card_proofs_dir,
        ws.pn_requests_dir,
        ws.pn_settlements_dir,
    ]
    for directory in dirs:
        directory.mkdir(parents=True, exist_ok=True)

    env_example = ws.root / ".env.example"
    if not ws.env_path.exists() and env_example.is_file():
        shutil.copyfile(env_example, ws.env_path)
        click.secho(f"Created {_display_rel(ws, ws.env_path)} (from .env.example)", fg="green")
        created.append(ws.env_path)
    elif ws.env_path.exists():
        click.secho(f"Skipped {_display_rel(ws, ws.env_path)} (never overwritten)", dim=True)
        skipped.append(ws.env_path)

    table_specs: tuple[
        tuple[pathlib.Path, tuple[str, ...], tuple[dict[str, Any], ...]],
        ...,
    ] = (
        (ws.registry_path, REGISTRY_CACHE_HEADERS, SEED_REGISTRY_ROWS),
        (ws.promissory_notes_path, PN_CACHE_HEADERS, SEED_PN_ROWS),
        (ws.historical_path, HISTORICAL_CACHE_HEADERS, SEED_HISTORICAL_ROWS),
        (ws.statement_notes_path, STATEMENT_NOTES_CACHE_HEADERS, SEED_STATEMENT_NOTES_ROWS),
    )
    for dest, headers, rows in table_specs:
        rel = _display_rel(ws, dest)
        if dest.exists() and not force:
            click.secho(f"Skipped {rel} (already exists; pass --force to overwrite)", dim=True)
            skipped.append(dest)
            continue
        write_csv_rows(dest, headers, rows)
        action = "Overwrote" if force else "Created"
        click.secho(f"{action} {rel} ({len(rows)} example rows)", fg="green")
        created.append(dest)

    console.success(f"\nSeed complete: {len(created)} file(s) written, {len(skipped)} skipped.")
    click.echo(
        "Next: edit `.env` and `data/_config/registry.csv`, then run "
        "`uv run finops doctor` and `uv run finops push-drive`."
    )
    return {"created": created, "skipped": skipped}
