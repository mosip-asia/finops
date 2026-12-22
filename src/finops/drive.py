"""Pure-Python Google Drive API v3 client, auth helpers, and `.finops-root.json` marker."""

from __future__ import annotations

import datetime as dt
import json
import mimetypes
import os
import pathlib
import tempfile
from typing import Any

import click
import google.auth
from google.auth.exceptions import DefaultCredentialsError, RefreshError
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

from finops import console
from finops.config import (
    DRIVE_README_FILENAME,
    MARKER_APP,
    MARKER_FILENAME,
    MARKER_SCHEMA_VERSION,
    Settings,
    Workspace,
    resolve_workspace_path,
)

DRIVE_SCOPES = ("https://www.googleapis.com/auth/drive",)
FOLDER_MIME = "application/vnd.google-apps.folder"
SHEET_MIME = "application/vnd.google-apps.spreadsheet"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class DriveAuthError(RuntimeError):
    """Raised when Google Drive API credentials are missing, invalid, or expired."""


def is_folder_item(item: dict[str, Any]) -> bool:
    return "folder" in str(item.get("mimeType", "")).lower()


def format_http_error(exc: Exception) -> str:
    """Format a Google API HttpError (or generic exception) concisely."""
    if isinstance(exc, HttpError):
        status = getattr(exc.resp, "status", "unknown")
        reason = getattr(exc, "_get_reason", lambda: str(exc))()
        return f"HTTP {status}: {reason}"
    return str(exc)


def _guess_mime(local_path: pathlib.Path, explicit: str | None) -> str:
    if explicit:
        return explicit
    guessed, _ = mimetypes.guess_type(local_path.name)
    return guessed or "application/octet-stream"


def _write_token_file(path: pathlib.Path, creds: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.name == ".credentials":
        os.chmod(path.parent, 0o700)
    path.write_text(creds.to_json(), encoding="utf-8")
    os.chmod(path, 0o600)


def _read_json_dict(path: pathlib.Path) -> dict[str, Any] | None:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def _iter_credential_files(ws: Workspace) -> list[pathlib.Path]:
    """Return candidate JSON files from repo-root `.credentials` (file or directory)."""
    cred_root = ws.credentials_dir
    if cred_root.is_file():
        return [cred_root]
    if not cred_root.is_dir():
        return []
    priority = ("token.json", "credentials.json", "service_account.json", "client_secret.json")
    ordered: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    for name in priority:
        candidate = cred_root / name
        if candidate.is_file():
            ordered.append(candidate)
            seen.add(candidate.resolve())
    for candidate in sorted(cred_root.glob("*.json")):
        if candidate.is_file() and candidate.resolve() not in seen:
            ordered.append(candidate)
            seen.add(candidate.resolve())
    return ordered


def _format_rel(ws: Workspace, path: pathlib.Path) -> str:
    try:
        return path.resolve().relative_to(ws.root).as_posix()
    except ValueError:
        return path.name


def _load_oauth_token_file(token_path: pathlib.Path, label: str) -> tuple[Any, str]:
    creds = Credentials.from_authorized_user_file(str(token_path), scopes=list(DRIVE_SCOPES))
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise DriveAuthError(
                f"Saved OAuth token ({label}) failed to refresh ({exc}). "
                "Run `uv run finops login` to sign in again."
            ) from exc
        _write_token_file(token_path, creds)
    if creds.valid:
        return creds, f"OAuth token ({label})"
    raise DriveAuthError(
        f"Saved OAuth token ({label}) is invalid or expired. "
        "Run `uv run finops login` to sign in again."
    )


def _auth_help_message() -> str:
    return (
        "No Google Drive API credentials found. Configure ONE of:\n"
        "  1. Drop-in `.credentials/` folder: place OAuth client_secret*.json in `.credentials/` "
        "and run `uv run finops login` (saves `.credentials/token.json`), OR place a Service "
        "Account JSON in `.credentials/` (for Google Workspace Shared Drives)\n"
        "  2. Application Default Credentials: run "
        "`gcloud auth application-default login --scopes=https://www.googleapis.com/auth/drive`\n"
        "  3. Explicit paths: set FINOPS_OAUTH_CLIENT_FILE, FINOPS_SERVICE_ACCOUNT_FILE, or "
        "GOOGLE_APPLICATION_CREDENTIALS"
    )


def load_credentials(ws: Workspace, settings: Settings) -> tuple[Any, str]:
    """Load Google Drive API credentials and return `(creds, source_label)`."""
    if settings.service_account_file:
        sa_path = resolve_workspace_path(ws.root, settings.service_account_file)
        if not sa_path.is_file():
            raise DriveAuthError(f"Service account file not found: {sa_path}")
        creds = service_account.Credentials.from_service_account_file(
            str(sa_path),
            scopes=list(DRIVE_SCOPES),
        )
        return creds, f"service account ({_format_rel(ws, sa_path)})"

    token_path = resolve_workspace_path(ws.root, settings.token_file)
    checked_token: pathlib.Path | None = None
    if token_path.is_file():
        checked_token = token_path.resolve()
        return _load_oauth_token_file(token_path, _format_rel(ws, token_path))

    oauth_client_found: str | None = None
    for candidate in _iter_credential_files(ws):
        if checked_token is not None and candidate.resolve() == checked_token:
            continue
        data = _read_json_dict(candidate)
        if data is None:
            continue
        rel = _format_rel(ws, candidate)
        cred_type = data.get("type")
        if cred_type == "service_account":
            creds = service_account.Credentials.from_service_account_file(
                str(candidate),
                scopes=list(DRIVE_SCOPES),
            )
            return creds, f"service account ({rel})"
        if cred_type == "authorized_user":
            return _load_oauth_token_file(candidate, rel)
        if oauth_client_found is None and ("installed" in data or "web" in data):
            oauth_client_found = rel

    try:
        creds, project = google.auth.default(scopes=list(DRIVE_SCOPES))
    except DefaultCredentialsError as exc:
        if oauth_client_found is not None:
            raise DriveAuthError(
                f"Found OAuth client file '{oauth_client_found}', but no saved token yet. "
                "Run `uv run finops login` to sign in."
            ) from exc
        raise DriveAuthError(_auth_help_message()) from exc

    label = (
        f"Application Default Credentials ({project})"
        if project
        else "Application Default Credentials"
    )
    return creds, label


def _find_oauth_client_in_credentials(ws: Workspace) -> pathlib.Path | None:
    for candidate in _iter_credential_files(ws):
        data = _read_json_dict(candidate)
        if data is not None and ("installed" in data or "web" in data):
            return candidate
    return None


def run_oauth_login(
    ws: Workspace,
    settings: Settings,
    *,
    client_secrets_override: str | None = None,
    token_file_override: str | None = None,
) -> pathlib.Path:
    """Run an interactive OAuth Desktop login flow and persist the token JSON."""
    raw_client = (client_secrets_override or settings.oauth_client_file).strip()
    if raw_client:
        client_secrets_path = resolve_workspace_path(ws.root, raw_client)
        if not client_secrets_path.is_file():
            raise SystemExit(f"OAuth client secrets file not found: {client_secrets_path}")
    else:
        detected = _find_oauth_client_in_credentials(ws)
        if detected is None:
            raise SystemExit(
                "Missing OAuth client secrets file.\n"
                "1. In Google Cloud Console, enable the Google Drive API.\n"
                "2. Create an OAuth 2.0 Client ID (Desktop app) and download the JSON.\n"
                "3. Save it to `.credentials/client_secret.json` "
                "(or set FINOPS_OAUTH_CLIENT_FILE / pass --client-secrets)."
            )
        client_secrets_path = detected

    raw_token_file = token_file_override or settings.token_file
    if (
        ws.credentials_dir.is_file()
        and token_file_override is None
        and settings.token_file == ".credentials/token.json"
    ):
        raise SystemExit(
            "`.credentials` is currently a file, so `.credentials/token.json` cannot be written.\n"
            "Move the file into `.credentials/` (e.g. `.credentials/client_secret.json`) "
            "or pass `--token-file PATH`."
        )
    token_path = resolve_workspace_path(ws.root, raw_token_file)
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secrets_path), list(DRIVE_SCOPES))
    creds = flow.run_local_server(port=0)
    _write_token_file(token_path, creds)

    rel_token = _format_rel(ws, token_path)
    client = DriveClient.from_credentials(creds, auth_source=f"OAuth token ({rel_token})")
    user = client.get_authenticated_user()
    identity = user.get("emailAddress") or user.get("displayName") or "unknown user"
    click.secho(f"Signed in as: {identity}", fg="green", bold=True)
    click.secho(f"Saved OAuth token to: {token_path}", dim=True)
    return token_path


def render_drive_readme(repo_url: str, *, sheet_name: str = "FinOps Ledger") -> str:
    """Render the brief README.md placed inside the shared Google Drive `finops/` folder."""
    return (
        "# FinOps Shared Drive Folder\n\n"
        "This folder is the shared storage for multi-cloud (GCP/AWS) and SaaS billing "
        "receipts, monthly bank statements, Promissory Note (PN) requests & Settlement PDFs, "
        f"and the live **{sheet_name}** Google Sheet.\n\n"
        "## Full Documentation & CLI Setup\n\n"
        f"Read the complete setup guide, workflow, and Looker Studio instructions here:\n\n"
        f"- {repo_url}\n\n"
        "## Folder Guide\n\n"
        "- **`receipts/`** — Drop original vendor invoice PDFs/PNGs here "
        "(`cloud/<YYYY-MM>/`, `github/`, `zoom/`, `subscriptions/`). "
        "Keep original filenames.\n"
        "- **`statements/`** — Monthly bank statement PDFs and `card-proofs/` "
        "(keep access restricted).\n"
        "- **`pn/requests/`** — Signed Promissory Note (PN) advance request forms.\n"
        "- **`pn/settlements/`** — Generated `<YYYY-MM>-<GRANT>-Settlement.pdf` packets.\n"
        f"- **`{sheet_name}`** — Native Google Sheet feeding Looker Studio:\n"
        "  - **Editable tabs:** `Promissory_Notes` (columns `A:G` and `K:M`), "
        "`Historical`, and `Statement_Notes`.\n"
        "  - **Auto-generated tabs (do not edit manually):** `Invoices`, `Monthly_Summary`, "
        "`Registry`, and `Promissory_Notes` columns `H:J`.\n"
        "- **`_config/Registry`** — Editable Google Sheet mapping cloud/SaaS accounts to "
        "grants and budget lines (admin-managed).\n"
        "- **`.finops-root.json`** — Safety marker verified by the `finops` CLI "
        "(do not delete).\n"
    )


class DriveClient:
    """Thin wrapper around the Google Drive API v3 discovery client."""

    def __init__(
        self,
        service: Any,
        *,
        auth_source: str = "",
        credentials: Any = None,
        auto_owner_email: str | None = None,
    ) -> None:
        self._service = service
        self.auth_source = auth_source
        self.credentials = credentials
        self.auto_owner_email = auto_owner_email

    def transfer_ownership(self, file_id: str, new_owner_email: str) -> None:
        """Transfer ownership of a My Drive item (same Workspace domain) keeping it in place."""
        self._service.permissions().create(
            fileId=file_id,
            body={"role": "owner", "type": "user", "emailAddress": new_owner_email},
            transferOwnership=True,
            moveToNewOwnersRoot=False,
            sendNotificationEmail=True,
        ).execute()

    def copy_file(self, file_id: str, parent_id: str, name: str) -> dict[str, str]:
        """Copy an existing Drive file into `parent_id` and return its new ID and modifiedTime."""
        res = (
            self._service.files()
            .copy(
                fileId=file_id,
                body={"name": name, "parents": [parent_id]},
                fields="id, modifiedTime",
                supportsAllDrives=True,
            )
            .execute()
        )
        new_id = str(res.get("id", "")) if isinstance(res, dict) else ""
        if not new_id:
            raise RuntimeError(f"Drive API did not return a copied file ID for '{name}'")
        mtime = str(res.get("modifiedTime", "")) if isinstance(res, dict) else ""
        return {"id": new_id, "modifiedTime": mtime}

    def remove_parent(self, file_id: str, parent_id: str) -> None:
        """Unlink a Drive file from `parent_id` without deleting it."""
        self._service.files().update(
            fileId=file_id,
            removeParents=parent_id,
            fields="id",
            supportsAllDrives=True,
        ).execute()

    def adopt_foreign_file(
        self,
        file_id: str,
        parent_id: str,
        name: str,
        new_owner_email: str,
    ) -> tuple[dict[str, str], bool]:
        """Copy a foreign-owned file, transfer copy to `new_owner_email`, then unlink original.

        Never unlinks the original unless both copy and ownership transfer succeed.
        Returns `(copied_meta, unlinked)`.
        """
        copied = self.copy_file(file_id, parent_id, name)
        self.transfer_ownership(copied["id"], new_owner_email)
        try:
            self.remove_parent(file_id, parent_id)
        except HttpError:
            return copied, False
        return copied, True

    def _maybe_transfer_owner(self, file_id: str, label: str) -> None:
        target = self.auto_owner_email
        if not target:
            return
        try:
            self.transfer_ownership(file_id, target)
        except HttpError as exc:
            console.warn(
                f"Could not transfer ownership of '{label}' to {target}: {format_http_error(exc)}"
            )

    @classmethod
    def from_credentials(cls, creds: Any, *, auth_source: str = "") -> DriveClient:
        service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return cls(service, auth_source=auth_source, credentials=creds)

    @classmethod
    def from_workspace(cls, ws: Workspace, settings: Settings) -> DriveClient:
        creds, source = load_credentials(ws, settings)
        return cls.from_credentials(creds, auth_source=source)

    def create_spreadsheet(self, name: str, parent_id: str) -> str:
        """Create a blank native Google Sheet inside `parent_id` and return its ID."""
        body: dict[str, Any] = {
            "name": name,
            "mimeType": SHEET_MIME,
            "parents": [parent_id],
        }
        created = (
            self._service.files().create(body=body, fields="id", supportsAllDrives=True).execute()
        )
        fid = created.get("id") if isinstance(created, dict) else None
        if not isinstance(fid, str) or not fid:
            raise RuntimeError(f"Drive API did not return a spreadsheet ID for '{name}'")
        self._maybe_transfer_owner(fid, name)
        return fid

    def get_authenticated_user(self) -> dict[str, str]:
        resp = self._service.about().get(fields="user(emailAddress, displayName)").execute()
        user = resp.get("user", {}) if isinstance(resp, dict) else {}
        return {
            "emailAddress": str(user.get("emailAddress", "")),
            "displayName": str(user.get("displayName", "")),
        }

    def get_file_info(self, file_id: str) -> dict[str, Any]:
        fields = (
            "id, name, mimeType, modifiedTime, driveId, ownedByMe, "
            "owners(emailAddress, displayName), capabilities(canEdit, canAddChildren)"
        )
        info = (
            self._service.files()
            .get(fileId=file_id, fields=fields, supportsAllDrives=True)
            .execute()
        )
        return info if isinstance(info, dict) else {}

    def get_remote_modified_time(self, file_id: str) -> str:
        info = self.get_file_info(file_id)
        return str(info.get("modifiedTime", ""))

    def list_folder_items(self, folder_id: str | None = None) -> list[dict[str, Any]]:
        parent = folder_id or "root"
        query = f"'{parent}' in parents and trashed = false"
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            resp = (
                self._service.files()
                .list(
                    q=query,
                    fields=(
                        "nextPageToken, "
                        "files(id, name, mimeType, modifiedTime, ownedByMe, owners(emailAddress))"
                    ),
                    pageSize=1000,
                    pageToken=page_token,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            if isinstance(resp, dict):
                raw_files = resp.get("files", [])
                if isinstance(raw_files, list):
                    items.extend(it for it in raw_files if isinstance(it, dict))
                next_tok = resp.get("nextPageToken")
                page_token = next_tok if isinstance(next_tok, str) and next_tok else None
            else:
                break
            if not page_token:
                break
        return items

    def find_child_id(
        self,
        parent_id: str | None,
        name: str,
        is_folder: bool | None = None,
    ) -> str | None:
        for it in self.list_folder_items(parent_id):
            if it.get("name") != name:
                continue
            if is_folder is True and not is_folder_item(it):
                continue
            if is_folder is False and is_folder_item(it):
                continue
            fid = it.get("id")
            if isinstance(fid, str):
                return fid
        return None

    def ensure_folder(self, name: str, parent_id: str | None = None) -> str:
        existing_id = self.find_child_id(parent_id, name, is_folder=True)
        if existing_id:
            return existing_id
        body: dict[str, Any] = {"name": name, "mimeType": FOLDER_MIME}
        if parent_id:
            body["parents"] = [parent_id]
        created = (
            self._service.files().create(body=body, fields="id", supportsAllDrives=True).execute()
        )
        fid = created.get("id") if isinstance(created, dict) else None
        if not isinstance(fid, str) or not fid:
            raise RuntimeError(f"Drive API did not return a folder ID for '{name}'")
        self._maybe_transfer_owner(fid, name)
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

    def download_file(self, file_id: str, dest_path: pathlib.Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        request = self._service.files().get_media(fileId=file_id, supportsAllDrives=True)
        with dest_path.open("wb") as fh:
            downloader = MediaIoBaseDownload(fh, request)
            done = False
            while not done:
                _, done = downloader.next_chunk()

    def upload_file(
        self,
        local_path: pathlib.Path,
        parent_id: str,
        *,
        name: str | None = None,
        source_mime_type: str | None = None,
        target_mime_type: str | None = None,
    ) -> dict[str, str]:
        body: dict[str, Any] = {
            "name": name or local_path.name,
            "parents": [parent_id],
        }
        if target_mime_type:
            body["mimeType"] = target_mime_type
        media = MediaFileUpload(
            str(local_path),
            mimetype=_guess_mime(local_path, source_mime_type),
            resumable=False,
        )
        res = (
            self._service.files()
            .create(body=body, media_body=media, fields="id, modifiedTime", supportsAllDrives=True)
            .execute()
        )
        fid = str(res.get("id", "")) if isinstance(res, dict) else ""
        if not fid:
            raise RuntimeError(f"Drive API did not return a file ID for '{local_path.name}'")
        self._maybe_transfer_owner(fid, name or local_path.name)
        mtime = str(res.get("modifiedTime", "")) if isinstance(res, dict) else ""
        return {"id": fid, "modifiedTime": mtime}

    def update_file(
        self,
        file_id: str,
        local_path: pathlib.Path,
        *,
        source_mime_type: str | None = None,
    ) -> dict[str, str]:
        media = MediaFileUpload(
            str(local_path),
            mimetype=_guess_mime(local_path, source_mime_type),
            resumable=False,
        )
        res = (
            self._service.files()
            .update(
                fileId=file_id,
                media_body=media,
                fields="id, modifiedTime",
                supportsAllDrives=True,
            )
            .execute()
        )
        mtime = str(res.get("modifiedTime", "")) if isinstance(res, dict) else ""
        return {
            "id": str(res.get("id", file_id)) if isinstance(res, dict) else file_id,
            "modifiedTime": mtime,
        }

    def list_drive_tree_files(
        self,
        folder_id: str,
        prefix: str = "",
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        """Recursively list files and subfolders under a Drive folder."""
        files_out: dict[str, dict[str, Any]] = {}
        folders_out: dict[str, str] = {}
        for it in self.list_folder_items(folder_id):
            name, fid = it.get("name"), it.get("id")
            if not isinstance(name, str) or not isinstance(fid, str):
                continue
            rel = f"{prefix}/{name}" if prefix else name
            if is_folder_item(it):
                folders_out[rel] = fid
                sub_files, sub_folders = self.list_drive_tree_files(fid, rel)
                files_out.update(sub_files)
                folders_out.update(sub_folders)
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
        """Validate `.finops-root.json` in a Drive folder."""
        marker_item = next(
            (
                it
                for it in root_items
                if not is_folder_item(it) and it.get("name") == MARKER_FILENAME
            ),
            None,
        )
        if marker_item is not None:
            fid = marker_item.get("id")
            if not isinstance(fid, str):
                return "invalid", None
            with tempfile.TemporaryDirectory() as tmpdir:
                dest = pathlib.Path(tmpdir) / MARKER_FILENAME
                self.download_file(fid, dest)
                try:
                    data = json.loads(dest.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    return "invalid", None
            if isinstance(data, dict) and data.get("app") == MARKER_APP:
                return "valid", data
            return "invalid", data if isinstance(data, dict) else None

        if not root_items:
            return "empty", None

        known_names = {"_config", "receipts", "statements", "pn"}
        if any(is_folder_item(it) and str(it.get("name", "")) in known_names for it in root_items):
            return "legacy_finops", None

        return "unrelated", None

    def ensure_remote_marker(
        self,
        root_id: str,
        root_items: list[dict[str, Any]],
    ) -> str | None:
        """Create `.finops-root.json` in the Drive root folder if it does not already exist."""
        for it in root_items:
            if not is_folder_item(it) and it.get("name") == MARKER_FILENAME:
                fid = it.get("id")
                return fid if isinstance(fid, str) else None
        payload = {
            "app": MARKER_APP,
            "schema_version": MARKER_SCHEMA_VERSION,
            "initialized_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            marker_path = pathlib.Path(tmpdir) / MARKER_FILENAME
            marker_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            uploaded = self.upload_file(
                marker_path,
                root_id,
                name=MARKER_FILENAME,
                source_mime_type="application/json",
            )
        fid = uploaded["id"]
        click.secho(f"Created folder marker: {MARKER_FILENAME} -> {fid}", fg="green")
        return fid

    def ensure_remote_readme(
        self,
        root_id: str,
        root_items: list[dict[str, Any]],
        *,
        repo_url: str,
        sheet_name: str = "FinOps Ledger",
    ) -> str:
        """Create or update `README.md` in-place inside the shared Drive `finops/` folder."""
        content = render_drive_readme(repo_url, sheet_name=sheet_name)
        existing_id = next(
            (
                it.get("id")
                for it in root_items
                if not is_folder_item(it) and it.get("name") == DRIVE_README_FILENAME
            ),
            None,
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            readme_path = pathlib.Path(tmpdir) / DRIVE_README_FILENAME
            readme_path.write_text(content, encoding="utf-8")
            if isinstance(existing_id, str) and existing_id:
                self.update_file(existing_id, readme_path, source_mime_type="text/plain")
                click.secho(f"Updated Drive {DRIVE_README_FILENAME} -> {existing_id}", fg="cyan")
                return existing_id
            uploaded = self.upload_file(
                readme_path,
                root_id,
                name=DRIVE_README_FILENAME,
                source_mime_type="text/plain",
            )
        fid = uploaded["id"]
        click.secho(f"Created Drive {DRIVE_README_FILENAME} -> {fid}", fg="green")
        return fid


def resolve_transfer_owner(
    client: DriveClient,
    root_id: str,
    settings: Settings,
    *,
    override_email: str | None = None,
    force_enable: bool = False,
) -> str | None:
    """Resolve the target owner email for newly uploaded items, or None to skip transfer."""
    if not force_enable and not settings.auto_transfer_ownership:
        return None
    root_info = client.get_file_info(root_id)
    if root_info.get("driveId"):
        return None  # Shared Drives own items automatically.

    target = (override_email or settings.drive_owner_email).strip()
    if not target:
        for owner in root_info.get("owners") or []:
            if isinstance(owner, dict):
                email = str(owner.get("emailAddress", "")).strip()
                if email:
                    target = email
                    break
    if not target:
        return None

    me = client.get_authenticated_user().get("emailAddress", "").strip()
    if me and target.lower() == me.lower():
        return None
    if "@" in me and "@" in target:
        my_domain = me.rsplit("@", 1)[1].lower()
        target_domain = target.rsplit("@", 1)[1].lower()
        if my_domain != target_domain:
            console.warn(
                f"Skipping ownership transfer ({me} -> {target}): "
                "cross-domain transfer is not supported by Google Drive."
            )
            return None
    return target
