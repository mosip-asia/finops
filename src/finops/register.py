"""Interactive helper to register unassigned accounts (`uv run finops register`)."""

from __future__ import annotations

import datetime as dt
import pathlib
import re

import click
from googleapiclient.errors import HttpError

from finops import console
from finops.config import (
    REGISTRY_CACHE_HEADERS,
    REGISTRY_SHEET_NAME,
    REGISTRY_TAB_NAME,
    Settings,
    Workspace,
    load_drive_state,
    load_raw_registry_rows,
    load_registry_csv,
    resolve_table_path,
    write_csv_rows,
)
from finops.drive import DriveAuthError, DriveClient, is_folder_item
from finops.parsers import detect_pdf_provider, parse_aws_pdf, parse_gcp_pdf, parse_saas_pdf
from finops.reconcile import run_reconciliation
from finops.sheets import SheetsClient, format_sheets_error


def extract_pdf_candidate(
    ws: Workspace,
    settings: Settings,
    pdf_path: pathlib.Path,
) -> dict[str, str]:
    """Extract registry candidate metadata from a single receipt PDF."""
    reg_path = resolve_table_path(ws.registry_path, ws.config_dir / "registry.csv")
    registry = (
        load_registry_csv(
            reg_path,
            default_currency=settings.currency,
            default_grant=settings.default_grant,
        )
        if reg_path.exists()
        else {"budget_lines": [], "accounts": []}
    )
    prov, saas_acct = detect_pdf_provider(pdf_path, registry, receipts_dir=ws.receipts_dir)
    if prov == "gcp":
        parsed = parse_gcp_pdf(pdf_path)
    elif prov == "aws":
        parsed = parse_aws_pdf(pdf_path)
    elif prov == "saas" and saas_acct is not None:
        parsed = parse_saas_pdf(pdf_path, saas_acct)
    else:
        parsed = parse_saas_pdf(pdf_path, {"id": "", "currency": settings.currency})
        prov = "saas"
        folder = pdf_path.parent.name.lower()
        if folder and folder not in {"cloud", "receipts", "subscriptions"} and len(folder) >= 3:
            parsed["account_id"] = f"saas-{folder}"

    parent_name = pdf_path.parent.name
    issue_date_raw = parsed.get("issue_date")
    if re.fullmatch(r"\d{4}-\d{2}", parent_name):
        from_month = parent_name
    elif isinstance(issue_date_raw, str) and len(issue_date_raw) >= 7:
        from_month = issue_date_raw[:7]
    else:
        from_month = dt.date.today().strftime("%Y-%m")

    acct_id = str(parsed.get("account_id") or parsed.get("billing_account_id") or "")
    billing_id = str(parsed.get("billing_account_id") or acct_id)
    currency = str(parsed.get("currency") or settings.currency).upper()
    return {
        "account_id": acct_id,
        "billing_account_id": billing_id,
        "provider": prov.lower(),
        "currency": currency,
        "from_month": from_month,
        "sample_file": pdf_path.name,
    }


def _prompt_budget_line(existing_budget_lines: list[str]) -> str:
    if existing_budget_lines:
        click.echo("  Existing budget lines:")
        for idx, bl in enumerate(existing_budget_lines, start=1):
            click.echo(f"    {idx}. {bl}")
        raw = str(click.prompt("  Budget line (enter number above or type a new name)")).strip()
        if raw.isdigit():
            pos = int(raw)
            if 1 <= pos <= len(existing_budget_lines):
                return existing_budget_lines[pos - 1]
        return raw
    return str(click.prompt("  Budget line")).strip()


def _resolve_registry_sheet_id(
    ws: Workspace,
    settings: Settings,
    drive_client: DriveClient | None,
) -> str | None:
    state = load_drive_state(ws)
    saved_id = state.get("registry_sheet_id")
    if isinstance(saved_id, str) and saved_id:
        return saved_id
    if not settings.drive_root_id:
        return None
    client = drive_client or DriveClient.from_workspace(ws, settings)
    for it in client.list_folder_items(settings.drive_root_id):
        if is_folder_item(it) and it.get("name") == "_config" and isinstance(it.get("id"), str):
            for child in client.list_folder_items(str(it["id"])):
                if (
                    not is_folder_item(child)
                    and child.get("name") == REGISTRY_SHEET_NAME
                    and "spreadsheet" in str(child.get("mimeType", "")).lower()
                    and isinstance(child.get("id"), str)
                ):
                    return str(child["id"])
    return None


def _append_to_registry_sheet(
    ws: Workspace,
    settings: Settings,
    added_rows: list[dict[str, str]],
    *,
    client: DriveClient | None = None,
    sheets_client: SheetsClient | None = None,
) -> bool:
    try:
        dc = client
        sc = sheets_client
        reg_sheet_id = _resolve_registry_sheet_id(ws, settings, dc)
        if not reg_sheet_id:
            console.warn(
                "Could not locate `_config/Registry` Sheet ID — saved locally only. "
                "Add the new row(s) to `_config/Registry` before running `pull-drive`."
            )
            return False
        if sc is None:
            creds = getattr(dc, "credentials", None) if dc is not None else None
            sc = (
                SheetsClient.from_credentials(creds)
                if creds is not None
                else SheetsClient.from_workspace(ws, settings)
            )
        meta = sc.get_spreadsheet_meta(reg_sheet_id)
        tabs: dict[str, int] = meta.get("sheets", {})
        tab_name = REGISTRY_TAB_NAME if REGISTRY_TAB_NAME in tabs else next(iter(tabs))
        payload = [[row.get(col, "") for col in REGISTRY_CACHE_HEADERS] for row in added_rows]
        count = sc.append_rows(reg_sheet_id, tab_name, payload)
        click.secho(
            f"Appended {count} row(s) to live `_config/{REGISTRY_SHEET_NAME}` Google Sheet.",
            fg="green",
        )
        return True
    except DriveAuthError as exc:
        console.warn(f"Saved locally only (Drive auth unavailable): {exc}")
        return False
    except HttpError as exc:
        console.warn(f"Saved locally only: {format_sheets_error(exc)}")
        return False
    except OSError as exc:
        console.warn(f"Saved locally only (network error): {exc}")
        return False


def run_register(
    ws: Workspace,
    settings: Settings,
    *,
    pdf_path: str | None = None,
    local_only: bool = False,
    client: DriveClient | None = None,
    sheets_client: SheetsClient | None = None,
) -> list[dict[str, str]]:
    """Interactively register unassigned accounts into local cache and live Registry Sheet."""
    if pdf_path:
        candidates = [extract_pdf_candidate(ws, settings, pathlib.Path(pdf_path))]
    else:
        recon = run_reconciliation(ws, settings)
        candidates = list(recon.get("unassigned_accounts") or [])

    if not candidates:
        console.success("All detected accounts are already registered in _config/Registry.")
        return []

    existing_rows = load_raw_registry_rows(ws)
    reg_path = resolve_table_path(ws.registry_path, ws.config_dir / "registry.csv")
    reg_struct = (
        load_registry_csv(
            reg_path,
            default_currency=settings.currency,
            default_grant=settings.default_grant,
        )
        if reg_path.exists()
        else {"budget_lines": [], "accounts": []}
    )
    budget_lines: list[str] = list(reg_struct.get("budget_lines") or [])
    added_rows: list[dict[str, str]] = []

    for cand in candidates:
        console.header(f"\nFound account from {cand['sample_file']}:")
        click.echo(
            f"  provider={cand['provider'].upper()}  "
            f"account_id={cand['account_id'] or '(blank)'}  "
            f"billing_id={cand['billing_account_id'] or '(blank)'}  "
            f"currency={cand['currency']}  "
            f"from_month={cand['from_month']}"
        )
        if not click.confirm("Register this account?", default=True):
            continue

        acct_id = cand["account_id"] or str(click.prompt("  account_id")).strip()
        billing_id = cand["billing_account_id"] or acct_id
        project = str(click.prompt("  Project name")).strip()
        grant = str(click.prompt("  Grant", default=settings.default_grant)).strip()
        budget_line = _prompt_budget_line(budget_lines)
        if budget_line and budget_line not in budget_lines:
            budget_lines.append(budget_line)
        from_month = str(click.prompt("  from_month (YYYY-MM)", default=cand["from_month"])).strip()
        match_keywords = ""
        if cand["provider"] == "saas":
            match_keywords = str(
                click.prompt("  match_keywords (semicolon-separated)", default="")
            ).strip()
        aliases = str(click.prompt("  aliases (optional, semicolon-separated)", default="")).strip()

        new_row: dict[str, str] = {
            "account_id": acct_id,
            "billing_account_id": billing_id,
            "provider": cand["provider"],
            "project": project,
            "currency": cand["currency"],
            "from_month": from_month,
            "to_month": "",
            "grant": grant,
            "budget_line": budget_line,
            "aliases": aliases,
            "match_keywords": match_keywords,
        }
        added_rows.append(new_row)

    if not added_rows:
        click.secho("No accounts registered.", dim=True)
        return []

    write_csv_rows(ws.registry_path, REGISTRY_CACHE_HEADERS, [*existing_rows, *added_rows])
    click.secho(
        f"Updated {ws.registry_path} (+{len(added_rows)} row(s)).",
        fg="green",
    )

    if not local_only:
        _append_to_registry_sheet(
            ws,
            settings,
            added_rows,
            client=client,
            sheets_client=sheets_client,
        )

    console.success("Done! Re-run `uv run finops parse` (or `sync`) to apply the new mapping.")
    return added_rows
