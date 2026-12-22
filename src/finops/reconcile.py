"""Invoice-to-bank-statement reconciliation engine."""

from __future__ import annotations

import datetime as dt
import json
import pathlib
import re
from dataclasses import asdict
from typing import Any

import click

from finops import console
from finops.config import (
    Settings,
    Workspace,
    load_drive_state,
    load_historical_entries,
    load_statement_rules,
    require_registry,
    resolve_assignment,
)
from finops.models import InvoiceRecord, KBankTxn, date_diff_days
from finops.parsers import (
    detect_pdf_provider,
    parse_aws_pdf,
    parse_gcp_pdf,
    parse_kbank_pdf,
    parse_saas_pdf,
)


def build_receipt_index(ws: Workspace) -> dict[str, tuple[str, pathlib.Path]]:
    """Map receipt filename -> (rel_key like 'receipts/cloud/2026-10/foo.pdf', full path)."""
    index: dict[str, tuple[str, pathlib.Path]] = {}
    if not ws.receipts_dir.exists():
        return index
    for f in sorted(ws.receipts_dir.rglob("*")):
        if not f.is_file() or f.name.startswith("."):
            continue
        rel = f.relative_to(ws.receipts_dir).as_posix()
        index[f.name] = (f"receipts/{rel}", f)
    return index


def extract_category_from_path(rel_key: str, provider: str) -> str:
    """Extract category from first segment under receipts/ (e.g. cloud, github, zoom)."""
    parts = rel_key.split("/")
    if len(parts) >= 3 and parts[0] == "receipts":
        return parts[1]
    return "cloud" if provider.lower() in ("gcp", "aws") else "subscriptions"


def _match_thb_debit(
    kbank_txns: list[KBankTxn],
    pay_date: str,
    amount_thb: float,
    label: str,
    max_days: int = 3,
) -> KBankTxn | None:
    candidates = [
        t
        for t in kbank_txns
        if t.matched_to is None
        and "Debit Card" in t.description
        and "Refund" not in t.description
        and abs(t.amount_thb - amount_thb) < 0.015
        and date_diff_days(t.date, pay_date) <= max_days
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda t: date_diff_days(t.date, pay_date))
    chosen = candidates[0]
    chosen.matched_to = label
    return chosen


def _match_fx_debit(
    kbank_txns: list[KBankTxn],
    pay_date: str,
    inv_amount: float,
    target_thb: float | None,
    label: str,
    max_days: int = 5,
    fx_low: float = 31.0,
    fx_high: float = 37.0,
) -> KBankTxn | None:
    if not inv_amount:
        return None
    cands = [
        t
        for t in kbank_txns
        if t.matched_to is None
        and "Debit Card" in t.description
        and "Refund" not in t.description
        and date_diff_days(t.date, pay_date) <= max_days
        and fx_low <= (t.amount_thb / inv_amount) <= fx_high
    ]
    if not cands:
        return None
    if target_thb:
        hit = sorted(cands, key=lambda t: abs(t.amount_thb - target_thb))[0]
    else:
        hit = sorted(cands, key=lambda t: date_diff_days(t.date, pay_date))[0]
    hit.matched_to = label
    return hit


def _resolve_drive_url(drive_state: dict[str, Any], rel_key: str, month: str, fname: str) -> str:
    files_map = drive_state.get("files", {})
    for candidate in (
        rel_key,
        f"receipts/cloud/{month}/{fname}",
        f"invoices/{month}/{fname}",
        f"{month}/{fname}",
    ):
        info = files_map.get(candidate)
        if isinstance(info, dict) and info.get("url"):
            return str(info["url"])
    return ""


def _parse_local_pdfs(
    ws: Workspace,
    registry: dict[str, Any],
) -> tuple[list[KBankTxn], dict[str, dict[str, Any]], set[str]]:
    kbank_txns: list[KBankTxn] = []
    parsed_files: dict[str, dict[str, Any]] = {}
    kbank_files: set[str] = set()

    if ws.statements_dir.exists():
        for pdf in sorted(ws.statements_dir.glob("*.pdf")):
            prov, _ = detect_pdf_provider(pdf, registry, receipts_dir=ws.receipts_dir)
            if prov == "kbank":
                kbank_files.add(pdf.name)
                kbank_txns.extend(parse_kbank_pdf(pdf))

    if ws.receipts_dir.exists():
        for pdf in sorted(ws.receipts_dir.rglob("*.pdf")):
            prov, saas_acct = detect_pdf_provider(pdf, registry, receipts_dir=ws.receipts_dir)
            if prov == "kbank":
                kbank_files.add(pdf.name)
                kbank_txns.extend(parse_kbank_pdf(pdf))
            elif prov == "gcp":
                parsed_files[pdf.name] = parse_gcp_pdf(pdf)
            elif prov == "aws":
                parsed_files[pdf.name] = parse_aws_pdf(pdf)
            elif prov == "saas" and saas_acct is not None:
                parsed_files[pdf.name] = parse_saas_pdf(pdf, saas_acct)
            else:
                console.warn(f"Unknown PDF provider (skipped): {pdf}")

    return kbank_txns, parsed_files, kbank_files


def run_reconciliation(ws: Workspace, settings: Settings) -> dict[str, Any]:
    """Parse all local PDFs, reconcile against bank statements, and write reconciliation JSON."""
    registry = require_registry(ws, settings)
    historical_entries = load_historical_entries(ws, settings)
    statement_rules = load_statement_rules(ws)
    drive_state = load_drive_state(ws)
    receipt_index = build_receipt_index(ws)
    ws.recon_json.parent.mkdir(parents=True, exist_ok=True)

    kbank_txns, parsed_files, kbank_files = _parse_local_pdfs(ws, registry)
    records: list[InvoiceRecord] = []
    seen_files: set[str] = set()
    unassigned_by_id: dict[str, dict[str, str]] = {}
    unmatched_receipts: list[dict[str, Any]] = []
    zero_payment_receipts: list[dict[str, Any]] = []

    # 1. Historical baseline entries (enriched with live PDF parsing)
    for entry in historical_entries:
        month = str(entry["month"])
        fname = str(entry["invoice_file"])
        seen_files.add(fname)
        acct_id = str(entry["account_id"])
        parsed = parsed_files.get(fname, {})
        grant, budget_line, project = resolve_assignment(registry, acct_id, month)

        rel_key = receipt_index[fname][0] if fname in receipt_index else ""
        category = extract_category_from_path(rel_key, str(entry["provider"]))

        inv_amount = float(entry["invoice_amount"])
        currency = str(entry["currency"]).upper()
        paid_thb = float(entry["paid_thb"])
        payments_out: list[dict[str, Any]] = []
        linked_accounts: list[dict[str, Any]] = []
        matched_txns: list[dict[str, Any]] = []
        refs: list[str] = []
        notes = str(entry.get("notes", ""))

        if parsed.get("provider") == "gcp":
            if parsed.get("total_payments_thb") is not None and currency == "THB":
                diff = abs(float(parsed["total_payments_thb"]) - inv_amount)
                if diff > 0.02:
                    notes += (
                        f" [WARN: PDF payments={parsed['total_payments_thb']}"
                        f" vs ledger={inv_amount}]"
                    )
            for p in parsed.get("payments", []):
                hit = _match_thb_debit(
                    kbank_txns,
                    str(p["date"]),
                    float(p["amount_thb"]),
                    f"{project} ({fname})",
                    max_days=3,
                )
                p_copy = dict(p)
                if hit:
                    p_copy["matched_ref"] = hit.ref_code
                    p_copy["matched_statement"] = hit.statement_file
                    p_copy["matched_date"] = hit.date
                    p_copy["matched_bbox"] = hit.bbox
                    refs.append(hit.ref_code)
                    matched_txns.append(asdict(hit))
                payments_out.append(p_copy)

        elif parsed.get("provider") == "aws":
            linked_accounts = list(parsed.get("linked_accounts", []))
            if parsed.get("total_usd") is not None:
                inv_amount = float(parsed["total_usd"])
            hit = _match_fx_debit(
                kbank_txns, str(entry["invoice_date"]), inv_amount, paid_thb, f"{project} ({fname})"
            )
            if hit:
                paid_thb = hit.amount_thb
                refs.append(hit.ref_code)
                matched_txns.append(asdict(hit))

        elif parsed.get("provider") == "saas":
            if parsed.get("total_amount") is not None:
                inv_amount = float(parsed["total_amount"])
            if parsed.get("currency"):
                currency = str(parsed["currency"]).upper()
            if currency == "THB":
                hit = _match_thb_debit(
                    kbank_txns,
                    str(entry["invoice_date"]),
                    paid_thb or inv_amount,
                    f"{project} ({fname})",
                    max_days=3,
                )
            elif currency == "USD":
                hit = _match_fx_debit(
                    kbank_txns,
                    str(entry["invoice_date"]),
                    inv_amount,
                    paid_thb or None,
                    f"{project} ({fname})",
                )
            else:
                hit = None
            if hit:
                paid_thb = hit.amount_thb
                refs.append(hit.ref_code)
                matched_txns.append(asdict(hit))

        elif fname.endswith(".png") and currency == "THB":
            hit = _match_thb_debit(
                kbank_txns, str(entry["invoice_date"]), paid_thb, f"{project} ({fname})", max_days=3
            )
            if hit:
                refs.append(hit.ref_code)
                matched_txns.append(asdict(hit))

        fx_rate = round(paid_thb / inv_amount, 4) if (currency != "THB" and inv_amount) else 1.0
        records.append(
            InvoiceRecord(
                month=month,
                invoice_date=str(entry["invoice_date"]),
                grant=grant,
                budget_line=budget_line,
                project=project,
                category=category,
                provider=str(entry["provider"]).upper(),
                account_id=acct_id,
                invoice_file=fname,
                invoice_amount=inv_amount,
                currency=currency,
                paid_thb=round(paid_thb, 2),
                fx_rate=fx_rate,
                payment_method=str(entry.get("payment_method", "")),
                kbank_refs=", ".join(refs),
                status=str(entry.get("status", "pending")),
                notes=notes.strip(),
                proof_files=list(entry.get("proof_files", [])),
                payments=payments_out,
                linked_accounts=linked_accounts,
                matched_txns=matched_txns,
                drive_url=_resolve_drive_url(drive_state, rel_key, month, fname),
            )
        )

    # 2. Auto-detect any NEW PDFs recursively under data/receipts/** (YYYY-MM optional)
    for fname, (rel_key, fpath) in sorted(receipt_index.items(), key=lambda kv: kv[1][0]):
        if fname in seen_files or fname in kbank_files:
            continue
        if fpath.suffix.lower() != ".pdf" or fname not in parsed_files:
            continue
        parsed = parsed_files[fname]
        parent_name = fpath.parent.name
        issue_date_raw = parsed.get("issue_date")
        if re.fullmatch(r"\d{4}-\d{2}", parent_name):
            month = parent_name
        elif isinstance(issue_date_raw, str) and len(issue_date_raw) >= 7:
            month = issue_date_raw[:7]
        else:
            month = dt.date.today().strftime("%Y-%m")

        issue_date = str(issue_date_raw or f"{month}-01")
        acct_id = str(parsed.get("account_id") or parsed.get("billing_account_id") or "")
        grant, budget_line, project = resolve_assignment(registry, acct_id, month)
        category = extract_category_from_path(rel_key, str(parsed["provider"]))
        currency = str(parsed.get("currency", settings.currency)).upper()
        if grant == "UNASSIGNED" or budget_line == "UNASSIGNED":
            existing_u = unassigned_by_id.get(acct_id)
            if existing_u is None:
                unassigned_by_id[acct_id] = {
                    "account_id": acct_id,
                    "billing_account_id": str(parsed.get("billing_account_id") or acct_id),
                    "provider": str(parsed.get("provider", "")).lower(),
                    "currency": currency,
                    "from_month": month,
                    "sample_file": fname,
                }
            elif month < existing_u["from_month"]:
                existing_u["from_month"] = month

        if parsed["provider"] == "gcp":
            raw_amt = (
                parsed.get("total_payments_thb")
                if parsed.get("total_payments_thb") is not None
                else parsed.get("first_amount")
            )
        elif parsed["provider"] == "aws":
            raw_amt = parsed.get("total_usd")
        else:
            raw_amt = parsed.get("total_amount")
        inv_amount = float(raw_amt) if raw_amt is not None else 0.0
        drive_url = _resolve_drive_url(drive_state, rel_key, month, fname)

        if inv_amount <= 0.0:
            zero_payment_receipts.append(
                {
                    "month": month,
                    "invoice_date": issue_date,
                    "grant": grant,
                    "budget_line": budget_line,
                    "project": project,
                    "category": category,
                    "provider": str(parsed["provider"]).upper(),
                    "account_id": acct_id,
                    "invoice_file": fname,
                    "invoice_amount": inv_amount,
                    "currency": currency,
                    "drive_url": drive_url,
                    "reason": "Zero payments received (prepaid credit or unbilled statement)",
                }
            )
            continue

        paid_thb = inv_amount if currency == "THB" else 0.0
        refs = []
        matched_txns = []
        payments_out = []

        if parsed["provider"] == "gcp":
            for p in parsed.get("payments", []):
                hit = _match_thb_debit(
                    kbank_txns,
                    str(p["date"]),
                    float(p["amount_thb"]),
                    f"{project} ({fname})",
                    max_days=3,
                )
                p_copy = dict(p)
                if hit:
                    p_copy["matched_ref"] = hit.ref_code
                    p_copy["matched_statement"] = hit.statement_file
                    p_copy["matched_date"] = hit.date
                    p_copy["matched_bbox"] = hit.bbox
                    refs.append(hit.ref_code)
                    matched_txns.append(asdict(hit))
                payments_out.append(p_copy)
        elif parsed["provider"] == "aws":
            hit = _match_fx_debit(kbank_txns, issue_date, inv_amount, None, f"{project} ({fname})")
            if hit:
                paid_thb = hit.amount_thb
                refs.append(hit.ref_code)
                matched_txns.append(asdict(hit))
        elif parsed["provider"] == "saas":
            if currency == "THB":
                hit = _match_thb_debit(
                    kbank_txns, issue_date, inv_amount, f"{project} ({fname})", max_days=3
                )
            elif currency == "USD":
                hit = _match_fx_debit(
                    kbank_txns, issue_date, inv_amount, None, f"{project} ({fname})"
                )
            else:
                hit = None
            if hit:
                paid_thb = hit.amount_thb
                refs.append(hit.ref_code)
                matched_txns.append(asdict(hit))

        if not refs:
            unmatched_receipts.append(
                {
                    "month": month,
                    "invoice_date": issue_date,
                    "grant": grant,
                    "budget_line": budget_line,
                    "project": project,
                    "category": category,
                    "provider": str(parsed["provider"]).upper(),
                    "account_id": acct_id,
                    "invoice_file": fname,
                    "invoice_amount": inv_amount,
                    "currency": currency,
                    "drive_url": drive_url,
                    "reason": "No matching bank statement transaction",
                }
            )
            continue

        if currency != "THB" and inv_amount and paid_thb:
            fx_rate: float | None = round(paid_thb / inv_amount, 4)
        elif currency == "THB":
            fx_rate = 1.0
        else:
            fx_rate = None

        records.append(
            InvoiceRecord(
                month=month,
                invoice_date=issue_date,
                grant=grant,
                budget_line=budget_line,
                project=project,
                category=category,
                provider=str(parsed["provider"]).upper(),
                account_id=acct_id,
                invoice_file=fname,
                invoice_amount=inv_amount,
                currency=currency,
                paid_thb=round(paid_thb, 2),
                fx_rate=fx_rate,
                payment_method="Corporate Debit Card (Auto-detected)",
                kbank_refs=", ".join(refs),
                status="pending",
                notes="Auto-detected new PDF",
                payments=payments_out,
                linked_accounts=list(parsed.get("linked_accounts", [])),
                matched_txns=matched_txns,
                drive_url=drive_url,
            )
        )

    records.sort(key=lambda r: (r.month, r.grant, r.budget_line, r.project, r.invoice_date))

    raw_unmatched = [
        asdict(t)
        for t in kbank_txns
        if t.matched_to is None and "Debit Card" in t.description and "Refund" not in t.description
    ]
    refunds = [t for t in kbank_txns if "Refund" in t.description]
    unmatched_kbank: list[dict[str, Any]] = []
    ignored_kbank: list[dict[str, Any]] = []
    for u in raw_unmatched:
        ref = str(u.get("ref_code", ""))
        rule = statement_rules.get(ref)
        if rule and rule["ignore"]:
            if rule["note"]:
                u["note"] = str(rule["note"])
            ignored_kbank.append(u)
            continue
        for rf in refunds:
            if (
                abs(rf.amount_thb - u["amount_thb"]) < 0.01
                and date_diff_days(rf.date, u["date"]) <= 5
            ):
                u["note"] = f"Likely card verification hold (refunded {rf.date}, {rf.ref_code})"
        if "note" not in u and rule and rule["note"]:
            u["note"] = str(rule["note"])
        unmatched_kbank.append(u)

    result = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "records": [asdict(r) for r in records],
        "kbank_txns": [asdict(t) for t in kbank_txns],
        "unmatched_kbank_debits": unmatched_kbank,
        "ignored_kbank_debits": ignored_kbank,
        "unmatched_receipts": unmatched_receipts,
        "zero_payment_receipts": zero_payment_receipts,
        "unassigned_accounts": list(unassigned_by_id.values()),
    }
    ws.recon_json.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    return result


def print_parse_summary(
    ws: Workspace,
    settings: Settings,
    month: str | None = None,
) -> dict[str, Any]:
    """Run reconciliation and print a human-readable summary for one month."""
    result = run_reconciliation(ws, settings)
    records = result["records"]
    console.success(f"Reconciled {len(records)} invoice records -> {ws.recon_json}")

    target_month = month or (max(r["month"] for r in records) if records else None)
    if target_month:
        console.header(f"\n--- {target_month} Check ---")
        total = 0.0
        for r in records:
            if r["month"] == target_month:
                total += float(r["paid_thb"])
                click.echo(
                    f"  [{r['budget_line'][:5]}] {r['project']:24s} | {r['category']:13s} | "
                    f"{r['invoice_file']:32s} | {r['paid_thb']:10,.2f} {settings.currency} | "
                    f"Ref: {r['kbank_refs'] or '—'}"
                )
        click.secho(
            f"  TOTAL {target_month}: {total:,.2f} {settings.currency}",
            fg="green",
            bold=True,
        )

    unmatched_receipts = result.get("unmatched_receipts") or []
    if unmatched_receipts:
        click.secho(
            "\n--- Unmatched Receipts (excluded from Invoices/totals) ---",
            fg="yellow",
            bold=True,
        )
        for u in unmatched_receipts:
            badge = click.style("[No bank statement match]", fg="yellow")
            click.echo(
                f"  {u['month']} | {u['project']:24s} | {u['category']:13s} | "
                f"{u['invoice_file']:32s} | {u['invoice_amount']:10,.2f} {u['currency']} | "
                f"{badge}"
            )
        click.secho(
            "  Tip: These auto-appear once the matching bank statement PDF is added "
            "(or add to Historical if paid on another card).",
            dim=True,
        )
    zero_pay = result.get("zero_payment_receipts") or []
    if zero_pay:
        if len(zero_pay) <= 5:
            names = ", ".join(z["invoice_file"] for z in zero_pay)
            click.secho(
                f"  ({len(zero_pay)} zero-payment statement(s) skipped: {names})",
                dim=True,
            )
        else:
            click.secho(
                f"  ({len(zero_pay)} zero-payment statement(s) skipped)",
                dim=True,
            )

    unmatched = result["unmatched_kbank_debits"]
    if unmatched:
        click.secho("\n--- Unmatched Bank Statement Debit Card Rows ---", fg="yellow", bold=True)
        for u in unmatched:
            if u.get("note"):
                note = click.style(f"  [{u['note']}]", fg="yellow")
            else:
                note = click.style("  [NEEDS REVIEW]", fg="red", bold=True)
            click.echo(
                f"  {u['statement_file']} | {u['date']} | "
                f"{u['amount_thb']:10,.2f} {settings.currency} | {u['ref_code']}{note}"
            )
    ignored = result.get("ignored_kbank_debits") or []
    if ignored:
        click.secho(
            f"  ({len(ignored)} bank statement row(s) ignored via Statement_Notes)",
            dim=True,
        )
    unassigned = result.get("unassigned_accounts") or []
    if unassigned:
        click.secho(
            "\n--- Unassigned Accounts (not in _config/Registry) ---", fg="yellow", bold=True
        )
        for acct in unassigned:
            csv_hint = (
                f"{acct['account_id']},{acct['billing_account_id']},{acct['provider']},"
                f"<PROJECT>,{acct['currency']},{acct['from_month']},,<GRANT>,<BUDGET_LINE>,,"
            )
            click.echo(
                f"  {acct['provider'].upper():4s} | account_id={acct['account_id']} | "
                f"billing_id={acct['billing_account_id']} | {acct['currency']} | "
                f"from={acct['from_month']} | file={acct['sample_file']}"
            )
            click.secho(f"       CSV row: {csv_hint}", dim=True)
        click.secho(
            "  Tip: run `uv run finops register` to register interactively "
            "(updates local cache + live _config/Registry Sheet).",
            dim=True,
        )
    return result
