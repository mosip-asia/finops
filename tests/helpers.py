from __future__ import annotations

import csv
import pathlib
from typing import Any

import pymupdf

from finops.config import Settings


def make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "oauth_client_file": "",
        "token_file": ".credentials/token.json",
        "service_account_file": "",
        "drive_root_id": "ROOT",
        "drive_root_name": "finops",
        "drive_sheet_name": "FinOps Ledger",
        "drive_owner_email": "",
        "auto_transfer_ownership": True,
        "auto_adopt_foreign": True,
        "repo_url": "https://github.com/mosip-asia/finops",
        "default_grant": "G1",
        "currency": "THB",
        "report_title": "Cloud Expense Settlement Summary",
        "report_footer": "FinOps Settlement Report",
        "partial_months": frozenset(),
    }
    defaults.update(overrides)
    return Settings(**defaults)


def write_csv(
    path: pathlib.Path,
    headers: list[str],
    rows: list[list[Any]],
    *,
    bom: bool = False,
) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    enc = "utf-8-sig" if bom else "utf-8"
    with path.open("w", encoding=enc, newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)
    return path


def make_pdf(path: pathlib.Path, pages: list[str]) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page(width=595, height=842)
        y = 50.0
        for line in text.splitlines():
            page.insert_text((40, y), line, fontsize=10, fontname="helv")
            y += 14.0
    doc.save(path)
    doc.close()
    return path


def make_kbank_pdf(
    path: pathlib.Path,
    rows: list[tuple[str, str, str, str, str, str, str]],
) -> pathlib.Path:
    """Create a synthetic KBank-like PDF matching column x-positions parsed by parse_kbank_pdf."""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text(
        (72, 40),
        "KASIKORNBANK K-DEPOSIT STATEMENT KBPDF (FM702-CA_SA-V.1)",
        fontsize=9,
    )
    y = 90.0
    for date_s, time_s, desc, amt, bal, chan, details in rows:
        page.insert_text((65, y), date_s, fontsize=8)
        page.insert_text((108, y), time_s, fontsize=8)
        page.insert_text((138, y), desc, fontsize=8)
        page.insert_text((230, y), amt, fontsize=8)
        page.insert_text((295, y), bal, fontsize=8)
        page.insert_text((345, y), chan, fontsize=8)
        page.insert_text((415, y), details, fontsize=8)
        y += 18.0
    doc.save(path)
    doc.close()
    return path
