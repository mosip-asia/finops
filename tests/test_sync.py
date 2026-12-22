from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from typing import Any
from unittest import mock

from finops import doctor, drive, sync
from finops.config import Workspace, read_csv_rows
from tests.helpers import make_settings


class _FakeDriveClient:
    """In-memory DriveClient stand-in for sync and doctor tests."""

    def __init__(
        self,
        tree: dict[str, list[dict[str, Any]]],
        contents: dict[str, bytes],
        *,
        user_email: str = "op@example.org",
        owner_email: str = "storage@example.org",
        caps: dict[str, bool] | None = None,
        auth_source: str = "OAuth token (.credentials/token.json)",
    ) -> None:
        self.tree = tree
        self.contents = contents
        self.user_email = user_email
        self.owner_email = owner_email
        self.caps = caps or {"canAddChildren": True, "canEdit": True}
        self.auth_source = auth_source
        self.credentials = object()
        self.auto_owner_email: str | None = None
        self.transferred: list[tuple[str, str]] = []
        self.adopted: list[tuple[str, str, str, str]] = []
        self.uploads: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.created_sheets: list[tuple[str, str]] = []
        self.next_id = 1

    def get_authenticated_user(self) -> dict[str, str]:
        return {"emailAddress": self.user_email, "displayName": "Operator"}

    def transfer_ownership(self, file_id: str, new_owner_email: str) -> None:
        self.transferred.append((file_id, new_owner_email))

    def adopt_foreign_file(
        self,
        file_id: str,
        parent_id: str,
        name: str,
        new_owner_email: str,
    ) -> tuple[dict[str, str], bool]:
        new_id = f"ADOPTED_{file_id}"
        self.adopted.append((file_id, parent_id, name, new_owner_email))
        return {"id": new_id, "modifiedTime": "2026-10-08T00:00:00Z"}, True

    def get_file_info(self, file_id: str) -> dict[str, Any]:
        for items in self.tree.values():
            for it in items:
                if it["id"] == file_id:
                    return it
        return {
            "id": file_id,
            "name": "finops",
            "mimeType": drive.FOLDER_MIME,
            "owners": [{"emailAddress": self.owner_email}],
            "capabilities": self.caps,
        }

    def get_remote_modified_time(self, file_id: str) -> str:
        return str(self.get_file_info(file_id).get("modifiedTime", ""))

    def list_folder_items(self, folder_id: str | None = None) -> list[dict[str, Any]]:
        return list(self.tree.get(folder_id or "root", []))

    def find_child_id(
        self,
        parent_id: str | None,
        name: str,
        is_folder: bool | None = None,
    ) -> str | None:
        for it in self.list_folder_items(parent_id):
            if it.get("name") != name:
                continue
            if is_folder is True and not drive.is_folder_item(it):
                continue
            if is_folder is False and drive.is_folder_item(it):
                continue
            fid = it.get("id")
            if isinstance(fid, str):
                return fid
        return None

    def ensure_folder(self, name: str, parent_id: str | None = None) -> str:
        existing = self.find_child_id(parent_id, name, is_folder=True)
        if existing:
            return existing
        fid = f"NEW_DIR_{self.next_id}"
        self.next_id += 1
        self.tree.setdefault(parent_id or "root", []).append(
            {"id": fid, "name": name, "mimeType": drive.FOLDER_MIME}
        )
        return fid

    def ensure_folder_path(
        self,
        base_folder_id: str,
        rel_parts: list[str],
        folder_cache: dict[str, str],
    ) -> str:
        current_id = base_folder_id
        prefix = ""
        for part in rel_parts:
            prefix = f"{prefix}/{part}" if prefix else part
            if prefix in folder_cache:
                current_id = folder_cache[prefix]
            else:
                current_id = self.ensure_folder(part, current_id)
                folder_cache[prefix] = current_id
        return current_id

    def create_spreadsheet(self, name: str, parent_id: str) -> str:
        fid = f"NEW_SHEET_{self.next_id}"
        self.next_id += 1
        self.created_sheets.append((name, parent_id))
        return fid

    def download_file(self, file_id: str, dest_path: pathlib.Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.contents[file_id])

    def upload_file(
        self,
        local_path: pathlib.Path,
        parent_id: str,
        *,
        name: str | None = None,
        source_mime_type: str | None = None,
        target_mime_type: str | None = None,
    ) -> dict[str, str]:
        fid = f"NEW_FILE_{self.next_id}"
        self.next_id += 1
        self.uploads.append(
            {
                "id": fid,
                "parent_id": parent_id,
                "name": name or local_path.name,
                "source_mime_type": source_mime_type,
                "target_mime_type": target_mime_type,
            }
        )
        return {"id": fid, "modifiedTime": "2026-10-04T00:00:00Z"}

    def update_file(
        self,
        file_id: str,
        local_path: pathlib.Path,
        *,
        source_mime_type: str | None = None,
    ) -> dict[str, str]:
        self.updates.append(
            {
                "id": file_id,
                "path": str(local_path),
                "source_mime_type": source_mime_type,
            }
        )
        return {"id": file_id, "modifiedTime": "2026-10-04T00:00:00Z"}

    def list_drive_tree_files(
        self,
        folder_id: str,
        prefix: str = "",
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        files_out: dict[str, dict[str, Any]] = {}
        folders_out: dict[str, str] = {}
        for it in self.list_folder_items(folder_id):
            name, fid = it["name"], it["id"]
            rel = f"{prefix}/{name}" if prefix else name
            if drive.is_folder_item(it):
                folders_out[rel] = fid
                sub_f, sub_d = self.list_drive_tree_files(fid, rel)
                files_out.update(sub_f)
                folders_out.update(sub_d)
            else:
                owners_raw = it.get("owners") or []
                owner_emails = [
                    str(o.get("emailAddress", "")).strip()
                    for o in owners_raw
                    if isinstance(o, dict) and str(o.get("emailAddress", "")).strip()
                ]
                files_out[rel] = {
                    "id": fid,
                    "name": name,
                    "parent_id": folder_id,
                    "modifiedTime": str(it.get("modifiedTime", "")),
                    "mimeType": str(it.get("mimeType", "")),
                    "ownedByMe": bool(it.get("ownedByMe", False)),
                    "owners": owner_emails,
                }
        return files_out, folders_out

    def read_remote_marker(
        self,
        root_items: list[dict[str, Any]],
    ) -> tuple[str, dict[str, Any] | None]:
        marker_item = next(
            (
                it
                for it in root_items
                if not drive.is_folder_item(it) and it.get("name") == ".finops-root.json"
            ),
            None,
        )
        if marker_item is not None:
            raw = self.contents.get(marker_item["id"], b"")
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict) and data.get("app") == "finops":
                return "valid", data
            return "invalid", None
        if not root_items:
            return "empty", None
        known = {"_config", "receipts", "statements", "pn"}
        if any(drive.is_folder_item(it) and it.get("name") in known for it in root_items):
            return "legacy_finops", None
        return "unrelated", None

    def ensure_remote_marker(
        self,
        root_id: str,
        root_items: list[dict[str, Any]],
    ) -> str | None:
        for it in root_items:
            if not drive.is_folder_item(it) and it.get("name") == ".finops-root.json":
                return it["id"]
        res = self.upload_file(
            pathlib.Path(".finops-root.json"),
            root_id,
            name=".finops-root.json",
            source_mime_type="application/json",
        )
        return res["id"]

    def ensure_remote_readme(
        self,
        root_id: str,
        root_items: list[dict[str, Any]],
        *,
        repo_url: str,
        sheet_name: str = "FinOps Ledger",
    ) -> str:
        _ = (repo_url, sheet_name)
        for it in root_items:
            if not drive.is_folder_item(it) and it.get("name") == "README.md":
                self.update_file(it["id"], pathlib.Path("README.md"), source_mime_type="text/plain")
                return it["id"]
        res = self.upload_file(
            pathlib.Path("README.md"),
            root_id,
            name="README.md",
            source_mime_type="text/plain",
        )
        return res["id"]


class _FakeSheetsClient:
    """Multi-spreadsheet in-memory SheetsClient stand-in for sync and doctor tests."""

    def __init__(self, books: dict[str, dict[str, list[list[Any]]]] | None = None) -> None:
        self.books: dict[str, dict[str, list[list[Any]]]] = dict(books or {})
        self.tab_ids: dict[str, dict[str, int]] = {
            sid: {name: i + 1 for i, name in enumerate(tabs)} for sid, tabs in self.books.items()
        }
        self.replaced: list[tuple[str, str]] = []
        self.seeded: list[tuple[str, str]] = []
        self.refreshed_pn: list[tuple[str, int, str]] = []

    def get_spreadsheet_meta(self, spreadsheet_id: str) -> dict[str, Any]:
        title = "Registry" if spreadsheet_id == "REG_SHEET" else "FinOps Ledger"
        return {"title": title, "sheets": dict(self.tab_ids.get(spreadsheet_id, {}))}

    def read_tab_values(self, spreadsheet_id: str, tab_name: str) -> list[list[Any]]:
        return list(self.books.get(spreadsheet_id, {}).get(tab_name, []))

    def ensure_tabs(self, spreadsheet_id: str, tab_names: Any) -> dict[str, int]:
        tabs = self.tab_ids.setdefault(spreadsheet_id, {})
        for name in tab_names:
            if name not in tabs:
                tabs[name] = len(tabs) + 1
        return dict(tabs)

    def replace_tab(
        self,
        spreadsheet_id: str,
        tab_name: str,
        _sheet_id: int,
        rows: list[list[Any]],
        **_kwargs: Any,
    ) -> None:
        self.replaced.append((spreadsheet_id, tab_name))
        self.books.setdefault(spreadsheet_id, {})[tab_name] = rows

    def seed_live_tab_if_empty(
        self,
        spreadsheet_id: str,
        tab_name: str,
        _sheet_id: int,
        headers: Any,
        seed_rows: list[list[Any]],
        **_kwargs: Any,
    ) -> bool:
        existing = self.books.setdefault(spreadsheet_id, {}).get(tab_name, [])
        if len(existing) > 1:
            return False
        self.seeded.append((spreadsheet_id, tab_name))
        self.books[spreadsheet_id][tab_name] = [list(headers), *seed_rows]
        return True

    def refresh_pn_formulas(
        self,
        spreadsheet_id: str,
        last_inv_row: int,
        currency: str,
    ) -> int:
        self.refreshed_pn.append((spreadsheet_id, last_inv_row, currency))
        return max(0, len(self.books.get(spreadsheet_id, {}).get("Promissory_Notes", [])) - 1)


class TestSyncAndDoctor(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace.from_root(pathlib.Path(self.tmp.name))
        self.settings = make_settings()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_status_pull_registry_and_ledger_sheets_and_push(self) -> None:
        self.ws.pn_settlements_dir.mkdir(parents=True)
        remote_contents: dict[str, bytes] = {
            "F_ZOOM": b"%PDF-1.4 v1",
            "F_STMT": b"%PDF-1.4 stmt",
        }
        fake_tree: dict[str, list[dict[str, Any]]] = {
            "ROOT": [
                {"id": "CFG", "name": "_config", "mimeType": drive.FOLDER_MIME},
                {"id": "REC", "name": "receipts", "mimeType": drive.FOLDER_MIME},
                {"id": "STMT", "name": "statements", "mimeType": drive.FOLDER_MIME},
                {"id": "PN", "name": "pn", "mimeType": drive.FOLDER_MIME},
                {"id": "SHEET1", "name": "FinOps Ledger", "mimeType": drive.SHEET_MIME},
            ],
            "CFG": [
                {"id": "REG_SHEET", "name": "Registry", "mimeType": drive.SHEET_MIME},
            ],
            "REC": [{"id": "ZOOM_D", "name": "zoom", "mimeType": drive.FOLDER_MIME}],
            "ZOOM_D": [
                {
                    "id": "F_ZOOM",
                    "name": "z1.pdf",
                    "mimeType": "application/pdf",
                    "modifiedTime": "2026-10-01T00:00:00Z",
                }
            ],
            "STMT": [
                {
                    "id": "F_STMT",
                    "name": "kbank.pdf",
                    "mimeType": "application/pdf",
                    "modifiedTime": "2026-10-01T00:00:00Z",
                }
            ],
            "PN": [
                {"id": "PN_REQ", "name": "requests", "mimeType": drive.FOLDER_MIME},
                {"id": "PN_SET", "name": "settlements", "mimeType": drive.FOLDER_MIME},
            ],
            "PN_REQ": [],
            "PN_SET": [],
        }
        fake_client: Any = _FakeDriveClient(fake_tree, remote_contents)
        fake_sheets: Any = _FakeSheetsClient(
            {
                "REG_SHEET": {
                    "Registry": [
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
                            "1111",
                            "01AAAA",
                            "gcp",
                            "Core",
                            "THB",
                            "2026-01",
                            "",
                            "G1",
                            "BL-1",
                            "",
                            "google",
                        ],
                    ]
                },
                "SHEET1": {
                    "Promissory_Notes": [
                        ["PN_ID", "Month", "Grant", "Budget_Line", "PN_Received_THB", "Status"],
                        ["PN-LIVE", "2026-10", "G1", "ALL", 70000, "Open"],
                    ],
                    "Historical": [
                        ["month", "invoice_file", "paid_thb"],
                        ["2026-09", "hist.pdf", 250.0],
                    ],
                    "Statement_Notes": [
                        ["ref_code", "note"],
                        ["EDC55555", "Note from Sheet"],
                    ],
                },
            }
        )
        fake_tables = {
            "record_count": 1,
            "last_inv_row": 2,
            "invoices_rows": [["month"], ["2026-10"]],
            "monthly_rows": [["Month", "Total (THB)", "MoM Change %"], ["2026-10", 100, ""]],
            "monthly_meta": {"total_col_idx": 2, "mom_col_idx": 3},
            "registry_rows": [["account_id"], ["1111"]],
            "pn_headers": ["PN_ID"],
            "pn_seed_rows": [],
            "historical_headers": ["month"],
            "historical_seed_rows": [],
            "statement_notes_headers": ["ref_code", "note"],
            "statement_notes_seed_rows": [],
        }

        with mock.patch.object(sync, "build_ledger_tables", return_value=fake_tables):
            # 1. Pull syncs _config/Registry Sheet + FinOps Ledger live tabs + raw PDFs
            sync.run_pull_drive(
                self.ws,
                self.settings,
                root_id="ROOT",
                client=fake_client,
                sheets_client=fake_sheets,
            )
            self.assertEqual(
                (self.ws.receipts_dir / "zoom" / "z1.pdf").read_bytes(), b"%PDF-1.4 v1"
            )
            self.assertEqual(read_csv_rows(self.ws.registry_path)[0]["project"], "Core")
            self.assertEqual(read_csv_rows(self.ws.promissory_notes_path)[0]["pn_id"], "PN-LIVE")
            self.assertEqual(read_csv_rows(self.ws.historical_path)[0]["invoice_file"], "hist.pdf")
            self.assertEqual(read_csv_rows(self.ws.statement_notes_path)[0]["ref_code"], "EDC55555")
            state = json.loads(self.ws.drive_state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["registry_sheet_id"], "REG_SHEET")
            self.assertEqual(state["sheet_id"], "SHEET1")

            # 2. Remote modifiedTime update on z1.pdf -> pull automatically re-downloads
            fake_tree["ZOOM_D"][0]["modifiedTime"] = "2026-10-02T00:00:00Z"
            remote_contents["F_ZOOM"] = b"%PDF-1.4 v2"
            sync.run_status(self.ws, self.settings, root_id="ROOT", client=fake_client)
            sync.run_pull_drive(
                self.ws,
                self.settings,
                root_id="ROOT",
                client=fake_client,
                sheets_client=fake_sheets,
            )
            self.assertEqual(
                (self.ws.receipts_dir / "zoom" / "z1.pdf").read_bytes(), b"%PDF-1.4 v2"
            )

            # 3. Push preserves human-edited Registry & Ledger live rows, updates computed tabs,
            #    refreshes PN formulas, writes README.md + marker, uploads Settlement PDF.
            (self.ws.pn_settlements_dir / "2026-10-G1-Settlement.pdf").write_bytes(b"%PDF-1.4 set")
            sync.run_push_drive(
                self.ws,
                self.settings,
                root_id="ROOT",
                client=fake_client,
                sheets_client=fake_sheets,
            )
            self.assertEqual(
                fake_sheets.replaced,
                [("SHEET1", "Invoices"), ("SHEET1", "Monthly_Summary"), ("SHEET1", "Registry")],
            )
            self.assertEqual(fake_sheets.seeded, [])  # neither Registry nor live tabs overwritten!
            self.assertEqual(fake_sheets.refreshed_pn, [("SHEET1", 2, "THB")])
            upload_names = [u["name"] for u in fake_client.uploads]
            self.assertNotIn("registry.csv", upload_names)
            self.assertIn("README.md", upload_names)
            self.assertIn("2026-10-G1-Settlement.pdf", upload_names)
            self.assertEqual(fake_client.auto_owner_email, "storage@example.org")

    def test_transfer_ownership_command_dry_run_and_live(self) -> None:
        fake_tree: dict[str, list[dict[str, Any]]] = {
            "ROOT": [
                {
                    "id": "REC",
                    "name": "receipts",
                    "mimeType": drive.FOLDER_MIME,
                    "ownedByMe": True,
                    "owners": [{"emailAddress": "op@example.org"}],
                },
                {
                    "id": "OLD_OK",
                    "name": "README.md",
                    "mimeType": "text/plain",
                    "ownedByMe": False,
                    "owners": [{"emailAddress": "storage@example.org"}],
                },
            ],
            "REC": [
                {
                    "id": "F1",
                    "name": "inv.pdf",
                    "mimeType": "application/pdf",
                    "ownedByMe": True,
                    "owners": [{"emailAddress": "op@example.org"}],
                },
            ],
        }
        fake_client: Any = _FakeDriveClient(fake_tree, {})
        dry_stats = sync.run_transfer_ownership(
            self.ws, self.settings, root_id="ROOT", dry_run=True, client=fake_client
        )
        self.assertEqual(
            dry_stats,
            {
                "transferred": 2,
                "adopted": 0,
                "already_owned": 1,
                "foreign_skipped": 0,
                "failed": 0,
            },
        )
        self.assertEqual(fake_client.transferred, [])

        live_stats = sync.run_transfer_ownership(
            self.ws, self.settings, root_id="ROOT", dry_run=False, client=fake_client
        )
        self.assertEqual(
            live_stats,
            {
                "transferred": 2,
                "adopted": 0,
                "already_owned": 1,
                "foreign_skipped": 0,
                "failed": 0,
            },
        )
        self.assertEqual(
            fake_client.transferred,
            [("REC", "storage@example.org"), ("F1", "storage@example.org")],
        )

    def test_foreign_owned_file_warn_and_adopt(self) -> None:
        self.ws.pn_settlements_dir.mkdir(parents=True)
        self.ws.drive_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.ws.drive_state_path.write_text(
            json.dumps(
                {
                    "folders": {"root": "ROOT"},
                    "files": {"receipts/zoom/team.pdf": {"id": "FOREIGN_F1", "url": "old"}},
                }
            ),
            encoding="utf-8",
        )
        fake_tree: dict[str, list[dict[str, Any]]] = {
            "ROOT": [
                {"id": "REC", "name": "receipts", "mimeType": drive.FOLDER_MIME},
                {"id": "SHEET1", "name": "FinOps Ledger", "mimeType": drive.SHEET_MIME},
                {
                    "id": "FOREIGN_DIR",
                    "name": "other_dir",
                    "mimeType": drive.FOLDER_MIME,
                    "ownedByMe": False,
                    "owners": [{"emailAddress": "teammate@example.org"}],
                },
            ],
            "REC": [{"id": "ZOOM_D", "name": "zoom", "mimeType": drive.FOLDER_MIME}],
            "ZOOM_D": [
                {
                    "id": "FOREIGN_F1",
                    "name": "team.pdf",
                    "mimeType": "application/pdf",
                    "ownedByMe": False,
                    "owners": [{"emailAddress": "teammate@example.org"}],
                },
            ],
            "FOREIGN_DIR": [],
        }
        fake_client: Any = _FakeDriveClient(fake_tree, {"FOREIGN_F1": b"%PDF-1.4 team"})

        # 1. Without --adopt: warns and skips both foreign file and foreign folder
        skip_stats = sync.run_transfer_ownership(
            self.ws, self.settings, root_id="ROOT", adopt=False, client=fake_client
        )
        self.assertEqual(skip_stats["foreign_skipped"], 2)
        self.assertEqual(fake_client.adopted, [])

        # 2. With --adopt --dry-run: previews receipt adoption, skips folder
        dry_adopt = sync.run_transfer_ownership(
            self.ws, self.settings, root_id="ROOT", adopt=True, dry_run=True, client=fake_client
        )
        self.assertEqual(dry_adopt["adopted"], 1)
        self.assertEqual(dry_adopt["foreign_skipped"], 1)
        self.assertEqual(fake_client.adopted, [])

        # 3. With --adopt live: adopts receipt, updates drive_state.json, skips folder
        live_adopt = sync.run_transfer_ownership(
            self.ws, self.settings, root_id="ROOT", adopt=True, dry_run=False, client=fake_client
        )
        self.assertEqual(live_adopt["adopted"], 1)
        self.assertEqual(live_adopt["foreign_skipped"], 1)
        self.assertEqual(
            fake_client.adopted,
            [("FOREIGN_F1", "ZOOM_D", "team.pdf", "storage@example.org")],
        )
        state = json.loads(self.ws.drive_state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["files"]["receipts/zoom/team.pdf"]["id"], "ADOPTED_FOREIGN_F1")

        # 4. push-drive auto-adopts foreign raw receipts and ignores Google Sheets
        fake_client.adopted.clear()
        fake_sheets: Any = _FakeSheetsClient({"SHEET1": {"Invoices": [], "Promissory_Notes": []}})
        fake_tables = {
            "record_count": 0,
            "last_inv_row": 2,
            "invoices_rows": [["month"]],
            "monthly_rows": [["Month", "Total (THB)", "MoM Change %"]],
            "monthly_meta": {"total_col_idx": 2, "mom_col_idx": 3},
            "registry_rows": [["account_id"]],
            "pn_headers": ["PN_ID"],
            "pn_seed_rows": [],
            "historical_headers": ["month"],
            "historical_seed_rows": [],
            "statement_notes_headers": ["ref_code", "note"],
            "statement_notes_seed_rows": [],
        }
        with mock.patch.object(sync, "build_ledger_tables", return_value=fake_tables):
            sync.run_push_drive(
                self.ws,
                self.settings,
                root_id="ROOT",
                skip_config=True,
                client=fake_client,
                sheets_client=fake_sheets,
            )
        self.assertEqual(
            fake_client.adopted,
            [("FOREIGN_F1", "ZOOM_D", "team.pdf", "storage@example.org")],
        )

    def test_doctor_and_wrong_folder_guard(self) -> None:
        self.ws.config_dir.mkdir(parents=True)
        self.ws.env_path.write_text("FINOPS_DRIVE_ROOT_ID=ROOT\n", encoding="utf-8")
        (self.ws.config_dir / "registry.csv").write_text("account_id,project\n", encoding="utf-8")
        self.ws.drive_state_path.parent.mkdir(parents=True, exist_ok=True)
        self.ws.drive_state_path.write_text(
            json.dumps({"folders": {"root": "ROOT"}}), encoding="utf-8"
        )

        marker_bytes = json.dumps({"app": "finops", "schema_version": 1}).encode("utf-8")
        fake_tree: dict[str, list[dict[str, Any]]] = {
            "ROOT": [
                {"id": "M1", "name": ".finops-root.json", "mimeType": "application/json"},
                {"id": "CFG", "name": "_config", "mimeType": drive.FOLDER_MIME},
                {"id": "SHEET1", "name": "FinOps Ledger", "mimeType": drive.SHEET_MIME},
            ],
            "CFG": [
                {"id": "REG_SHEET", "name": "Registry", "mimeType": drive.SHEET_MIME},
            ],
        }
        fake_client: Any = _FakeDriveClient(fake_tree, {"M1": marker_bytes})
        fake_sheets: Any = _FakeSheetsClient(
            {
                "REG_SHEET": {"Registry": []},
                "SHEET1": {"Invoices": [], "Promissory_Notes": []},
            }
        )

        # 1. Healthy setup passes (including both Sheets API checks)
        doctor.run_doctor(self.ws, self.settings, client=fake_client, sheets_client=fake_sheets)

        # 2. Missing auth fails doctor
        with (
            mock.patch.object(
                drive.DriveClient,
                "from_workspace",
                side_effect=drive.DriveAuthError("not signed in"),
            ),
            self.assertRaises(SystemExit),
        ):
            doctor.run_doctor(self.ws, self.settings)

        # 3. Read-only permission fails
        fake_client.caps = {"canAddChildren": False, "canEdit": False}
        with self.assertRaises(SystemExit):
            doctor.run_doctor(self.ws, self.settings, client=fake_client, sheets_client=fake_sheets)
        fake_client.caps = {"canAddChildren": True, "canEdit": True}

        # 4. Unrelated folder fails doctor AND blocks push-drive
        fake_tree["ROOT"] = [
            {"id": "X1", "name": "Family Photos", "mimeType": drive.FOLDER_MIME},
        ]
        with self.assertRaises(SystemExit):
            doctor.run_doctor(self.ws, self.settings, client=fake_client, sheets_client=fake_sheets)
        with self.assertRaises(SystemExit):
            sync.run_push_drive(
                self.ws,
                self.settings,
                root_id="ROOT",
                skip_config=True,
                client=fake_client,
                sheets_client=fake_sheets,
            )

        # 5. Empty folder passes doctor with warning
        fake_tree["ROOT"] = []
        doctor.run_doctor(self.ws, self.settings, client=fake_client, sheets_client=fake_sheets)

        # 6. Stale drive_state.json root mismatch fails doctor
        self.ws.drive_state_path.write_text(
            json.dumps({"folders": {"root": "OLD_ROOT"}}), encoding="utf-8"
        )
        with self.assertRaises(SystemExit):
            doctor.run_doctor(self.ws, self.settings, client=fake_client, sheets_client=fake_sheets)


if __name__ == "__main__":
    unittest.main()
