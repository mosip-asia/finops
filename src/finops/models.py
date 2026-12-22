"""Data models and pure parsing/hashing utilities (stdlib only)."""

from __future__ import annotations

import datetime as dt
import hashlib
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any

MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


@dataclass
class KBankTxn:
    statement_file: str
    page_idx: int
    date: str  # YYYY-MM-DD
    time: str
    description: str
    amount_thb: float
    balance_thb: float | None
    channel: str
    details: str
    ref_code: str
    bbox: list[float]  # [x0, y0, x1, y1] in PDF points
    matched_to: str | None = None


@dataclass
class GcpPayment:
    date: str  # YYYY-MM-DD
    description: str
    amount_thb: float
    matched_ref: str | None = None
    matched_statement: str | None = None
    matched_date: str | None = None
    matched_bbox: list[float] | None = None


@dataclass
class InvoiceRecord:
    month: str
    invoice_date: str
    grant: str
    budget_line: str
    project: str
    category: str
    provider: str
    account_id: str
    invoice_file: str
    invoice_amount: float
    currency: str
    paid_thb: float
    fx_rate: float | None
    payment_method: str
    kbank_refs: str
    status: str
    notes: str = ""
    proof_files: list[str] = field(default_factory=list)
    payments: list[dict[str, Any]] = field(default_factory=list)
    linked_accounts: list[dict[str, Any]] = field(default_factory=list)
    matched_txns: list[dict[str, Any]] = field(default_factory=list)
    drive_url: str = ""


def file_sha256(path: pathlib.Path) -> str:
    """Return the hex SHA-256 digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def split_semicolon(value: str) -> list[str]:
    """Split a semicolon-delimited CSV cell into non-empty stripped strings."""
    return [part.strip() for part in value.split(";") if part.strip()]


def parse_us_date(text: str, default_year: int | None = None) -> str | None:
    """Parse 'Oct 31, 2026', 'October 1 , 2026', 'Sep 23' -> YYYY-MM-DD."""
    s = re.sub(r"\s+", " ", text.strip())
    m = re.match(r"([A-Za-z]+)\s+(\d{1,2})\s*,?\s*(\d{4})", s)
    if m:
        mon = MONTH_MAP.get(m.group(1).lower())
        if mon:
            return f"{int(m.group(3)):04d}-{mon:02d}-{int(m.group(2)):02d}"
    m2 = re.match(r"([A-Za-z]+)\s+(\d{1,2})$", s)
    if m2 and default_year:
        mon = MONTH_MAP.get(m2.group(1).lower())
        if mon:
            return f"{default_year:04d}-{mon:02d}-{int(m2.group(2)):02d}"
    return None


def parse_any_date(text: str) -> str | None:
    """Parse ISO YYYY-MM-DD, US 'Mon DD, YYYY', 'DD Mon YYYY', or DD/MM/YYYY."""
    s = re.sub(r"\s+", " ", text.strip())
    m_iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", s)
    if m_iso:
        try:
            return dt.date(
                int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
            ).isoformat()
        except ValueError:
            pass
    m_us = re.search(r"\b([A-Za-z]{3,9}\s+\d{1,2}\s*,?\s*\d{4})\b", s)
    if m_us:
        parsed = parse_us_date(m_us.group(1))
        if parsed:
            return parsed
    m_dmy_word = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})\b", s)
    if m_dmy_word:
        mon = MONTH_MAP.get(m_dmy_word.group(2).lower())
        if mon:
            try:
                return dt.date(int(m_dmy_word.group(3)), mon, int(m_dmy_word.group(1))).isoformat()
            except ValueError:
                pass
    m_slash = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", s)
    if m_slash:
        d, mo, y = int(m_slash.group(1)), int(m_slash.group(2)), int(m_slash.group(3))
        if mo > 12 and d <= 12:
            d, mo = mo, d
        try:
            return dt.date(y, mo, d).isoformat()
        except ValueError:
            pass
    return None


def parse_th_date(text: str) -> str | None:
    """Parse bank statement '02-10-26' -> '2026-10-02'."""
    m = re.fullmatch(r"(\d{2})-(\d{2})-(\d{2})", text.strip())
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), 2000 + int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def to_float(text: str) -> float:
    cleaned = re.sub(r"[^\d.]", "", text.replace(",", ""))
    return float(cleaned)


def date_diff_days(d1: str, d2: str) -> int:
    return abs((dt.date.fromisoformat(d1) - dt.date.fromisoformat(d2)).days)
