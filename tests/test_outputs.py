from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

import pymupdf
from click.testing import CliRunner

from finops.cli import cli
from finops.config import Workspace
from finops.ledger import build_ledger_tables
from finops.reconcile import run_reconciliation
from finops.report import build_settlement_report
from tests.helpers import make_kbank_pdf, make_pdf, make_settings, write_csv


class TestOutputs(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace.from_root(pathlib.Path(self.tmp.name))
        self.settings = make_settings(partial_months=frozenset({"2026-11"}))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_recursive_receipts_ledger_and_settlement_pdf(self) -> None:
        write_csv(
            self.ws.registry_path,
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
                    "Infra",
                    "THB",
                    "2026-01",
                    "",
                    "G1",
                    "BL-1: Infra",
                    "",
                    "",
                ],
                [
                    "saas-zoom",
                    "saas-zoom",
                    "saas",
                    "Zoom Workplace",
                    "USD",
                    "2026-01",
                    "",
                    "G1",
                    "BL-2: SaaS",
                    "",
                    "zoom video communications",
                ],
                [
                    "saas-github",
                    "saas-github",
                    "saas",
                    "GitHub Team",
                    "THB",
                    "2026-01",
                    "",
                    "G1",
                    "BL-2: SaaS",
                    "",
                    "github, inc",
                ],
            ],
            bom=True,
        )
        write_csv(
            self.ws.historical_path,
            [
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
            ],
            [
                [
                    "2026-11",
                    "2026-11-01",
                    "saas-github",
                    "saas",
                    "partial.pdf",
                    "",
                    "100.00",
                    "THB",
                    "100.00",
                    "Card",
                    "pending",
                    "",
                ]
            ],
        )
        write_csv(
            self.ws.promissory_notes_path,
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
            [["PN-1", "2026-10-01", "2026-10", "G1", "ALL", "10000", "10000", "", "Open", "Seed"]],
        )
        write_csv(
            self.ws.statement_notes_path,
            ["ref_code", "action", "note"],
            [
                ["EDC99999", "note", "Known prior-month charge"],
                ["EDC88888", "ignore", "Ignored verification hold"],
            ],
        )

        # Flat zoom folder (month derived from PDF date) & github folder
        make_pdf(
            self.ws.receipts_dir / "zoom" / "zoom_oct.pdf",
            ["Zoom Video Communications, Inc.\nInvoice Date: Oct 10, 2026\nTotal: USD 10.00"],
        )
        make_pdf(
            self.ws.receipts_dir / "github" / "gh_oct.pdf",
            ["GitHub, Inc.\nDate: 2026-10-12\nAmount Paid: THB 350.00"],
        )
        make_kbank_pdf(
            self.ws.statements_dir / "kbank-202610.pdf",
            [
                (
                    "10-10-26",
                    "09:00",
                    "Debit Card Spending",
                    "345.00",
                    "9655.00",
                    "EDC",
                    "Ref Code EDC11111",
                ),
                (
                    "12-10-26",
                    "10:00",
                    "Debit Card Spending",
                    "350.00",
                    "9305.00",
                    "EDC",
                    "Ref Code EDC22222",
                ),
                (
                    "15-10-26",
                    "11:00",
                    "Debit Card Spending",
                    "500.00",
                    "8805.00",
                    "EDC",
                    "Ref Code EDC99999",
                ),
                (
                    "16-10-26",
                    "12:00",
                    "Debit Card Spending",
                    "40.00",
                    "8765.00",
                    "EDC",
                    "Ref Code EDC88888",
                ),
            ],
        )

        recon = run_reconciliation(self.ws, self.settings)
        by_file = {r["invoice_file"]: r for r in recon["records"]}
        self.assertEqual(by_file["zoom_oct.pdf"]["month"], "2026-10")
        self.assertEqual(by_file["zoom_oct.pdf"]["category"], "zoom")
        self.assertEqual(by_file["zoom_oct.pdf"]["kbank_refs"], "EDC11111")
        self.assertAlmostEqual(by_file["zoom_oct.pdf"]["paid_thb"], 345.0)
        self.assertEqual(by_file["gh_oct.pdf"]["category"], "github")
        self.assertEqual(by_file["gh_oct.pdf"]["kbank_refs"], "EDC22222")
        self.assertEqual(len(recon["unmatched_kbank_debits"]), 1)
        self.assertEqual(recon["unmatched_kbank_debits"][0]["note"], "Known prior-month charge")
        self.assertEqual(len(recon["ignored_kbank_debits"]), 1)
        self.assertEqual(recon["ignored_kbank_debits"][0]["ref_code"], "EDC88888")

        # Unassigned GCP PDF surfaces billing_account_id in unassigned_accounts
        make_pdf(
            self.ws.receipts_dir / "cloud" / "2026-10" / "unreg_gcp.pdf",
            [
                "Google Cloud\n"
                "Cloud account ID\n01DEAD-BEEF00-123456\n"
                "Payments account ID\n9999-0000-1111-2222\n"
                "Total payments received\nTHB 50.00\n"
                "Oct 20, 2026\nMonthly charge: Visa 2606"
            ],
        )
        recon_u = run_reconciliation(self.ws, self.settings)
        self.assertEqual(len(recon_u["unassigned_accounts"]), 1)
        self.assertEqual(
            recon_u["unassigned_accounts"][0]["billing_account_id"], "01DEAD-BEEF00-123456"
        )

        tables = build_ledger_tables(self.ws, self.settings)
        inv_rows = tables["invoices_rows"]
        self.assertEqual(inv_rows[0][5], "category")
        self.assertEqual(inv_rows[0][11], "paid_thb")

        m_rows = tables["monthly_rows"]
        self.assertEqual(m_rows[0][1], "BL-1 (THB)")
        self.assertEqual(m_rows[0][2], "BL-2 (THB)")
        self.assertIn("Invoices!$L$2:$L$", str(m_rows[1][1]))
        self.assertEqual(m_rows[5][0], "Suggested Next-Month PN (+20% Buffer)")
        self.assertIn("2026-11 excluded", str(m_rows[7][0]))

        pn_headers = tables["pn_headers"]
        pn_rows = tables["pn_seed_rows"]
        self.assertEqual(pn_headers[7], "Settlement_Receipts_THB")
        self.assertEqual(pn_headers[9], "Settlement_Action")
        self.assertIn("Invoices!$L$2:$L$", str(pn_rows[0][7]))
        self.assertEqual(pn_rows[0][8], "=G2-H2")
        self.assertIn("Return to Finance", str(pn_rows[0][9]))

        self.ws.drive_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.ws.drive_state_path.write_text(
            json.dumps(
                {
                    "files": {
                        "receipts/zoom/zoom_oct.pdf": {
                            "url": "https://drive.google.com/file/d/FAKE_ZOOM_ID/view"
                        },
                        "receipts/github/gh_oct.pdf": {
                            "url": "https://drive.google.com/file/d/FAKE_GH_ID/view"
                        },
                        "statements/kbank-202610.pdf": {
                            "url": "https://drive.google.com/file/d/FAKE_KBANK_ID/view"
                        },
                    }
                }
            ),
            encoding="utf-8",
        )
        pdf = build_settlement_report(self.ws, self.settings, month="2026-10", grant="G1")
        self.assertEqual(pdf, self.ws.pn_settlements_dir / "2026-10-G1-Settlement.pdf")
        doc = pymupdf.open(pdf)
        self.assertEqual(len(doc), 5)  # summary + 2 invoices + 2 annotated KBank proof pages
        p1_uris = {lk.get("uri") for lk in doc[0].get_links() if lk.get("uri")}
        self.assertIn("https://drive.google.com/file/d/FAKE_ZOOM_ID/view", p1_uris)
        self.assertIn("https://drive.google.com/file/d/FAKE_GH_ID/view", p1_uris)
        self.assertIn("https://drive.google.com/file/d/FAKE_KBANK_ID/view", p1_uris)
        p1_text = str(doc[0].get_text("text"))
        self.assertIn("kbank-202610.pdf", p1_text)
        self.assertIn("https://drive.google.com/file/d/FAKE_KBANK_ID/view", p1_text)
        evidence_uris = {
            lk.get("uri")
            for page_idx in range(1, len(doc))
            for lk in doc[page_idx].get_links()
            if lk.get("uri")
        }
        self.assertIn("https://drive.google.com/file/d/FAKE_ZOOM_ID/view", evidence_uris)
        self.assertIn("https://drive.google.com/file/d/FAKE_GH_ID/view", evidence_uris)
        self.assertIn("https://drive.google.com/file/d/FAKE_KBANK_ID/view", evidence_uris)
        doc.close()

    def test_zero_payment_and_unmatched_receipts_excluded_from_records(self) -> None:
        write_csv(
            self.ws.registry_path,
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
                    "Sandbox",
                    "THB",
                    "2026-01",
                    "",
                    "G1",
                    "BL-1: Infra",
                    "",
                    "",
                ],
                [
                    "saas-github",
                    "saas-github",
                    "saas",
                    "GitHub Team",
                    "USD",
                    "2026-01",
                    "",
                    "G1",
                    "BL-2: SaaS",
                    "",
                    "github, inc",
                ],
            ],
        )
        write_csv(
            self.ws.historical_path,
            [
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
            ],
            [
                [
                    "2026-10",
                    "2026-10-01",
                    "saas-github",
                    "saas",
                    "hist_no_bank.pdf",
                    "",
                    "25.00",
                    "USD",
                    "850.00",
                    "Card",
                    "reimbursed",
                    "Prior claim",
                ]
            ],
        )
        make_pdf(
            self.ws.receipts_dir / "cloud" / "2026-11" / "prepaid_zero.pdf",
            [
                "Page 1 of 2\nStatement\n01AAAA-BBBBBB-CCCCCC\n1111-2222-3333-4444\n"
                "Nov 30, 2026\n-THB 991.59\nTHB 6.76\nTHB 0.00\n-THB 984.83\n"
                "Google Cloud\nStarting balance\nTotal new activity\n"
                "Total payments received\nEnding balance in THB\nThis is not a bill.",
                "Statement\nPage 2 of 2\nNo payments.",
            ],
        )
        make_pdf(
            self.ws.receipts_dir / "github" / "gh_unmatched.pdf",
            ["GitHub, Inc.\nInvoice Date: Nov 10, 2026\nTotal: USD 19.00"],
        )

        recon = run_reconciliation(self.ws, self.settings)
        record_files = {r["invoice_file"] for r in recon["records"]}
        self.assertIn("hist_no_bank.pdf", record_files)
        self.assertNotIn("prepaid_zero.pdf", record_files)
        self.assertNotIn("gh_unmatched.pdf", record_files)

        self.assertEqual(len(recon["zero_payment_receipts"]), 1)
        self.assertEqual(recon["zero_payment_receipts"][0]["invoice_file"], "prepaid_zero.pdf")
        self.assertEqual(len(recon["unmatched_receipts"]), 1)
        self.assertEqual(recon["unmatched_receipts"][0]["invoice_file"], "gh_unmatched.pdf")

        runner = CliRunner()
        res = runner.invoke(
            cli,
            ["parse", "--month", "2026-11"],
            env={"FINOPS_HOME": str(self.ws.root), "FINOPS_CURRENCY": "THB"},
        )
        self.assertEqual(res.exit_code, 0, msg=res.output)
        self.assertIn("Unmatched Receipts (excluded from Invoices/totals)", res.output)
        self.assertIn("gh_unmatched.pdf", res.output)
        self.assertIn("(1 zero-payment statement(s) skipped: prepaid_zero.pdf)", res.output)


if __name__ == "__main__":
    unittest.main()
