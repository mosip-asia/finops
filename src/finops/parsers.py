"""Content-based PDF provider detection and parsers (KBank, GCP, AWS, SaaS)."""

from __future__ import annotations

import datetime as dt
import pathlib
import re
from dataclasses import asdict
from typing import Any

import pymupdf

from finops.models import (
    GcpPayment,
    KBankTxn,
    parse_any_date,
    parse_th_date,
    parse_us_date,
    to_float,
)


def detect_pdf_provider(
    pdf_path: pathlib.Path,
    registry: dict[str, Any] | None = None,
    receipts_dir: pathlib.Path | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Detect provider from PDF page 1 text, with SaaS folder-name fallback."""
    doc = pymupdf.open(pdf_path)
    p1 = str(doc[0].get_text("text")) if len(doc) > 0 else ""
    doc.close()
    p1_low = p1.lower()

    if any(k in p1_low for k in ("kasikornbank", "kbpdf", "k-deposit statement")):
        return "kbank", None
    if any(k in p1_low for k in ("amazon web services", "aws.amazon.com")):
        return "aws", None
    if any(
        k in p1_low
        for k in (
            "google cloud",
            "payments account id",
            "cloud account id",
            "google asia pacific",
            "google ireland",
        )
    ):
        return "gcp", None

    if registry:
        for acct in registry.get("accounts", []):
            if str(acct.get("provider", "")).lower() != "saas":
                continue
            keywords = acct.get("match_keywords") or []
            if any(str(kw).lower() in p1_low for kw in keywords if kw):
                return "saas", acct

        if receipts_dir is not None:
            try:
                rel_parts = [p.lower() for p in pdf_path.relative_to(receipts_dir).parts[:-1]]
            except ValueError:
                rel_parts = [pdf_path.parent.name.lower()] if pdf_path.parent.name else []
        else:
            rel_parts = [pdf_path.parent.name.lower()] if pdf_path.parent.name else []

        for acct in registry.get("accounts", []):
            if str(acct.get("provider", "")).lower() != "saas":
                continue
            acct_id = str(acct.get("id", "")).lower()
            keywords = [str(kw).lower() for kw in (acct.get("match_keywords") or []) if kw]
            for folder_name in rel_parts:
                if folder_name in ("cloud", "subscriptions", "receipts") or len(folder_name) < 3:
                    continue
                if folder_name == acct_id or acct_id.endswith(f"-{folder_name}"):
                    return "saas", acct
                if any(folder_name in kw for kw in keywords):
                    return "saas", acct

    return "unknown", None


def parse_kbank_pdf(pdf_path: pathlib.Path) -> list[KBankTxn]:
    """Extract KBank statement rows with exact PDF row bounding boxes."""
    txns: list[KBankTxn] = []
    doc = pymupdf.open(pdf_path)

    for page_idx in range(len(doc)):
        page = doc[page_idx]
        words = page.get_text("words")
        rows: list[dict[str, Any]] = []
        for w in sorted(words, key=lambda x: (round(float(x[1]), 1), float(x[0]))):
            y_mid = (float(w[1]) + float(w[3])) / 2.0
            placed = False
            for r in rows:
                if abs(r["y_mid"] - y_mid) <= 4.0:
                    r["words"].append(w)
                    r["y0"] = min(r["y0"], float(w[1]))
                    r["y1"] = max(r["y1"], float(w[3]))
                    placed = True
                    break
            if not placed:
                rows.append({"y_mid": y_mid, "y0": float(w[1]), "y1": float(w[3]), "words": [w]})

        date_rows: list[tuple[int, dict[str, Any], str]] = []
        for idx, r in enumerate(rows):
            ws = sorted(r["words"], key=lambda x: float(x[0]))
            first = str(ws[0][4])
            iso = parse_th_date(first)
            if iso and float(ws[0][0]) < 100:
                date_rows.append((idx, r, iso))

        for row_idx, r, iso_date in date_rows:
            ws = sorted(r["words"], key=lambda x: float(x[0]))
            line_text = " ".join(str(w[4]) for w in ws)
            if "Beginning Balance" in line_text:
                continue

            time_str = ""
            desc_parts: list[str] = []
            amt_parts: list[str] = []
            bal_parts: list[str] = []
            chan_parts: list[str] = []
            det_parts: list[str] = []
            for w in ws[1:]:
                x = float(w[0])
                t = str(w[4])
                if x < 125 and re.fullmatch(r"\d{2}:\d{2}", t):
                    time_str = t
                elif x < 210:
                    desc_parts.append(t)
                elif x < 275:
                    amt_parts.append(t)
                elif x < 340:
                    bal_parts.append(t)
                elif x < 400:
                    chan_parts.append(t)
                else:
                    det_parts.append(t)

            y0, y1 = float(r["y0"]), float(r["y1"])
            if row_idx + 1 < len(rows):
                next_r = rows[row_idx + 1]
                next_ws = sorted(next_r["words"], key=lambda x: float(x[0]))
                next_first = str(next_ws[0][4])
                if (
                    not parse_th_date(next_first)
                    and float(next_ws[0][0]) >= 400
                    and (float(next_r["y0"]) - y1) < 12
                ):
                    det_parts.extend(str(w[4]) for w in next_ws)
                    y1 = max(y1, float(next_r["y1"]))

            desc = " ".join(desc_parts)
            amt_str = "".join(amt_parts).strip()
            bal_str = "".join(bal_parts).strip()
            chan = " ".join(chan_parts)
            details = " ".join(det_parts)

            if not amt_str or not re.fullmatch(r"[\d,]+\.\d{2}", amt_str):
                continue

            ref_match = re.search(r"Ref Code\s+([A-Z0-9]+)", details)
            ref_code = ref_match.group(1) if ref_match else ""

            txns.append(
                KBankTxn(
                    statement_file=pdf_path.name,
                    page_idx=page_idx,
                    date=iso_date,
                    time=time_str,
                    description=desc,
                    amount_thb=to_float(amt_str),
                    balance_thb=(
                        to_float(bal_str) if re.fullmatch(r"[\d,]+\.\d{2}", bal_str) else None
                    ),
                    channel=chan,
                    details=details,
                    ref_code=ref_code,
                    bbox=[64.0, round(y0 - 0.5, 2), 535.0, round(y1 + 0.5, 2)],
                )
            )
    doc.close()
    return txns


def parse_gcp_pdf(pdf_path: pathlib.Path) -> dict[str, Any]:
    """Parse a GCP Statement or Invoice PDF."""
    doc = pymupdf.open(pdf_path)
    p1_text = str(doc[0].get_text("text")) if len(doc) > 0 else ""
    p2_text = str(doc[1].get_text("text")) if len(doc) > 1 else ""
    doc.close()

    acct_m = re.search(r"\b(\d{4}-\d{4}-\d{4}-\d{4})\b", p1_text)
    billing_m = re.search(r"\b([0-9A-F]{6}-[0-9A-F]{6}-[0-9A-F]{6})\b", p1_text)
    inv_num_m = re.search(r"Invoice number:\s*(\d+)", p1_text)

    currency = "THB"
    if "CHF" in p1_text:
        currency = "CHF"
    elif "USD" in p1_text:
        currency = "USD"

    issue_date = None
    for m in re.finditer(r"([A-Za-z]{3,9}\s+\d{1,2},\s+\d{4})", p1_text):
        parsed = parse_us_date(m.group(1))
        if parsed:
            issue_date = parsed
    year = int(issue_date[:4]) if issue_date else dt.date.today().year

    payments: list[GcpPayment] = []
    if "PAYMENTS RECEIVED" in p2_text:
        lines = [ln.strip() for ln in p2_text.splitlines() if ln.strip()]
        i = 0
        while i < len(lines):
            d = parse_us_date(lines[i], default_year=year)
            if d and i + 2 < len(lines):
                desc = lines[i + 1]
                amt_m = re.fullmatch(r"-?([\d,]+\.\d{2})", lines[i + 2].replace("\xa0", ""))
                if amt_m and (
                    "Visa" in desc or "payment" in desc.lower() or "charge" in desc.lower()
                ):
                    payments.append(
                        GcpPayment(date=d, description=desc, amount_thb=to_float(amt_m.group(1)))
                    )
                    i += 3
                    continue
            i += 1

    if not payments and "PAYMENTS RECEIVED" in p2_text:
        for m in re.finditer(
            r"([A-Z][a-z]{2}\s+\d{1,2})\s+((?:Monthly|Threshold|Manual)[^\n]+?)\s+-([\d,]+\.\d{2})",
            p2_text,
        ):
            d = parse_us_date(m.group(1), default_year=year)
            if d:
                payments.append(
                    GcpPayment(
                        date=d,
                        description=m.group(2).strip(),
                        amount_thb=to_float(m.group(3)),
                    )
                )

    is_statement = (
        "total payments received" in p1_text.lower() or "this is not a bill" in p1_text.lower()
    )
    if payments:
        total_payments: float | None = round(sum(p.amount_thb for p in payments), 2)
    elif is_statement:
        inline_pay_m = re.search(
            r"Total payments received\s*[:\-]?\s*-?(?:THB|CHF|USD)[\s\xa0]+([\d,]+\.\d{2})",
            p1_text,
            re.I,
        )
        total_payments = to_float(inline_pay_m.group(1)) if inline_pay_m else 0.0
    else:
        total_payments = None

    new_act_m = re.search(r"(?:THB|CHF|USD)[\s\xa0]+([\d,]+\.\d{2})", p1_text)
    total_due_m = re.search(
        r"Total.*?amount.*?(?:THB|CHF|USD)[\s\xa0]+([\d,]+\.\d{2})", p1_text, re.I | re.S
    )

    return {
        "provider": "gcp",
        "file": pdf_path.name,
        "account_id": acct_m.group(1) if acct_m else (inv_num_m.group(1) if inv_num_m else ""),
        "billing_account_id": billing_m.group(1) if billing_m else "",
        "invoice_number": inv_num_m.group(1) if inv_num_m else "",
        "issue_date": issue_date,
        "currency": currency,
        "is_statement": is_statement,
        "total_payments_thb": total_payments,
        "first_amount": to_float(new_act_m.group(1)) if new_act_m else None,
        "total_due": to_float(total_due_m.group(1)) if total_due_m else None,
        "payments": [asdict(p) for p in payments],
    }


def parse_aws_pdf(pdf_path: pathlib.Path) -> dict[str, Any]:
    """Parse an AWS Consolidated Invoice PDF."""
    doc = pymupdf.open(pdf_path)
    p1_text = str(doc[0].get_text("text")) if len(doc) > 0 else ""
    full_text = "\n".join(str(pg.get_text("text")) for pg in doc)
    doc.close()

    acct_m = re.search(r"Account number:\s*(\d{12})", p1_text)
    inv_m = re.search(r"Invoice Number:\s*(\d+)", p1_text)
    date_m = re.search(r"Invoice Date:\s*([A-Za-z]+\s+\d{1,2}\s*,\s*\d{4})", p1_text)
    total_m = re.search(r"TOTAL AMOUNT DUE.*?USD\s+([\d,]+\.\d{2})", p1_text, re.S)
    period_m = re.search(r"billing period\s+([^\n]+)", p1_text, re.I)

    linked: list[dict[str, Any]] = []
    if "LINKED ACCOUNT ALLOCATION" in full_text:
        block = full_text.split("LINKED ACCOUNT ALLOCATION", 1)[1].split("Total allocated", 1)[0]
        for m in re.finditer(r"([a-zA-Z0-9._-]+)\s+\((\d{12})\)\s+USD\s+([\d,]+\.\d{2})", block):
            linked.append(
                {
                    "account_name": m.group(1),
                    "account_id": m.group(2),
                    "amount_usd": to_float(m.group(3)),
                }
            )

    return {
        "provider": "aws",
        "file": pdf_path.name,
        "account_id": acct_m.group(1) if acct_m else "",
        "invoice_number": inv_m.group(1) if inv_m else "",
        "issue_date": parse_us_date(date_m.group(1)) if date_m else None,
        "billing_period": period_m.group(1).strip() if period_m else "",
        "currency": "USD",
        "total_usd": to_float(total_m.group(1)) if total_m else None,
        "linked_accounts": linked,
    }


def parse_saas_pdf(pdf_path: pathlib.Path, account: dict[str, Any]) -> dict[str, Any]:
    """Parse a generic SaaS invoice/receipt PDF (Zoom, GitHub, etc.)."""
    doc = pymupdf.open(pdf_path)
    p1_text = str(doc[0].get_text("text")) if len(doc) > 0 else ""
    doc.close()

    issue_date = None
    labeled_date_m = re.search(
        r"(?:Invoice\s+Date|Date\s+Paid|Payment\s+Date|Receipt\s+Date|Date)"
        r"\s*[:\-]?\s*([^\n]{6,32})",
        p1_text,
        re.I,
    )
    if labeled_date_m:
        issue_date = parse_any_date(labeled_date_m.group(1))
    if not issue_date:
        issue_date = parse_any_date(p1_text)

    currency = str(account.get("currency", "USD")).upper()
    for code in ("THB", "USD", "EUR", "CHF", "GBP"):
        if re.search(rf"\b{code}\b", p1_text):
            currency = code
            break
    else:
        if "$" in p1_text:
            currency = "USD"
        elif "฿" in p1_text:
            currency = "THB"
        elif "€" in p1_text:
            currency = "EUR"
        elif "£" in p1_text:
            currency = "GBP"

    total_amount: float | None = None
    amt_patterns = [
        r"\b(?:Grand\s+Total|Amount\s+Paid|Total\s+Paid|Amount\s+Due|Total\s+Due|"
        r"Invoice\s+Total|Total)\s*[:\-]?\s*"
        r"(?:THB|USD|EUR|CHF|GBP|US\$|\$|฿|€|£)?\s*([\d,]+\.\d{2})",
        r"\b(?:Grand\s+Total|Amount\s+Paid|Total\s+Paid|Amount\s+Due|Total\s+Due|"
        r"Invoice\s+Total|Total)[^\d\n]{0,60}\n\s*"
        r"(?:THB|USD|EUR|CHF|GBP|US\$|\$|฿|€|£)?\s*([\d,]+\.\d{2})",
    ]
    for pat in amt_patterns:
        matches = list(re.finditer(pat, p1_text, re.I))
        if matches:
            total_amount = to_float(matches[-1].group(1))
            break

    return {
        "provider": "saas",
        "file": pdf_path.name,
        "account_id": str(account.get("id", "")),
        "issue_date": issue_date,
        "currency": currency,
        "total_amount": total_amount,
    }
