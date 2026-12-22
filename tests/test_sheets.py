from __future__ import annotations

import unittest
from typing import Any

from googleapiclient.errors import HttpError

from finops.config import HISTORICAL_CACHE_HEADERS, STATEMENT_NOTES_CACHE_HEADERS
from finops.sheets import (
    ALL_TABS,
    SheetsClient,
    format_sheets_error,
    normalize_generic_sheet_rows,
    normalize_pn_sheet_rows,
)


class _FakeExec:
    def __init__(self, result: Any = None) -> None:
        self._result = result

    def execute(self) -> Any:
        return self._result


class _FakeValuesResource:
    def __init__(self, data: dict[str, list[list[Any]]]) -> None:
        self.data = data
        self.updates: list[dict[str, Any]] = []
        self.appends: list[dict[str, Any]] = []
        self.clears: list[str] = []

    def get(self, **kwargs: Any) -> _FakeExec:
        tab = kwargs["range"].split("!", 1)[0].strip("'")
        return _FakeExec({"values": self.data.get(tab, [])})

    def clear(self, **kwargs: Any) -> _FakeExec:
        self.clears.append(kwargs["range"])
        tab = kwargs["range"].split("!", 1)[0].strip("'")
        self.data[tab] = []
        return _FakeExec({})

    def update(self, **kwargs: Any) -> _FakeExec:
        self.updates.append(kwargs)
        return _FakeExec({})

    def append(self, **kwargs: Any) -> _FakeExec:
        self.appends.append(kwargs)
        return _FakeExec({})


class _FakeSpreadsheetsResource:
    def __init__(self, tabs: dict[str, int], data: dict[str, list[list[Any]]]) -> None:
        self.tabs = dict(tabs)
        self._values = _FakeValuesResource(data)
        self.batch_updates: list[dict[str, Any]] = []
        self._next_id = 100

    def get(self, **_kwargs: Any) -> _FakeExec:
        return _FakeExec(
            {
                "properties": {"title": "FinOps Ledger"},
                "sheets": [
                    {"properties": {"sheetId": sid, "title": title}}
                    for title, sid in self.tabs.items()
                ],
            }
        )

    def batchUpdate(self, **kwargs: Any) -> _FakeExec:  # noqa: N802
        self.batch_updates.append(kwargs["body"])
        for req in kwargs["body"].get("requests", []):
            if "addSheet" in req:
                title = req["addSheet"]["properties"]["title"]
                self.tabs[title] = self._next_id
                self._next_id += 1
            elif "deleteSheet" in req:
                sid = req["deleteSheet"]["sheetId"]
                self.tabs = {k: v for k, v in self.tabs.items() if v != sid}
        return _FakeExec({})

    def values(self) -> _FakeValuesResource:
        return self._values


class _FakeSheetsService:
    def __init__(self, tabs: dict[str, int], data: dict[str, list[list[Any]]]) -> None:
        self._spreadsheets = _FakeSpreadsheetsResource(tabs, data)

    def spreadsheets(self) -> _FakeSpreadsheetsResource:
        return self._spreadsheets


class TestSheets(unittest.TestCase):
    def test_normalize_pn_and_generic_sheet_rows(self) -> None:
        pn_raw = [
            [
                "PN_ID",
                "PN_Request_Date",
                "Month",
                "Grant",
                "Budget_Line",
                "PN_Requested_USD",
                "PN_Received_USD",
                "Settlement_Receipts_USD",
                "Settlement_Diff_USD",
                "Settlement_Action",
                "Settlement_Date",
                "Status",
                "Notes",
            ],
            [
                "PN-1",
                "2026-10-01",
                "2026-10",
                "G1",
                "ALL",
                "1,500.50",
                1500.5,
                999.0,
                501.5,
                "Return to Finance",
                "",
                "Open",
                "Advance",
            ],
            ["", "", "", "", "", "", "", "", "", "", "", "", ""],
        ]
        rows = normalize_pn_sheet_rows(pn_raw)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["pn_id"], "PN-1")
        self.assertEqual(rows[0]["pn_requested_thb"], "1500.50")
        self.assertEqual(rows[0]["pn_received_thb"], "1500.50")
        self.assertNotIn("settlement_receipts_usd", rows[0])

        hist_raw = [
            ["month", "invoice_file", "paid_thb"],
            ["2026-09", "old.pdf", "400.00"],
        ]
        hist = normalize_generic_sheet_rows(hist_raw, HISTORICAL_CACHE_HEADERS)
        self.assertEqual(hist[0]["invoice_file"], "old.pdf")
        self.assertEqual(hist[0]["paid_thb"], "400.00")

        notes_raw = [["ref_code", "note"], ["EDC12345", "Test note"]]
        notes = normalize_generic_sheet_rows(notes_raw, STATEMENT_NOTES_CACHE_HEADERS)
        self.assertEqual(notes, [{"ref_code": "EDC12345", "action": "", "note": "Test note"}])

    def test_ensure_tabs_removes_empty_sheet1(self) -> None:
        svc = _FakeSheetsService({"Sheet1": 0}, {"Sheet1": []})
        client = SheetsClient(svc)
        tabs = client.ensure_tabs("SHEET1", ALL_TABS)
        for name in ALL_TABS:
            self.assertIn(name, tabs)
        self.assertNotIn("Sheet1", tabs)

    def test_seed_live_tab_if_empty_preserves_human_rows(self) -> None:
        svc = _FakeSheetsService(
            {"Promissory_Notes": 1, "Historical": 2},
            {
                "Promissory_Notes": [
                    ["PN_ID", "Month"],
                    ["PN-HUMAN", "2026-10"],
                ],
                "Historical": [],
            },
        )
        client = SheetsClient(svc)
        self.assertFalse(
            client.seed_live_tab_if_empty(
                "SHEET1",
                "Promissory_Notes",
                1,
                ["PN_ID", "Month"],
                [["PN-SEED", "2026-09"]],
            )
        )
        self.assertTrue(
            client.seed_live_tab_if_empty(
                "SHEET1",
                "Historical",
                2,
                ["month", "invoice_file"],
                [["2026-09", "seed.pdf"]],
            )
        )
        updated_ranges = [u["range"] for u in svc.spreadsheets().values().updates]
        self.assertEqual(updated_ranges, ["'Historical'!A1"])

    def test_refresh_pn_formulas_updates_only_columns_h_to_j(self) -> None:
        svc = _FakeSheetsService(
            {"Promissory_Notes": 1},
            {
                "Promissory_Notes": [
                    ["PN_ID", "Date", "Month", "Grant", "Budget_Line"],
                    ["PN-1", "2026-10-01", "2026-10", "G1", "ALL"],
                    ["PN-2", "2026-10-02", "2026-10", "G1", "BL-1: Infra"],
                ]
            },
        )
        client = SheetsClient(svc)
        count = client.refresh_pn_formulas("SHEET1", last_inv_row=18, currency="THB")
        self.assertEqual(count, 2)
        update_call = svc.spreadsheets().values().updates[0]
        self.assertEqual(update_call["range"], "'Promissory_Notes'!H1:J3")
        self.assertEqual(update_call["valueInputOption"], "USER_ENTERED")
        values = update_call["body"]["values"]
        self.assertEqual(
            values[0],
            ["Settlement_Receipts_THB", "Settlement_Diff_THB", "Settlement_Action"],
        )
        self.assertIn("Invoices!$L$2:$L$18", values[1][0])
        self.assertIn("Return to Finance", values[1][2])

    def test_format_sheets_error_explains_disabled_api(self) -> None:
        resp = type("Resp", (), {"status": 403, "reason": "Forbidden"})()
        err = HttpError(
            resp,
            b'{"error":{"message":"Google Sheets API has not been used in project 1"}}',
        )
        msg = format_sheets_error(err)
        self.assertIn("sheets.googleapis.com", msg)
        self.assertIn("Enable", msg)

    def test_append_rows_uses_insert_rows(self) -> None:
        svc = _FakeSheetsService({"Registry": 1}, {"Registry": []})
        client = SheetsClient(svc)
        self.assertEqual(client.append_rows("REG1", "Registry", []), 0)
        count = client.append_rows("REG1", "Registry", [["1111", "01AA", "gcp"]])
        self.assertEqual(count, 1)
        call = svc.spreadsheets().values().appends[0]
        self.assertEqual(call["spreadsheetId"], "REG1")
        self.assertEqual(call["range"], "'Registry'!A1")
        self.assertEqual(call["insertDataOption"], "INSERT_ROWS")
        self.assertEqual(call["valueInputOption"], "USER_ENTERED")
        self.assertEqual(call["body"]["values"], [["1111", "01AA", "gcp"]])


if __name__ == "__main__":
    unittest.main()
