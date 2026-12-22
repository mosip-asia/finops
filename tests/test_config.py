from __future__ import annotations

import os
import pathlib
import tempfile
import unittest
from unittest import mock

from finops.config import (
    Workspace,
    load_dotenv,
    load_historical_entries,
    load_promissory_notes,
    load_raw_registry_rows,
    load_registry_csv,
    require_registry,
    resolve_assignment,
)
from tests.helpers import make_settings, write_csv


class TestConfig(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_load_dotenv_respects_existing_env(self) -> None:
        env_file = self.base / ".env"
        env_file.write_text(
            "# comment\nFINOPS_TEST_A=\"hello\"\nFINOPS_TEST_B='world'\n"
            "export FINOPS_TEST_C=keep_me_overridden\n",
            encoding="utf-8",
        )
        with mock.patch.dict(os.environ, {"FINOPS_TEST_C": "already_set"}, clear=False):
            os.environ.pop("FINOPS_TEST_A", None)
            os.environ.pop("FINOPS_TEST_B", None)
            load_dotenv(env_file)
            self.assertEqual(os.environ["FINOPS_TEST_A"], "hello")
            self.assertEqual(os.environ["FINOPS_TEST_B"], "world")
            self.assertEqual(os.environ["FINOPS_TEST_C"], "already_set")

    def test_load_registry_csv_bom_and_effective_dated(self) -> None:
        reg_csv = write_csv(
            self.base / "config" / "registry.csv",
            [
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
            ],
            [
                [
                    "1111-2222-3333-4444",
                    "01AAAA-BBBBBB-CCCCCC",
                    "gcp",
                    "Core App",
                    "THB",
                    "2026-01",
                    "2026-06",
                    "G1",
                    "BL-1: Old",
                    "ALIAS-1;ALIAS-2",
                    "",
                ],
                [
                    "1111-2222-3333-4444",
                    "01AAAA-BBBBBB-CCCCCC",
                    "gcp",
                    "Core App",
                    "THB",
                    "2026-07",
                    "",
                    "G1",
                    "BL-2: New",
                    "",
                    "",
                ],
                [
                    "saas-zoom",
                    "saas-zoom",
                    "saas",
                    "Zoom",
                    "USD",
                    "2026-01",
                    "",
                    "G1",
                    "BL-3: SaaS",
                    "",
                    "zoom video communications;zoom.us",
                ],
            ],
            bom=True,
        )
        registry = load_registry_csv(reg_csv)
        self.assertEqual(registry["budget_lines"], ["BL-1: Old", "BL-2: New", "BL-3: SaaS"])
        self.assertEqual(
            resolve_assignment(registry, "ALIAS-2", "2026-05"),
            ("G1", "BL-1: Old", "Core App"),
        )
        self.assertEqual(
            resolve_assignment(registry, "01AAAA-BBBBBB-CCCCCC", "2026-07"),
            ("G1", "BL-2: New", "Core App"),
        )
        self.assertEqual(resolve_assignment(registry, "missing", "2026-07")[0], "UNASSIGNED")

    def test_load_promissory_notes_csv(self) -> None:
        ws = Workspace.from_root(self.base)
        write_csv(
            ws.promissory_notes_path,
            [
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
            ],
            [["PN-1", "2026-10-01", "2026-10", "G1", "ALL", "50000", "50000", "", "Open", ""]],
        )
        notes = load_promissory_notes(ws, make_settings())
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["pn_id"], "PN-1")
        self.assertAlmostEqual(notes[0]["pn_received_thb"], 50000.0)

    def test_live_table_cache_preferred_over_legacy_config(self) -> None:
        ws = Workspace.from_root(self.base)
        headers = [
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
        ]
        write_csv(
            ws.config_dir / "historical.csv",
            headers,
            [
                [
                    "2026-09",
                    "2026-09-01",
                    "a1",
                    "gcp",
                    "legacy.pdf",
                    "",
                    "10",
                    "THB",
                    "10",
                    "",
                    "",
                    "",
                ]
            ],
        )
        self.assertEqual(
            load_historical_entries(ws, make_settings())[0]["invoice_file"],
            "legacy.pdf",
        )
        write_csv(
            ws.historical_path,
            headers,
            [
                [
                    "2026-09",
                    "2026-09-01",
                    "a1",
                    "gcp",
                    "cached.pdf",
                    "",
                    "20",
                    "THB",
                    "20",
                    "",
                    "",
                    "",
                ]
            ],
        )
        self.assertEqual(
            load_historical_entries(ws, make_settings())[0]["invoice_file"],
            "cached.pdf",
        )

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
            "aliases",
            "match_keywords",
        ]
        write_csv(
            ws.config_dir / "registry.csv",
            reg_headers,
            [["1111", "01AA", "gcp", "LegacyProj", "THB", "2026-01", "", "G1", "BL-1", "", ""]],
        )
        self.assertEqual(
            require_registry(ws, make_settings())["accounts"][0]["project"],
            "LegacyProj",
        )
        self.assertEqual(load_raw_registry_rows(ws)[0]["project"], "LegacyProj")
        write_csv(
            ws.registry_path,
            reg_headers,
            [["1111", "01AA", "gcp", "CachedProj", "THB", "2026-01", "", "G1", "BL-1", "", ""]],
        )
        self.assertEqual(
            require_registry(ws, make_settings())["accounts"][0]["project"],
            "CachedProj",
        )


if __name__ == "__main__":
    unittest.main()
