from __future__ import annotations

import pathlib
import tempfile
import unittest

from finops.parsers import detect_pdf_provider, parse_gcp_pdf, parse_saas_pdf
from tests.helpers import make_pdf


class TestParsers(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_detect_pdf_provider_and_saas_parsing(self) -> None:
        registry = {
            "accounts": [
                {
                    "id": "saas-zoom",
                    "provider": "saas",
                    "project": "Zoom Workplace",
                    "currency": "USD",
                    "match_keywords": ["zoom video communications", "zoom.us"],
                    "assignments": [
                        {"from": "2026-01", "to": None, "grant": "G1", "budget_line": "BL-3: SaaS"}
                    ],
                },
                {
                    "id": "saas-github",
                    "provider": "saas",
                    "project": "GitHub Team",
                    "currency": "USD",
                    "match_keywords": ["github, inc", "github.com"],
                    "assignments": [
                        {"from": "2026-01", "to": None, "grant": "G1", "budget_line": "BL-3: SaaS"}
                    ],
                },
            ]
        }
        receipts_dir = self.base / "receipts"
        kbank_pdf = make_pdf(self.base / "stmt.pdf", ["KASIKORNBANK\nK-DEPOSIT STATEMENT"])
        aws_pdf = make_pdf(
            self.base / "aws.pdf", ["Amazon Web Services, Inc. Invoice\naws.amazon.com"]
        )
        gcp_pdf = make_pdf(
            self.base / "gcp.pdf", ["Google Cloud\nPayments account ID: 1111-2222-3333-4444"]
        )
        zoom_pdf = make_pdf(
            self.base / "zoom.pdf",
            ["Zoom Video Communications, Inc.\nInvoice Date: Oct 10, 2026\nTotal: USD 15.99"],
        )
        gh_fallback_pdf = make_pdf(
            receipts_dir / "github" / "receipt.pdf",
            ["Invoice #42\nDate: 2026-10-12\nAmount Paid: THB 350.00"],
        )

        self.assertEqual(detect_pdf_provider(kbank_pdf, registry, receipts_dir)[0], "kbank")
        self.assertEqual(detect_pdf_provider(aws_pdf, registry, receipts_dir)[0], "aws")
        self.assertEqual(detect_pdf_provider(gcp_pdf, registry, receipts_dir)[0], "gcp")

        prov_z, acct_z = detect_pdf_provider(zoom_pdf, registry, receipts_dir)
        self.assertEqual(prov_z, "saas")
        assert acct_z is not None
        self.assertEqual(acct_z["id"], "saas-zoom")
        parsed_z = parse_saas_pdf(zoom_pdf, acct_z)
        self.assertEqual(parsed_z["issue_date"], "2026-10-10")
        self.assertEqual(parsed_z["currency"], "USD")
        self.assertAlmostEqual(parsed_z["total_amount"], 15.99)

        # Folder-name fallback when text lacks vendor keyword
        prov_g, acct_g = detect_pdf_provider(gh_fallback_pdf, registry, receipts_dir)
        self.assertEqual(prov_g, "saas")
        assert acct_g is not None
        self.assertEqual(acct_g["id"], "saas-github")
        parsed_g = parse_saas_pdf(gh_fallback_pdf, acct_g)
        self.assertEqual(parsed_g["issue_date"], "2026-10-12")
        self.assertEqual(parsed_g["currency"], "THB")
        self.assertAlmostEqual(parsed_g["total_amount"], 350.00)

    def test_zoom_multiline_total_with_taxes(self) -> None:
        registry = {
            "accounts": [
                {
                    "id": "saas-zoom",
                    "provider": "saas",
                    "project": "Zoom Workplace Pro",
                    "currency": "USD",
                    "match_keywords": [
                        "zoom communications",
                        "zoom video communications",
                        "zoom.us",
                    ],
                }
            ]
        }
        zoom_tax_pdf = make_pdf(
            self.base / "zoom_tax.pdf",
            [
                "Zoom Communications, Inc.\n"
                "Invoice Date: Oct 7, 2026\n"
                "Subtotal\n$169.90\n"
                "Taxes, Fees & Surcharges\n$11.89\n"
                "Total (Including Taxes, Fees & Surcharges)\n$181.79"
            ],
        )
        prov, acct = detect_pdf_provider(zoom_tax_pdf, registry, self.base / "receipts")
        self.assertEqual(prov, "saas")
        assert acct is not None
        self.assertEqual(acct["id"], "saas-zoom")
        parsed = parse_saas_pdf(zoom_tax_pdf, acct)
        self.assertEqual(parsed["issue_date"], "2026-10-07")
        self.assertEqual(parsed["currency"], "USD")
        self.assertAlmostEqual(parsed["total_amount"], 181.79)

    def test_gcp_zero_payment_prepaid_statement_and_legacy_invoice(self) -> None:
        prepaid_stmt = make_pdf(
            self.base / "gcp_prepaid.pdf",
            [
                "Page 1 of 2\n"
                "Statement\n"
                "01AAAA-BBBBBB-CCCCCC\n"
                "1111-2222-3333-4444\n"
                "Nov 30, 2026\n"
                "-THB 991.59\n"
                "THB 6.76\n"
                "THB 0.00\n"
                "-THB 984.83\n"
                "Google Cloud\n"
                "Summary for Nov 1, 2026-Nov 30, 2026\n"
                "Starting balance as of Nov 1, 2026\n"
                "Total new activity\n"
                "Total payments received\n"
                "Ending balance in THB\n"
                "This is not a bill.",
                "Statement\nPage 2 of 2\n"
                "Use the Google Cloud Platform cost table to view detailed usage data.",
            ],
        )
        parsed_stmt = parse_gcp_pdf(prepaid_stmt)
        self.assertTrue(parsed_stmt["is_statement"])
        self.assertEqual(parsed_stmt["total_payments_thb"], 0.0)
        self.assertEqual(parsed_stmt["payments"], [])

        legacy_inv = make_pdf(
            self.base / "gcp_legacy.pdf",
            [
                "Page 1 of 2\n"
                "Invoice\n"
                "Invoice number: 5500000001\n"
                "May 31, 2026\n"
                "01AAAA-BBBBBB-CCCCCC\n"
                "CHF 59.81\n"
                "Google Cloud\n"
                "Total in CHF\n"
                "Subtotal in CHF\n"
                "CHF 55.33\n"
                "VAT (8.1%)\n"
                "CHF 4.48\n"
                "Total in CHF\n"
                "You will be automatically charged for any amount due."
            ],
        )
        parsed_inv = parse_gcp_pdf(legacy_inv)
        self.assertFalse(parsed_inv["is_statement"])
        self.assertIsNone(parsed_inv["total_payments_thb"])
        self.assertAlmostEqual(parsed_inv["first_amount"], 59.81)


if __name__ == "__main__":
    unittest.main()
