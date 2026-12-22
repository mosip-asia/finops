from __future__ import annotations

import io
import json
import pathlib
import tempfile
import unittest
from collections.abc import Sequence
from typing import Any
from unittest import mock

from google.auth.exceptions import DefaultCredentialsError

from finops import drive
from finops.config import Workspace
from tests.helpers import make_settings


class _FakeRequest:
    def __init__(self, response: Any = None, data: bytes = b"") -> None:
        self._response = response
        self._data = data
        self.uri = "https://example.org/fake"

    def execute(self) -> Any:
        return self._response


class _FakeFilesResource:
    def __init__(self, pages: Sequence[dict[str, Any]] | None = None) -> None:
        self.pages = list(pages or [])
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.download_bytes = b"hello drive"
        self.update_error: Exception | None = None

    def list(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("list", kwargs))
        if not self.pages:
            return _FakeRequest({"files": []})
        return _FakeRequest(self.pages.pop(0))

    def create(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("create", kwargs))
        return _FakeRequest({"id": "CREATED_1", "modifiedTime": "2026-10-05T00:00:00Z"})

    def update(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("update", kwargs))
        if self.update_error is not None:
            raise self.update_error
        return _FakeRequest({"id": kwargs["fileId"], "modifiedTime": "2026-10-06T00:00:00Z"})

    def copy(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("copy", kwargs))
        return _FakeRequest({"id": "COPIED_1", "modifiedTime": "2026-10-07T00:00:00Z"})

    def get_media(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(("get_media", kwargs))
        return _FakeRequest(data=self.download_bytes)


class _FakePermissionsResource:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error: Exception | None = None

    def create(self, **kwargs: Any) -> _FakeRequest:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return _FakeRequest({"id": "PERM_1"})


class _FakeService:
    def __init__(
        self,
        files_res: _FakeFilesResource,
        perms_res: _FakePermissionsResource | None = None,
    ) -> None:
        self._files = files_res
        self._perms = perms_res or _FakePermissionsResource()

    def files(self) -> _FakeFilesResource:
        return self._files

    def permissions(self) -> _FakePermissionsResource:
        return self._perms


class TestDriveClientAndAuth(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Workspace.from_root(pathlib.Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_list_folder_items_paginates_and_supports_all_drives(self) -> None:
        files_res = _FakeFilesResource(
            pages=[
                {"files": [{"id": "1", "name": "a.pdf"}], "nextPageToken": "TOK2"},
                {"files": [{"id": "2", "name": "b.pdf"}]},
            ]
        )
        client = drive.DriveClient(_FakeService(files_res))
        items = client.list_folder_items("ROOT")
        self.assertEqual([it["id"] for it in items], ["1", "2"])
        self.assertEqual(len(files_res.calls), 2)
        for _, kwargs in files_res.calls:
            self.assertTrue(kwargs["supportsAllDrives"])
            self.assertTrue(kwargs["includeItemsFromAllDrives"])
        self.assertEqual(files_res.calls[1][1]["pageToken"], "TOK2")

    def test_upload_converts_xlsx_to_sheet_and_update_is_in_place(self) -> None:
        xlsx = self.ws.root / "FinOps_Ledger.xlsx"
        xlsx.write_bytes(b"PK-fake-xlsx")
        files_res = _FakeFilesResource()
        client = drive.DriveClient(_FakeService(files_res))

        created = client.upload_file(
            xlsx,
            "ROOT",
            name="FinOps Ledger",
            source_mime_type=drive.XLSX_MIME,
            target_mime_type=drive.SHEET_MIME,
        )
        self.assertEqual(created["id"], "CREATED_1")
        create_kwargs = files_res.calls[0][1]
        self.assertEqual(create_kwargs["body"]["name"], "FinOps Ledger")
        self.assertEqual(create_kwargs["body"]["parents"], ["ROOT"])
        self.assertEqual(create_kwargs["body"]["mimeType"], drive.SHEET_MIME)
        self.assertTrue(create_kwargs["supportsAllDrives"])

        updated = client.update_file("SHEET_9", xlsx, source_mime_type=drive.XLSX_MIME)
        self.assertEqual(updated["id"], "SHEET_9")
        update_kwargs = files_res.calls[1][1]
        self.assertEqual(update_kwargs["fileId"], "SHEET_9")
        self.assertTrue(update_kwargs["supportsAllDrives"])

    def test_download_file_writes_destination(self) -> None:
        files_res = _FakeFilesResource()
        client = drive.DriveClient(_FakeService(files_res))
        dest = self.ws.root / "sub" / "out.pdf"

        class _FakeDownloader:
            def __init__(self, fh: io.BufferedWriter, _req: Any) -> None:
                self._fh = fh

            def next_chunk(self) -> tuple[None, bool]:
                self._fh.write(b"%PDF-1.4 fake")
                return None, True

        with mock.patch.object(drive, "MediaIoBaseDownload", _FakeDownloader):
            client.download_file("F1", dest)

        self.assertEqual(dest.read_bytes(), b"%PDF-1.4 fake")
        self.assertTrue(files_res.calls[0][1]["supportsAllDrives"])

    def test_load_credentials_missing_service_account_fails(self) -> None:
        settings = make_settings(service_account_file="missing-sa.json")
        with self.assertRaises(drive.DriveAuthError) as ctx:
            drive.load_credentials(self.ws, settings)
        self.assertIn("not found", str(ctx.exception))

    def test_load_credentials_refreshes_expired_oauth_token(self) -> None:
        token_path = self.ws.credentials_dir / "token.json"
        token_path.parent.mkdir(parents=True)
        token_path.write_text(json.dumps({"placeholder": True}), encoding="utf-8")

        fake_creds = mock.Mock()
        fake_creds.expired = True
        fake_creds.refresh_token = "fake-rt"
        fake_creds.valid = True
        fake_creds.to_json.return_value = json.dumps({"refreshed": True})

        with mock.patch.object(
            drive.Credentials, "from_authorized_user_file", return_value=fake_creds
        ):
            creds, source = drive.load_credentials(self.ws, make_settings())

        self.assertIs(creds, fake_creds)
        self.assertIn(".credentials/token.json", source)
        fake_creds.refresh.assert_called_once()
        self.assertEqual(json.loads(token_path.read_text(encoding="utf-8")), {"refreshed": True})

    def test_credentials_dir_auto_detects_service_account(self) -> None:
        sa_path = self.ws.credentials_dir / "credentials.json"
        sa_path.parent.mkdir(parents=True)
        sa_path.write_text(json.dumps({"type": "service_account"}), encoding="utf-8")
        fake_sa = mock.Mock()
        with mock.patch.object(
            drive.service_account.Credentials,
            "from_service_account_file",
            return_value=fake_sa,
        ) as mock_sa:
            creds, source = drive.load_credentials(self.ws, make_settings())
        self.assertIs(creds, fake_sa)
        self.assertIn(".credentials/credentials.json", source)
        mock_sa.assert_called_once()

    def test_single_file_dot_credentials_auto_detects_service_account(self) -> None:
        self.ws.credentials_dir.write_text(
            json.dumps({"type": "service_account"}), encoding="utf-8"
        )
        fake_sa = mock.Mock()
        with mock.patch.object(
            drive.service_account.Credentials,
            "from_service_account_file",
            return_value=fake_sa,
        ):
            creds, source = drive.load_credentials(self.ws, make_settings())
        self.assertIs(creds, fake_sa)
        self.assertIn(".credentials", source)

    def test_credentials_dir_oauth_client_prompts_login_and_autodetects_in_login(self) -> None:
        client_json = self.ws.credentials_dir / "client_secret_123.json"
        client_json.parent.mkdir(parents=True)
        client_json.write_text(json.dumps({"installed": {"client_id": "abc"}}), encoding="utf-8")

        with (
            mock.patch.object(
                drive.google.auth, "default", side_effect=DefaultCredentialsError("nope")
            ),
            self.assertRaises(drive.DriveAuthError) as ctx,
        ):
            drive.load_credentials(self.ws, make_settings())
        self.assertIn(".credentials/client_secret_123.json", str(ctx.exception))
        self.assertIn("uv run finops login", str(ctx.exception))

        fake_creds = mock.Mock()
        fake_creds.to_json.return_value = json.dumps({"saved": True})
        fake_flow = mock.Mock()
        fake_flow.run_local_server.return_value = fake_creds
        fake_client = mock.Mock()
        fake_client.get_authenticated_user.return_value = {"emailAddress": "op@example.org"}

        with (
            mock.patch.object(
                drive.InstalledAppFlow, "from_client_secrets_file", return_value=fake_flow
            ) as mock_from_file,
            mock.patch.object(drive.DriveClient, "from_credentials", return_value=fake_client),
        ):
            saved = drive.run_oauth_login(self.ws, make_settings())

        mock_from_file.assert_called_once_with(str(client_json), list(drive.DRIVE_SCOPES))
        self.assertEqual(saved, (self.ws.credentials_dir / "token.json").resolve())
        self.assertEqual(json.loads(saved.read_text(encoding="utf-8")), {"saved": True})

    def test_load_credentials_adc_fallback_and_missing_error(self) -> None:
        fake_adc = mock.Mock()
        with mock.patch.object(drive.google.auth, "default", return_value=(fake_adc, "my-proj")):
            creds, source = drive.load_credentials(self.ws, make_settings())
        self.assertIs(creds, fake_adc)
        self.assertIn("Application Default Credentials", source)

        with (
            mock.patch.object(
                drive.google.auth, "default", side_effect=DefaultCredentialsError("nope")
            ),
            self.assertRaises(drive.DriveAuthError) as ctx,
        ):
            drive.load_credentials(self.ws, make_settings())
        self.assertIn("uv run finops login", str(ctx.exception))

    def test_render_and_ensure_remote_readme(self) -> None:
        text = drive.render_drive_readme("https://github.com/mosip-asia/finops")
        self.assertIn("https://github.com/mosip-asia/finops", text)
        self.assertIn("Promissory_Notes", text)
        self.assertIn("receipts/", text)

        files_res = _FakeFilesResource()
        client = drive.DriveClient(_FakeService(files_res))
        # First call creates README.md
        created_id = client.ensure_remote_readme(
            "ROOT",
            [],
            repo_url="https://github.com/mosip-asia/finops",
        )
        self.assertEqual(created_id, "CREATED_1")
        self.assertEqual(files_res.calls[0][0], "create")
        self.assertEqual(files_res.calls[0][1]["body"]["name"], "README.md")

        # Second call updates existing README.md in-place
        updated_id = client.ensure_remote_readme(
            "ROOT",
            [{"id": "RD1", "name": "README.md", "mimeType": "text/plain"}],
            repo_url="https://github.com/mosip-asia/finops",
        )
        self.assertEqual(updated_id, "RD1")
        self.assertEqual(files_res.calls[1][0], "update")
        self.assertEqual(files_res.calls[1][1]["fileId"], "RD1")

    def test_auto_transfer_ownership_on_create(self) -> None:
        from googleapiclient.errors import HttpError

        files_res = _FakeFilesResource()
        perms_res = _FakePermissionsResource()
        client = drive.DriveClient(
            _FakeService(files_res, perms_res),
            auto_owner_email="storage@example.org",
        )
        f_id = client.ensure_folder("receipts", "ROOT")
        s_id = client.create_spreadsheet("Ledger", "ROOT")
        tmp_file = self.ws.root / "r.pdf"
        tmp_file.write_bytes(b"%PDF")
        u_res = client.upload_file(tmp_file, "ROOT")

        self.assertEqual([c["fileId"] for c in perms_res.calls], [f_id, s_id, u_res["id"]])
        for call in perms_res.calls:
            self.assertEqual(
                call["body"],
                {"role": "owner", "type": "user", "emailAddress": "storage@example.org"},
            )
            self.assertTrue(call["transferOwnership"])
            self.assertFalse(call["moveToNewOwnersRoot"])
            self.assertTrue(call["sendNotificationEmail"])

        # HttpError during auto-transfer logs warning and does not abort upload.
        resp = type("Resp", (), {"status": 403, "reason": "Forbidden"})()
        perms_res.error = HttpError(resp, b'{"error":{"message":"cannot transfer"}}')
        res2 = client.upload_file(tmp_file, "ROOT")
        self.assertEqual(res2["id"], "CREATED_1")

    def test_resolve_transfer_owner_rules(self) -> None:
        def make_client(root_info: dict[str, Any], me_email: str) -> Any:
            c = mock.Mock()
            c.get_file_info.return_value = root_info
            c.get_authenticated_user.return_value = {"emailAddress": me_email}
            return c

        base_root = {"id": "ROOT", "owners": [{"emailAddress": "storage@example.org"}]}
        # Auto-detect same domain
        self.assertEqual(
            drive.resolve_transfer_owner(
                make_client(base_root, "op@example.org"), "ROOT", make_settings()
            ),
            "storage@example.org",
        )
        # Explicit override
        self.assertEqual(
            drive.resolve_transfer_owner(
                make_client(base_root, "op@example.org"),
                "ROOT",
                make_settings(drive_owner_email="central@example.org"),
            ),
            "central@example.org",
        )
        # Shared Drive skips transfer
        self.assertIsNone(
            drive.resolve_transfer_owner(
                make_client({**base_root, "driveId": "0A123"}, "op@example.org"),
                "ROOT",
                make_settings(),
            )
        )
        # Already owner skips transfer
        self.assertIsNone(
            drive.resolve_transfer_owner(
                make_client(base_root, "storage@example.org"), "ROOT", make_settings()
            )
        )
        # Cross-domain skips transfer
        self.assertIsNone(
            drive.resolve_transfer_owner(
                make_client(base_root, "user@example.net"), "ROOT", make_settings()
            )
        )
        # Disabled via setting skips transfer
        self.assertIsNone(
            drive.resolve_transfer_owner(
                make_client(base_root, "op@example.org"),
                "ROOT",
                make_settings(auto_transfer_ownership=False),
            )
        )

    def test_adopt_foreign_file_safety_invariants(self) -> None:
        from googleapiclient.errors import HttpError

        # 1. Happy path: copy -> transfer -> unlink
        files_res = _FakeFilesResource()
        perms_res = _FakePermissionsResource()
        client = drive.DriveClient(_FakeService(files_res, perms_res))
        copied, unlinked = client.adopt_foreign_file(
            "ORIG_1", "PARENT_1", "receipt.pdf", "storage@example.org"
        )
        self.assertEqual(copied["id"], "COPIED_1")
        self.assertTrue(unlinked)
        self.assertEqual([c[0] for c in files_res.calls], ["copy", "update"])
        self.assertEqual(files_res.calls[1][1]["removeParents"], "PARENT_1")
        self.assertEqual(perms_res.calls[0]["fileId"], "COPIED_1")

        # 2. Transfer failure MUST NOT unlink the original
        files_res2 = _FakeFilesResource()
        perms_res2 = _FakePermissionsResource()
        resp = type("Resp", (), {"status": 403, "reason": "Forbidden"})()
        perms_res2.error = HttpError(resp, b'{"error":{"message":"transfer denied"}}')
        client2 = drive.DriveClient(_FakeService(files_res2, perms_res2))
        with self.assertRaises(HttpError):
            client2.adopt_foreign_file("ORIG_2", "PARENT_2", "r.pdf", "storage@example.org")
        self.assertEqual([c[0] for c in files_res2.calls], ["copy"])

        # 3. Unlink failure returns (copied, False) without crashing
        files_res3 = _FakeFilesResource()
        files_res3.update_error = HttpError(resp, b'{"error":{"message":"unlink denied"}}')
        perms_res3 = _FakePermissionsResource()
        client3 = drive.DriveClient(_FakeService(files_res3, perms_res3))
        copied3, unlinked3 = client3.adopt_foreign_file(
            "ORIG_3", "PARENT_3", "r3.pdf", "storage@example.org"
        )
        self.assertEqual(copied3["id"], "COPIED_1")
        self.assertFalse(unlinked3)


if __name__ == "__main__":
    unittest.main()
