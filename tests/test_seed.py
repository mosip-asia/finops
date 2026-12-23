from __future__ import annotations

import pathlib
import tempfile
import unittest

from finops.config import (
    Workspace,
    load_historical_entries,
    load_promissory_notes,
    load_statement_rules,
    require_registry,
)
from finops.ledger import build_ledger_tables
from finops.seed import run_seed
from tests.helpers import make_settings


class TestSeed(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace.from_root(pathlib.Path(self.tmp.name))
        self.settings = make_settings()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_seed_creates_mirror_and_never_overwrites_env(self) -> None:
        (self.ws.root / ".env.example").write_text("FINOPS_CURRENCY=THB\n", encoding="utf-8")

        result = run_seed(self.ws, self.settings)
        self.assertEqual(len(result["created"]), 5)  # .env + 4 starter CSVs
        self.assertTrue((self.ws.receipts_dir / "cloud").is_dir())
        self.assertTrue((self.ws.receipts_dir / "github").is_dir())
        self.assertTrue((self.ws.receipts_dir / "zoom").is_dir())
        self.assertTrue((self.ws.receipts_dir / "subscriptions").is_dir())
        self.assertTrue(self.ws.card_proofs_dir.is_dir())
        self.assertTrue(self.ws.pn_requests_dir.is_dir())
        self.assertTrue(self.ws.pn_settlements_dir.is_dir())

        # Seeded files parse cleanly through all loaders & ledger table builder
        self.assertEqual(len(require_registry(self.ws, self.settings)["accounts"]), 4)
        self.assertEqual(len(load_promissory_notes(self.ws, self.settings)), 1)
        self.assertEqual(len(load_historical_entries(self.ws, self.settings)), 3)
        rules = load_statement_rules(self.ws)
        self.assertEqual(rules["EDC00001"]["note"], "Example note for an unmatched bank row")
        self.assertTrue(rules["EDC00002"]["ignore"])
        tables = build_ledger_tables(self.ws, self.settings)
        self.assertEqual(tables["record_count"], 3)

        # Re-running without --force preserves edits
        self.ws.env_path.write_text("FINOPS_CURRENCY=USD\n", encoding="utf-8")
        self.ws.statement_notes_path.write_text("ref_code,note\nEDC1,custom\n", encoding="utf-8")
        second = run_seed(self.ws, self.settings, force=False)
        self.assertEqual(second["created"], [])
        self.assertEqual(len(second["skipped"]), 5)
        custom_rules = load_statement_rules(self.ws)
        self.assertEqual(list(custom_rules.keys()), ["EDC1"])
        self.assertEqual(custom_rules["EDC1"]["note"], "custom")

        # Re-running with --force overwrites CSVs, NEVER overwrites .env
        third = run_seed(self.ws, self.settings, force=True)
        self.assertEqual(len(third["created"]), 4)
        self.assertEqual(third["skipped"], [self.ws.env_path])
        self.assertEqual(self.ws.env_path.read_text(encoding="utf-8"), "FINOPS_CURRENCY=USD\n")
        self.assertIn("EDC00001", load_statement_rules(self.ws))


if __name__ == "__main__":
    unittest.main()
