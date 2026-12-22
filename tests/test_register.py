from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from typing import Any

from click.testing import CliRunner

from finops.cli import cli
from finops.config import REGISTRY_CACHE_HEADERS, Workspace, read_csv_rows
from finops.reconcile import run_reconciliation
from finops.register import run_register
from tests.helpers import make_pdf, make_settings, write_csv


class _FakeSheetsClient:
    def __init__(self) -> None:
        self.appended: list[tuple[str, str, list[list[Any]]]] = []

    def get_spreadsheet_meta(self, _spreadsheet_id: str) -> dict[str, Any]:
        return {"title": "Registry", "sheets": {"Registry": 1}}

    def append_rows(
        self,
        spreadsheet_id: str,
        tab_name: str,
        rows: list[list[Any]],
    ) -> int:
        self.appended.append((spreadsheet_id, tab_name, rows))
        return len(rows)


class TestRegister(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace.from_root(pathlib.Path(self.tmp.name))
        self.settings = make_settings()
        write_csv(
            self.ws.registry_path,
            list(REGISTRY_CACHE_HEADERS),
            [
                [
                    "123456789012",
                    "123456789012",
                    "aws",
                    "AWS Core",
                    "USD",
                    "2026-01",
                    "",
                    "G1",
                    "BL-1: Infra",
                    "",
                    "",
                ]
            ],
        )
        self.ws.drive_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.ws.drive_state_path.write_text(
            json.dumps({"registry_sheet_id": "REG_SHEET_1"}), encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_register_unassigned_gcp_pdf_updates_cache_and_sheet(self) -> None:
        make_pdf(
            self.ws.receipts_dir / "cloud" / "2026-11" / "new_gcp.pdf",
            [
                "Google Cloud\n"
                "Cloud account ID\n01AAAA-BBBBBB-CCCCCC\n"
                "Payments account ID\n1111-2222-3333-4444\n"
                "Total payments received\nTHB 360.20\n"
                "Nov 1, 2026\nMonthly charge: Visa 2606"
            ],
        )
        recon_before = run_reconciliation(self.ws, self.settings)
        self.assertEqual(len(recon_before["unassigned_accounts"]), 1)
        self.assertEqual(
            recon_before["unassigned_accounts"][0]["billing_account_id"],
            "01AAAA-BBBBBB-CCCCCC",
        )

        fake_sheets: Any = _FakeSheetsClient()
        runner = CliRunner()
        with runner.isolated_filesystem():
            # Confirm=y, Project, Grant(default), Budget line=1, from_month(default), aliases(empty)
            res = runner.invoke(
                cli,
                ["register", "--local-only"],
                env={"FINOPS_HOME": str(self.ws.root)},
                input="y\nNew GCP Proj\n\n1\n\n\n",
            )
            self.assertEqual(res.exit_code, 0, msg=res.output)

        # Also test direct run_register appending to Google Sheet
        self.ws.registry_path.unlink()
        write_csv(self.ws.registry_path, list(REGISTRY_CACHE_HEADERS), [])
        import unittest.mock as mock

        with mock.patch("sys.stdin"), runner.isolated_filesystem():
            inputs = iter(["New GCP Proj", "G1", "BL-2: New", "2026-11", ""])
            with (
                mock.patch("click.confirm", return_value=True),
                mock.patch("click.prompt", side_effect=lambda *_a, **_k: next(inputs)),
            ):
                added = run_register(self.ws, self.settings, sheets_client=fake_sheets)
        self.assertEqual(len(added), 1)
        self.assertEqual(fake_sheets.appended[0][0], "REG_SHEET_1")
        self.assertEqual(fake_sheets.appended[0][1], "Registry")
        self.assertEqual(fake_sheets.appended[0][2][0][0], "1111-2222-3333-4444")
        self.assertEqual(fake_sheets.appended[0][2][0][1], "01AAAA-BBBBBB-CCCCCC")

        recon_after = run_reconciliation(self.ws, self.settings)
        self.assertEqual(recon_after["unassigned_accounts"], [])

    def test_register_pdf_unknown_saas_infers_provider_and_keywords(self) -> None:
        cf_pdf = make_pdf(
            self.ws.receipts_dir / "cloudflare" / "cf_nov.pdf",
            ["Cloudflare Invoice\nDate: 2026-11-05\nTotal: USD 20.00"],
        )
        runner = CliRunner()
        res = runner.invoke(
            cli,
            ["register", "--pdf", str(cf_pdf), "--local-only"],
            env={"FINOPS_HOME": str(self.ws.root)},
            input="y\nCloudflare\n\n1\n\ncloudflare.com\n\n",
        )
        self.assertEqual(res.exit_code, 0, msg=res.output)
        rows = read_csv_rows(self.ws.registry_path)
        self.assertEqual(rows[-1]["account_id"], "saas-cloudflare")
        self.assertEqual(rows[-1]["provider"], "saas")
        self.assertEqual(rows[-1]["match_keywords"], "cloudflare.com")


if __name__ == "__main__":
    unittest.main()
