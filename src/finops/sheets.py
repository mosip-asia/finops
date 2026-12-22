"""Google Sheets API v4 client for live-editable tabs and in-place computed tab updates."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from finops.config import (
    PN_CACHE_HEADERS,
    Settings,
    Workspace,
    parse_float_cell,
)
from finops.drive import format_http_error, load_credentials

COMPUTED_TABS = ("Invoices", "Monthly_Summary", "Registry")
LIVE_TABS = ("Promissory_Notes", "Historical", "Statement_Notes")
ALL_TABS = (*COMPUTED_TABS, *LIVE_TABS)

NAVY_RGB = {"red": 27 / 255, "green": 54 / 255, "blue": 93 / 255}
WHITE_RGB = {"red": 1.0, "green": 1.0, "blue": 1.0}


def format_sheets_error(exc: Exception) -> str:
    """Format a Google Sheets API error with an enablement hint when the API is disabled."""
    msg = str(exc)
    if isinstance(exc, HttpError) and (
        "SERVICE_DISABLED" in msg
        or "has not been used in project" in msg
        or "accessNotConfigured" in msg
        or "sheets.googleapis.com" in msg
    ):
        return (
            "Google Sheets API (sheets.googleapis.com) is not enabled in your GCP project.\n"
            "Enable it once (free, no billing or re-login required) in Google Cloud Console:\n"
            "  APIs & Services -> Library -> 'Google Sheets API' -> Enable."
        )
    return format_http_error(exc)


def _cell_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def normalize_pn_sheet_rows(raw_rows: list[list[Any]]) -> list[dict[str, str]]:
    """Map `Promissory_Notes` Sheet rows to canonical `PN_CACHE_HEADERS`, skipping formulas."""
    if not raw_rows:
        return []
    header_map: dict[str, int] = {}
    for idx, raw_h in enumerate(raw_rows[0]):
        h = _cell_str(raw_h).lower()
        if not h:
            continue
        if h.startswith("pn_requested_") or h == "requested_thb":
            header_map["pn_requested_thb"] = idx
        elif h.startswith("pn_received_") or h == "received_thb":
            header_map["pn_received_thb"] = idx
        elif h in ("pn_id", "advance_id"):
            header_map["pn_id"] = idx
        elif h in ("pn_request_date", "request_date"):
            header_map["pn_request_date"] = idx
        elif h in ("month", "grant", "budget_line", "settlement_date", "status", "notes"):
            header_map[h] = idx

    out: list[dict[str, str]] = []
    for raw_row in raw_rows[1:]:
        record: dict[str, str] = {}
        for col in PN_CACHE_HEADERS:
            idx = header_map.get(col)
            val = raw_row[idx] if idx is not None and idx < len(raw_row) else ""
            if col in ("pn_requested_thb", "pn_received_thb"):
                num = parse_float_cell(val)
                record[col] = f"{num:.2f}" if _cell_str(val) else "0.00"
            else:
                record[col] = _cell_str(val)
        if record["pn_id"]:
            out.append(record)
    return out


def normalize_generic_sheet_rows(
    raw_rows: list[list[Any]],
    canonical_headers: Sequence[str],
) -> list[dict[str, str]]:
    """Map Sheet rows case-insensitively to `canonical_headers`, skipping blank rows."""
    if not raw_rows:
        return []
    header_map: dict[str, int] = {}
    canonical_lower = {h.lower(): h for h in canonical_headers}
    for idx, raw_h in enumerate(raw_rows[0]):
        h = _cell_str(raw_h).lower()
        if h in canonical_lower:
            header_map[canonical_lower[h]] = idx

    out: list[dict[str, str]] = []
    for raw_row in raw_rows[1:]:
        record = {
            col: _cell_str(raw_row[header_map[col]])
            if col in header_map and header_map[col] < len(raw_row)
            else ""
            for col in canonical_headers
        }
        if any(record.values()):
            out.append(record)
    return out


def _number_format_request(sheet_id: int, col_idx: int, pattern: str) -> dict[str, Any]:
    return {
        "repeatCell": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": 1,
                "startColumnIndex": col_idx,
                "endColumnIndex": col_idx + 1,
            },
            "cell": {
                "userEnteredFormat": {
                    "numberFormat": {
                        "type": "PERCENT" if "%" in pattern else "NUMBER",
                        "pattern": pattern,
                    }
                }
            },
            "fields": "userEnteredFormat.numberFormat",
        }
    }


class SheetsClient:
    """Thin wrapper around the Google Sheets API v4 discovery client."""

    def __init__(self, service: Any) -> None:
        self._service = service

    @classmethod
    def from_credentials(cls, creds: Any) -> SheetsClient:
        service = build("sheets", "v4", credentials=creds, cache_discovery=False)
        return cls(service)

    @classmethod
    def from_workspace(cls, ws: Workspace, settings: Settings) -> SheetsClient:
        creds, _ = load_credentials(ws, settings)
        return cls.from_credentials(creds)

    def get_spreadsheet_meta(self, spreadsheet_id: str) -> dict[str, Any]:
        resp = (
            self._service.spreadsheets()
            .get(
                spreadsheetId=spreadsheet_id,
                fields="properties(title),sheets(properties(sheetId,title))",
            )
            .execute()
        )
        props = resp.get("properties", {}) if isinstance(resp, dict) else {}
        sheets_map: dict[str, int] = {}
        for sh in resp.get("sheets", []) if isinstance(resp, dict) else []:
            sp = sh.get("properties", {}) if isinstance(sh, dict) else {}
            title = sp.get("title")
            sid = sp.get("sheetId")
            if isinstance(title, str) and isinstance(sid, int):
                sheets_map[title] = sid
        return {"title": str(props.get("title", "")), "sheets": sheets_map}

    def read_tab_values(self, spreadsheet_id: str, tab_name: str) -> list[list[Any]]:
        resp = (
            self._service.spreadsheets()
            .values()
            .get(
                spreadsheetId=spreadsheet_id,
                range=f"'{tab_name}'!A:Z",
                valueRenderOption="UNFORMATTED_VALUE",
                dateTimeRenderOption="FORMATTED_STRING",
            )
            .execute()
        )
        vals = resp.get("values", []) if isinstance(resp, dict) else []
        return [list(r) for r in vals if isinstance(r, list)]

    def ensure_tabs(
        self,
        spreadsheet_id: str,
        tab_names: Sequence[str],
    ) -> dict[str, int]:
        """Create missing tabs and remove an empty default `Sheet1` if unused."""
        meta = self.get_spreadsheet_meta(spreadsheet_id)
        existing: dict[str, int] = dict(meta["sheets"])
        missing = [name for name in tab_names if name not in existing]
        requests: list[dict[str, Any]] = [
            {"addSheet": {"properties": {"title": name}}} for name in missing
        ]
        if requests:
            self._service.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": requests},
            ).execute()
            meta = self.get_spreadsheet_meta(spreadsheet_id)
            existing = dict(meta["sheets"])

        if "Sheet1" in existing and "Sheet1" not in tab_names:
            try:
                sheet1_vals = self.read_tab_values(spreadsheet_id, "Sheet1")
            except HttpError:
                sheet1_vals = [["keep"]]
            if not any(any(_cell_str(c) for c in row) for row in sheet1_vals):
                self._service.spreadsheets().batchUpdate(
                    spreadsheetId=spreadsheet_id,
                    body={"requests": [{"deleteSheet": {"sheetId": existing["Sheet1"]}}]},
                ).execute()
                existing.pop("Sheet1", None)
        return existing

    def replace_tab(
        self,
        spreadsheet_id: str,
        tab_name: str,
        sheet_id: int,
        rows: list[list[Any]],
        *,
        number_cols: Sequence[int] = (),
        percent_cols: Sequence[int] = (),
        decimal4_cols: Sequence[int] = (),
    ) -> None:
        """Clear and rewrite a single tab in-place, preserving its Sheet ID / Looker link."""
        self._service.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=f"'{tab_name}'!A:Z",
            body={},
        ).execute()
        if rows:
            self._service.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=f"'{tab_name}'!A1",
                valueInputOption="USER_ENTERED",
                body={"values": rows},
            ).execute()

        col_count = max((len(r) for r in rows), default=1)
        fmt_requests: list[dict[str, Any]] = [
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": sheet_id,
                        "gridProperties": {"frozenRowCount": 1},
                    },
                    "fields": "gridProperties.frozenRowCount",
                }
            },
            {
                "repeatCell": {
                    "range": {
                        "sheetId": sheet_id,
                        "startRowIndex": 0,
                        "endRowIndex": 1,
                        "startColumnIndex": 0,
                        "endColumnIndex": col_count,
                    },
                    "cell": {
                        "userEnteredFormat": {
                            "backgroundColor": NAVY_RGB,
                            "textFormat": {"foregroundColor": WHITE_RGB, "bold": True},
                        }
                    },
                    "fields": "userEnteredFormat(backgroundColor,textFormat)",
                }
            },
        ]
        for col_idx in number_cols:
            fmt_requests.append(_number_format_request(sheet_id, col_idx, "#,##0.00"))
        for col_idx in percent_cols:
            fmt_requests.append(_number_format_request(sheet_id, col_idx, "0.0%"))
        for col_idx in decimal4_cols:
            fmt_requests.append(_number_format_request(sheet_id, col_idx, "0.0000"))
        fmt_requests.append(
            {
                "autoResizeDimensions": {
                    "dimensions": {
                        "sheetId": sheet_id,
                        "dimension": "COLUMNS",
                        "startIndex": 0,
                        "endIndex": col_count,
                    }
                }
            }
        )
        self._service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": fmt_requests},
        ).execute()

    def seed_live_tab_if_empty(
        self,
        spreadsheet_id: str,
        tab_name: str,
        sheet_id: int,
        headers: Sequence[str],
        seed_rows: list[list[Any]],
        *,
        number_cols: Sequence[int] = (),
    ) -> bool:
        """Seed a live-editable tab only if it has no data rows yet (never overwrites edits)."""
        existing = self.read_tab_values(spreadsheet_id, tab_name)
        has_data = any(any(_cell_str(c) for c in row) for row in existing[1:])
        if has_data:
            return False
        has_header = bool(existing and any(_cell_str(c) for c in existing[0]))
        if has_header and not seed_rows:
            return False
        self.replace_tab(
            spreadsheet_id,
            tab_name,
            sheet_id,
            [list(headers), *seed_rows],
            number_cols=number_cols,
        )
        return True

    def refresh_pn_formulas(
        self,
        spreadsheet_id: str,
        last_inv_row: int,
        currency: str,
    ) -> int:
        """Update ONLY columns H:J (computed Settlement formulas) on `Promissory_Notes`."""
        rows = self.read_tab_values(spreadsheet_id, "Promissory_Notes")
        header_vals = [
            f"Settlement_Receipts_{currency}",
            f"Settlement_Diff_{currency}",
            "Settlement_Action",
        ]
        formula_rows: list[list[str]] = [header_vals]
        updated_count = 0
        for r_idx, raw_row in enumerate(rows[1:], start=2):
            has_id = len(raw_row) > 0 and bool(_cell_str(raw_row[0]))
            has_month = len(raw_row) > 2 and bool(_cell_str(raw_row[2]))
            if has_id or has_month:
                receipts_f = (
                    f'=IF(UPPER(TRIM(E{r_idx}))="ALL",'
                    f"SUMIFS(Invoices!$L$2:$L${last_inv_row},"
                    f"Invoices!$A$2:$A${last_inv_row},C{r_idx},"
                    f"Invoices!$C$2:$C${last_inv_row},D{r_idx}),"
                    f"SUMIFS(Invoices!$L$2:$L${last_inv_row},"
                    f"Invoices!$A$2:$A${last_inv_row},C{r_idx},"
                    f"Invoices!$C$2:$C${last_inv_row},D{r_idx},"
                    f"Invoices!$D$2:$D${last_inv_row},E{r_idx}))"
                )
                diff_f = f"=G{r_idx}-H{r_idx}"
                action_f = (
                    f'=IF(I{r_idx}>0.005,"Return to Finance",'
                    f'IF(I{r_idx}<-0.005,"Reimburse from Finance","Balanced"))'
                )
                formula_rows.append([receipts_f, diff_f, action_f])
                updated_count += 1
            else:
                formula_rows.append(["", "", ""])

        last_row = max(1, len(formula_rows))
        self._service.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'Promissory_Notes'!H1:J{last_row}",
            valueInputOption="USER_ENTERED",
            body={"values": formula_rows},
        ).execute()
        return updated_count

    def append_rows(
        self,
        spreadsheet_id: str,
        tab_name: str,
        rows: list[list[Any]],
    ) -> int:
        """Append new rows to the end of `tab_name` without overwriting existing rows."""
        if not rows:
            return 0
        self._service.spreadsheets().values().append(
            spreadsheetId=spreadsheet_id,
            range=f"'{tab_name}'!A1",
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": rows},
        ).execute()
        return len(rows)
