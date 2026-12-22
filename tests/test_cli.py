from __future__ import annotations

import pathlib
import tempfile
import unittest

from click.testing import CliRunner

from finops.cli import cli
from tests.helpers import write_csv


class TestCli(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()

    def test_help_pages(self) -> None:
        top = self.runner.invoke(cli, ["--help"])
        self.assertEqual(top.exit_code, 0)
        for cmd in (
            "login",
            "seed",
            "doctor",
            "check",
            "check-leaks",
            "status",
            "pull-drive",
            "parse",
            "register",
            "build-report",
            "push-drive",
            "upload-drive",
            "sync",
            "transfer-ownership",
        ):
            self.assertIn(cmd, top.output)
        self.assertNotIn("build-sheet", top.output)

        self.assertEqual(self.runner.invoke(cli, ["login", "--help"]).exit_code, 0)
        self.assertEqual(self.runner.invoke(cli, ["seed", "--help"]).exit_code, 0)
        transfer_help = self.runner.invoke(cli, ["transfer-ownership", "--help"])
        self.assertEqual(transfer_help.exit_code, 0)
        self.assertIn("--adopt", transfer_help.output)
        self.assertEqual(self.runner.invoke(cli, ["parse", "--help"]).exit_code, 0)
        self.assertEqual(self.runner.invoke(cli, ["register", "--help"]).exit_code, 0)
        doctor_help = self.runner.invoke(cli, ["doctor", "--help"])
        self.assertEqual(doctor_help.exit_code, 0)
        self.assertNotIn("--account", doctor_help.output)
        push_help = self.runner.invoke(cli, ["push-drive", "--help"])
        self.assertEqual(push_help.exit_code, 0)
        self.assertNotIn("--account", push_help.output)

    def test_parse_via_finops_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = pathlib.Path(tmpdir)
            write_csv(
                root / "config" / "registry.csv",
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
                        "Core",
                        "THB",
                        "2026-01",
                        "",
                        "G1",
                        "BL-1: Infra",
                        "",
                        "",
                    ]
                ],
            )
            write_csv(
                root / "config" / "historical.csv",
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
                        "2026-10-31",
                        "1111-2222-3333-4444",
                        "gcp",
                        "sample.pdf",
                        "",
                        "123.45",
                        "THB",
                        "123.45",
                        "Card",
                        "pending",
                        "",
                    ]
                ],
            )
            env = {"FINOPS_HOME": str(root), "FINOPS_CURRENCY": "THB"}
            res_parse = self.runner.invoke(cli, ["parse", "--month", "2026-10"], env=env)
            self.assertEqual(res_parse.exit_code, 0, msg=res_parse.output)
            self.assertIn("123.45 THB", res_parse.output)
            self.assertNotIn("\x1b[", res_parse.output)

            res_color = self.runner.invoke(
                cli, ["parse", "--month", "2026-10"], env=env, color=True
            )
            self.assertEqual(res_color.exit_code, 0, msg=res_color.output)
            self.assertIn("\x1b[", res_color.output)
            self.assertTrue((root / "data" / "FinOps_Ledger" / "reconciliation.json").exists())

    def test_seed_then_parse_via_finops_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {"FINOPS_HOME": tmpdir, "FINOPS_CURRENCY": "THB"}
            res_seed = self.runner.invoke(cli, ["seed"], env=env)
            self.assertEqual(res_seed.exit_code, 0, msg=res_seed.output)
            res_parse = self.runner.invoke(cli, ["parse", "--month", "2026-01"], env=env)
            self.assertEqual(res_parse.exit_code, 0, msg=res_parse.output)
            self.assertIn("Reconciled 3 invoice records", res_parse.output)


if __name__ == "__main__":
    unittest.main()
