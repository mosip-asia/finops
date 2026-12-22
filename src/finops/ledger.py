"""Pure-Python table builders for the `FinOps Ledger` Google Sheet."""

from __future__ import annotations

from typing import Any

from finops.config import (
    HISTORICAL_CACHE_HEADERS,
    STATEMENT_NOTES_CACHE_HEADERS,
    Settings,
    Workspace,
    load_historical_entries,
    load_promissory_notes,
    load_statement_rules,
    require_registry,
)
from finops.reconcile import run_reconciliation


def col_letter(col_idx: int) -> str:
    """Convert a 1-indexed column number to an Excel/Sheets letter (`1 -> A`, `27 -> AA`)."""
    out = ""
    n = col_idx
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def collect_budget_lines(registry: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    """Collect ordered unique budget lines from registry and observed records."""
    ordered: list[str] = []
    for bl in registry.get("budget_lines") or []:
        if bl and str(bl) not in ordered:
            ordered.append(str(bl))
    for grant_cfg in (registry.get("grants") or {}).values():
        for bl in (grant_cfg or {}).get("budget_lines") or []:
            if bl and str(bl) not in ordered:
                ordered.append(str(bl))
    for r in records:
        bl = r.get("budget_line")
        if bl and str(bl) not in ordered:
            ordered.append(str(bl))
    return ordered or ["Unassigned"]


def build_ledger_tables(ws: Workspace, settings: Settings) -> dict[str, Any]:
    """Build computed and seed table payloads for the `FinOps Ledger` Google Sheet."""
    recon = run_reconciliation(ws, settings)
    registry = require_registry(ws, settings)
    promissory_notes = load_promissory_notes(ws, settings)
    historical_entries = load_historical_entries(ws, settings)
    statement_rules = load_statement_rules(ws)
    records = recon["records"]
    curr = settings.currency

    # --- Tab 1: Invoices (flat schema for Looker Studio) ---
    # A=month, B=invoice_date, C=grant, D=budget_line, E=project, F=category,
    # G=provider, H=account_id, I=invoice_file, J=invoice_amount, K=currency,
    # L=paid_thb, M=fx_rate, N=payment_method, O=kbank_refs, P=status,
    # Q=drive_url, R=notes
    inv_headers = [
        "month",
        "invoice_date",
        "grant",
        "budget_line",
        "project",
        "category",
        "provider",
        "account_id",
        "invoice_file",
        "invoice_amount",
        "currency",
        "paid_thb",
        "fx_rate",
        "payment_method",
        "kbank_refs",
        "status",
        "drive_url",
        "notes",
    ]
    invoices_rows: list[list[Any]] = [inv_headers]
    for r in records:
        invoices_rows.append(
            [
                r["month"],
                r["invoice_date"],
                r["grant"],
                r["budget_line"],
                r["project"],
                r["category"],
                r["provider"],
                r["account_id"],
                r["invoice_file"],
                r["invoice_amount"],
                r["currency"],
                r["paid_thb"],
                r["fx_rate"],
                r["payment_method"],
                r["kbank_refs"],
                r["status"],
                r["drive_url"],
                r["notes"],
            ]
        )
    last_inv_row = max(2, len(records) + 1)

    # --- Tab 2: Monthly_Summary ---
    months = sorted({str(r["month"]) for r in records})
    budget_lines = collect_budget_lines(registry, records)
    bl_labels = [f"{bl.split(':', 1)[0].strip()} ({curr})" for bl in budget_lines]
    total_col_idx = 2 + len(budget_lines)
    mom_col_idx = total_col_idx + 1
    total_col_letter = col_letter(total_col_idx)
    last_bl_letter = col_letter(total_col_idx - 1)

    sum_headers = ["Month", *bl_labels, f"Total ({curr})", "MoM Change %"]
    monthly_rows: list[list[Any]] = [sum_headers]
    for idx, m in enumerate(months):
        rnum = idx + 2
        row_vals: list[Any] = [m]
        for bl in budget_lines:
            safe_bl = bl.replace('"', '""')
            row_vals.append(
                f"=SUMIFS(Invoices!$L$2:$L${last_inv_row},"
                f"Invoices!$A$2:$A${last_inv_row},$A{rnum},"
                f'Invoices!$D$2:$D${last_inv_row},"{safe_bl}")'
            )
        row_vals.append(f"=SUM(B{rnum}:{last_bl_letter}{rnum})")
        if idx == 0:
            row_vals.append("")
        else:
            row_vals.append(
                f"=IF({total_col_letter}{rnum - 1}>0,"
                f"({total_col_letter}{rnum}-{total_col_letter}{rnum - 1})/"
                f"{total_col_letter}{rnum - 1},0)"
            )
        monthly_rows.append(row_vals)

    avg_row_idx: int | None = None
    fc_row_idx: int | None = None
    note_row_idx: int | None = None
    if months:
        end_m_row = len(months) + 1
        excluded_trailing: list[str] = []
        avg_end = end_m_row
        while avg_end > 2 and months[avg_end - 2] in settings.partial_months:
            excluded_trailing.append(months[avg_end - 2])
            avg_end -= 1
        avg_start = max(2, avg_end - 2)

        monthly_rows.append([""] * mom_col_idx)
        avg_row_idx = end_m_row + 2
        avg_row: list[Any] = [f"3-Month Avg ({months[avg_start - 2]} to {months[avg_end - 2]})"]
        for c in range(2, total_col_idx + 1):
            col_l = col_letter(c)
            avg_row.append(f"=AVERAGE({col_l}{avg_start}:{col_l}{avg_end})")
        avg_row.append("")
        monthly_rows.append(avg_row)

        fc_row_idx = avg_row_idx + 1
        fc_row: list[Any] = ["Suggested Next-Month PN (+20% Buffer)"]
        for c in range(2, total_col_idx + 1):
            col_l = col_letter(c)
            fc_row.append(f"=ROUND({col_l}{avg_row_idx}*1.20,-2)")
        fc_row.append("")
        monthly_rows.append(fc_row)

        if excluded_trailing:
            ex_list = ", ".join(sorted(excluded_trailing))
            monthly_rows.append([""] * mom_col_idx)
            note_row_idx = fc_row_idx + 2
            monthly_rows.append(
                [f"Note: {ex_list} excluded from the 3-month average (FINOPS_PARTIAL_MONTHS)."]
            )

    # --- Tab 3: Registry (read-only mirror for Looker Studio / executives) ---
    reg_headers = [
        "account_id",
        "billing_account_id",
        "provider",
        "project",
        "currency",
        "from_month",
        "to_month",
        "grant",
        "budget_line",
    ]
    registry_rows: list[list[Any]] = [reg_headers]
    for acct in registry.get("accounts", []):
        for rule in acct.get("assignments", []):
            registry_rows.append(
                [
                    acct.get("id", ""),
                    acct.get("billing_account_id", ""),
                    str(acct.get("provider", "")).upper(),
                    acct.get("project", ""),
                    acct.get("currency", ""),
                    rule.get("from", ""),
                    rule.get("to") or "active",
                    rule.get("grant", ""),
                    rule.get("budget_line", ""),
                ]
            )

    # --- Live Tab 4: Promissory_Notes (PN advance vs. Settlement receipts) ---
    pn_headers = [
        "PN_ID",
        "PN_Request_Date",
        "Month",
        "Grant",
        "Budget_Line",
        f"PN_Requested_{curr}",
        f"PN_Received_{curr}",
        f"Settlement_Receipts_{curr}",
        f"Settlement_Diff_{curr}",
        "Settlement_Action",
        "Settlement_Date",
        "Status",
        "Notes",
    ]
    pn_seed_rows: list[list[Any]] = []
    for r_idx, pn in enumerate(promissory_notes, start=2):
        bl_val = str(pn.get("budget_line", "ALL"))
        if bl_val.upper() == "ALL":
            receipts_formula = (
                f"=SUMIFS(Invoices!$L$2:$L${last_inv_row},"
                f"Invoices!$A$2:$A${last_inv_row},C{r_idx},"
                f"Invoices!$C$2:$C${last_inv_row},D{r_idx})"
            )
        else:
            receipts_formula = (
                f"=SUMIFS(Invoices!$L$2:$L${last_inv_row},"
                f"Invoices!$A$2:$A${last_inv_row},C{r_idx},"
                f"Invoices!$C$2:$C${last_inv_row},D{r_idx},"
                f"Invoices!$D$2:$D${last_inv_row},E{r_idx})"
            )
        action_formula = (
            f'=IF(I{r_idx}>0.005,"Return to Finance",'
            f'IF(I{r_idx}<-0.005,"Reimburse from Finance","Balanced"))'
        )
        pn_seed_rows.append(
            [
                pn.get("pn_id", ""),
                pn.get("pn_request_date", ""),
                pn.get("month", ""),
                pn.get("grant", ""),
                bl_val,
                float(pn.get("pn_requested_thb", 0.0)),
                float(pn.get("pn_received_thb", 0.0)),
                receipts_formula,
                f"=G{r_idx}-H{r_idx}",
                action_formula,
                pn.get("settlement_date", ""),
                pn.get("status", "Open"),
                pn.get("notes", ""),
            ]
        )

    # --- Live Tab 5: Historical ---
    historical_seed_rows: list[list[Any]] = [
        [
            entry["month"],
            entry["invoice_date"],
            entry["account_id"],
            entry["provider"],
            entry["invoice_file"],
            ";".join(entry.get("proof_files", [])),
            entry["invoice_amount"],
            entry["currency"],
            entry["paid_thb"],
            entry["payment_method"],
            entry["status"],
            entry["notes"],
        ]
        for entry in historical_entries
    ]

    # --- Live Tab 6: Statement_Notes ---
    statement_notes_seed_rows: list[list[Any]] = [
        [ref, rule["action"], rule["note"]] for ref, rule in sorted(statement_rules.items())
    ]

    return {
        "record_count": len(records),
        "last_inv_row": last_inv_row,
        "invoices_rows": invoices_rows,
        "monthly_rows": monthly_rows,
        "monthly_meta": {
            "total_col_idx": total_col_idx,
            "mom_col_idx": mom_col_idx,
            "months_count": len(months),
            "avg_row_idx": avg_row_idx,
            "fc_row_idx": fc_row_idx,
            "note_row_idx": note_row_idx,
        },
        "registry_rows": registry_rows,
        "pn_headers": pn_headers,
        "pn_seed_rows": pn_seed_rows,
        "historical_headers": list(HISTORICAL_CACHE_HEADERS),
        "historical_seed_rows": historical_seed_rows,
        "statement_notes_headers": list(STATEMENT_NOTES_CACHE_HEADERS),
        "statement_notes_seed_rows": statement_notes_seed_rows,
    }
