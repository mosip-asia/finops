from __future__ import annotations

import json
import pathlib
import subprocess
import tempfile
import unittest

from finops.config import Workspace
from finops.leaks import collect_local_secrets, is_forbidden_path, run_leak_check, scan_text
from tests.helpers import write_csv


class TestLeaks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace.from_root(pathlib.Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_is_forbidden_path(self) -> None:
        self.assertIsNotNone(is_forbidden_path(".env"))
        self.assertIsNotNone(is_forbidden_path("config/registry.csv"))
        self.assertIsNotNone(is_forbidden_path("config/registry.yaml"))
        self.assertIsNotNone(is_forbidden_path("drive_state.json"))
        self.assertIsNotNone(is_forbidden_path(".finops-root.json"))
        self.assertIsNotNone(is_forbidden_path(".credentials"))
        self.assertIsNotNone(is_forbidden_path(".credentials/credentials.json"))
        self.assertIsNotNone(is_forbidden_path(".credentials/token.json"))
        self.assertIsNotNone(is_forbidden_path(".finops-token.json"))
        self.assertIsNotNone(is_forbidden_path("token.json"))
        self.assertIsNotNone(is_forbidden_path("client_secret_abc.json"))
        self.assertIsNotNone(is_forbidden_path("oauth_client.json"))
        self.assertIsNotNone(is_forbidden_path("data/receipts/cloud/a.pdf"))
        self.assertIsNotNone(is_forbidden_path("out/FinOps_Ledger.xlsx"))
        self.assertIsNotNone(is_forbidden_path("receipt.png"))

        self.assertIsNotNone(is_forbidden_path("config/registry.example.csv"))
        self.assertIsNone(is_forbidden_path(".env.example"))
        self.assertIsNone(is_forbidden_path("src/finops/cli.py"))
        self.assertIsNone(is_forbidden_path("README.md"))

    def test_collect_local_secrets_and_scan_text(self) -> None:
        fake_email = "alice@" + "real-org.test"
        self.ws.env_path.write_text(
            f"FINOPS_GDRIVE_ACCOUNT={fake_email}\nFINOPS_DRIVE_ROOT_ID=1RealFolderIdXYZ12345\n",
            encoding="utf-8",
        )
        self.ws.drive_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.ws.drive_state_path.write_text(
            json.dumps(
                {
                    "folders": {"root": "1RealFolderIdXYZ12345"},
                    "sheet_id": "1RealSheet98765",
                    "registry_sheet_id": "1RealRegSheet54321",
                }
            ),
            encoding="utf-8",
        )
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
                    "9999-8888-7777-6666",
                    "01FEDC-BA9876-543210",
                    "gcp",
                    "RealProj",
                    "THB",
                    "2026-01",
                    "",
                    "G1",
                    "BL-1",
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
                    "BL-2",
                    "",
                    "zoom",
                ],
            ],
        )

        fake_refresh = "fake-refresh-" + "token-99999"
        fake_client_sec = "fake-client-" + "secret-88888"
        cred_tok = self.ws.credentials_dir / "token.json"
        cred_tok.parent.mkdir(parents=True)
        cred_tok.write_text(
            json.dumps({"refresh_token": fake_refresh, "client_secret": fake_client_sec}),
            encoding="utf-8",
        )

        secrets = collect_local_secrets(self.ws)
        self.assertIn(fake_email, secrets)
        self.assertIn(fake_refresh, secrets)
        self.assertIn(fake_client_sec, secrets)
        self.assertIn("1RealFolderIdXYZ12345", secrets)
        self.assertIn("1RealSheet98765", secrets)
        self.assertIn("1RealRegSheet54321", secrets)
        self.assertIn("9999-8888-7777-6666", secrets)
        self.assertNotIn("saas-zoom", secrets)

        # Clean placeholders pass
        clean = "contact you@example.org or 1111-2222-3333-4444"
        self.assertEqual(scan_text("README.md", clean, secrets), [])

        # Leaked values & patterns are caught without echoing raw secret
        bad_email = "bob@" + "corp.invalid"
        bad_key = "-----BEGIN " + "RSA PRIVATE KEY-----"
        bad_refresh = "1//" + "A" * 30
        bad_secret = '"client_' + 'secret": "GOCSPX-' + 'fake1234567890"'
        bad = f"id=1RealFolderIdXYZ12345 email={bad_email}\n{bad_key}\n{bad_refresh}\n{bad_secret}"
        hits = scan_text("README.md", bad, secrets)
        self.assertTrue(any("drive_state.json" in h or ".env" in h for h in hits))
        self.assertTrue(any("@corp.invalid" in h for h in hits))
        self.assertTrue(any("private key" in h for h in hits))
        self.assertTrue(any("refresh token" in h for h in hits))
        self.assertTrue(any("client_secret" in h for h in hits))
        self.assertTrue(all("1RealFolderIdXYZ12345" not in h for h in hits))

    def test_run_leak_check_staged_in_temp_git_repo(self) -> None:
        subprocess.run(["git", "init"], cwd=self.ws.root, check=True, capture_output=True)
        good_file = self.ws.root / "README.md"
        good_file.write_text("Owner: admin@example.org\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=self.ws.root, check=True)
        self.assertEqual(run_leak_check(self.ws, staged_only=True), [])

        bad_file = self.ws.root / "notes.md"
        bad_file.write_text("Contact: " + "person@" + "real-company.org\n", encoding="utf-8")
        subprocess.run(["git", "add", "notes.md"], cwd=self.ws.root, check=True)
        hits = run_leak_check(self.ws, staged_only=True)
        self.assertEqual(len(hits), 1)
        self.assertIn("notes.md", hits[0])


if __name__ == "__main__":
    unittest.main()
