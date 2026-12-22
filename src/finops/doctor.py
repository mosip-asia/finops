"""Environment, Google Drive API v3 auth, permission, and marker checks (`finops doctor`)."""

from __future__ import annotations

import os
import re
from typing import Any

import click

from finops import console
from finops.config import (
    MARKER_APP,
    MARKER_FILENAME,
    REGISTRY_SHEET_NAME,
    Settings,
    Workspace,
    legacy_config_path,
    load_drive_state,
    resolve_table_path,
)
from finops.drive import FOLDER_MIME, SHEET_MIME, DriveAuthError, DriveClient, format_http_error
from finops.sheets import SheetsClient, format_sheets_error


def run_doctor(
    ws: Workspace,
    settings: Settings,
    *,
    root_id_override: str | None = None,
    client: DriveClient | None = None,
    sheets_client: SheetsClient | None = None,
) -> None:
    """Validate .env, Drive API auth, Editor permission, .finops-root.json, and local state."""
    failed = False
    warned = False

    def ok(msg: str) -> None:
        console.ok(msg)

    def warn(msg: str) -> None:
        nonlocal warned
        warned = True
        console.warn(msg)

    def fail(msg: str) -> None:
        nonlocal failed
        failed = True
        console.fail(msg)

    console.header("Running FinOps setup check...\n")

    if ws.env_path.exists():
        ok(f".env found at {ws.env_path}")
    else:
        fail(f"Missing {ws.env_path} — run `cp .env.example .env` and fill in your values.")

    root_id = (root_id_override or settings.drive_root_id).strip()
    if not root_id:
        fail(
            "FINOPS_DRIVE_ROOT_ID is empty. Open your shared `finops` folder in Google Drive "
            "and copy the ID after `/folders/`."
        )
    else:
        ok(f"FINOPS_DRIVE_ROOT_ID = {root_id}")

    partial_raw = os.environ.get("FINOPS_PARTIAL_MONTHS", "").strip()
    if partial_raw:
        bad_months = [
            m.strip()
            for m in partial_raw.split(",")
            if m.strip() and not re.fullmatch(r"\d{4}-\d{2}", m.strip())
        ]
        if bad_months:
            fail(f"FINOPS_PARTIAL_MONTHS has invalid YYYY-MM entries: {', '.join(bad_months)}")
        else:
            ok(f"FINOPS_PARTIAL_MONTHS = {partial_raw}")

    currency = settings.currency
    if not re.fullmatch(r"[A-Z]{3}", currency):
        warn(f"FINOPS_CURRENCY = '{currency}' (expected 3-letter uppercase code like THB or USD)")
    else:
        ok(f"FINOPS_CURRENCY = {currency}")

    drive_client: DriveClient | None = client
    auth_ok = False
    user_label = "authenticated user"
    try:
        if drive_client is None:
            drive_client = DriveClient.from_workspace(ws, settings)
        user = drive_client.get_authenticated_user()
        user_label = user.get("emailAddress") or user.get("displayName") or user_label
        source = drive_client.auth_source or "Google Drive API v3"
        ok(f"Google Drive API authenticated as {user_label} ({source})")
        auth_ok = True
    except DriveAuthError as exc:
        fail(str(exc))
    except Exception as exc:  # noqa: BLE001
        fail(f"Google Drive API authentication check failed: {format_http_error(exc)}")

    root_items: list[dict[str, Any]] | None = None
    if auth_ok and drive_client is not None and root_id:
        try:
            info = drive_client.get_file_info(root_id)
            mime = str(info.get("mimeType", ""))
            if mime != FOLDER_MIME:
                fail(
                    f"FINOPS_DRIVE_ROOT_ID ({root_id}) is not a Google Drive folder "
                    f"(mimeType={mime or 'unknown'})."
                )
            else:
                folder_name = str(info.get("name", ""))
                owners_raw = info.get("owners") or []
                owner_str = ", ".join(
                    str(o.get("emailAddress") or o.get("displayName") or "")
                    for o in owners_raw
                    if isinstance(o, dict)
                )
                owner_note = f", owner={owner_str}" if owner_str else ""
                ok(f"Root folder reachable: '{folder_name}' ({root_id}{owner_note})")

                caps = info.get("capabilities")
                caps_dict = caps if isinstance(caps, dict) else {}
                if bool(caps_dict.get("canAddChildren") or caps_dict.get("canEdit")):
                    ok(f"Editor permission confirmed for {user_label} on '{folder_name}'")
                else:
                    fail(
                        f"{user_label} does NOT have Editor permission on '{folder_name}' "
                        "(cannot add/edit files)."
                    )
                root_items = drive_client.list_folder_items(root_id)
        except Exception as exc:  # noqa: BLE001
            fail(f"Cannot inspect root folder '{root_id}': {format_http_error(exc)}")

    if root_items is not None and drive_client is not None:
        marker_status, marker_data = drive_client.read_remote_marker(root_items)
        if marker_status == "valid":
            ver_num = marker_data.get("schema_version") if marker_data else "?"
            ok(f"Verified {MARKER_FILENAME} (app={MARKER_APP}, schema_version={ver_num})")
        elif marker_status == "empty":
            warn(
                f"Folder is empty (no {MARKER_FILENAME} yet) — OK for first-time setup; "
                "run `uv run finops push-drive` to initialize it."
            )
        elif marker_status == "legacy_finops":
            warn(
                f"Existing FinOps folders found, but {MARKER_FILENAME} is missing — "
                "run `uv run finops push-drive` to add the marker."
            )
        else:
            fail(
                f"Folder '{root_id}' contains unrelated files and no valid {MARKER_FILENAME}! "
                "Double-check FINOPS_DRIVE_ROOT_ID in .env."
            )

    if root_items is not None and drive_client is not None:
        sc = sheets_client
        cfg_folder = next(
            (
                it
                for it in root_items
                if it.get("name") == "_config" and str(it.get("mimeType", "")) == FOLDER_MIME
            ),
            None,
        )
        if cfg_folder is not None and isinstance(cfg_folder.get("id"), str):
            cfg_items = drive_client.list_folder_items(str(cfg_folder["id"]))
            reg_item = next(
                (
                    it
                    for it in cfg_items
                    if it.get("name") == REGISTRY_SHEET_NAME
                    and str(it.get("mimeType", "")) == SHEET_MIME
                ),
                None,
            )
            if reg_item is None:
                warn(
                    f"'_config/{REGISTRY_SHEET_NAME}' Sheet not created yet — "
                    "run `uv run finops push-drive` to create and seed it."
                )
            else:
                try:
                    if sc is None:
                        creds = getattr(drive_client, "credentials", None)
                        sc = (
                            SheetsClient.from_credentials(creds)
                            if creds is not None
                            else SheetsClient.from_workspace(ws, settings)
                        )
                    reg_meta = sc.get_spreadsheet_meta(str(reg_item.get("id", "")))
                    reg_tabs = ", ".join(reg_meta["sheets"].keys())
                    ok(
                        f"Google Sheets API reachable: '_config/{REGISTRY_SHEET_NAME}' "
                        f"(tabs: {reg_tabs})"
                    )
                except Exception as exc:  # noqa: BLE001
                    fail(format_sheets_error(exc))

        sheet_item = next(
            (
                it
                for it in root_items
                if it.get("name") == settings.drive_sheet_name
                and str(it.get("mimeType", "")) == SHEET_MIME
            ),
            None,
        )
        if sheet_item is None:
            warn(
                f"'{settings.drive_sheet_name}' Sheet not created yet — ensure Google Sheets API "
                "(sheets.googleapis.com) is enabled, then run `uv run finops push-drive`."
            )
        else:
            sid = str(sheet_item.get("id", ""))
            try:
                if sc is None:
                    creds = getattr(drive_client, "credentials", None)
                    sc = (
                        SheetsClient.from_credentials(creds)
                        if creds is not None
                        else SheetsClient.from_workspace(ws, settings)
                    )
                meta = sc.get_spreadsheet_meta(sid)
                tab_list = ", ".join(meta["sheets"].keys())
                ok(f"Google Sheets API reachable: '{meta['title']}' (tabs: {tab_list})")
            except Exception as exc:  # noqa: BLE001
                fail(format_sheets_error(exc))

    legacy_state_path = ws.root / "drive_state.json"
    if ws.drive_state_path.exists() or legacy_state_path.exists():
        saved_root = str(load_drive_state(ws).get("folders", {}).get("root", ""))
        if root_id and saved_root and saved_root != root_id:
            fail(
                f"Stale drive state points to '{saved_root}', not '{root_id}'. "
                f"Delete {ws.drive_state_path} before running push-drive or pull-drive."
            )
        else:
            ok("Drive state matches FINOPS_DRIVE_ROOT_ID")
    else:
        ok("No stale drive state present")

    active_registry = resolve_table_path(ws.registry_path, legacy_config_path(ws, "registry.csv"))
    if active_registry.exists():
        ok(f"Local Registry found: {active_registry}")
    else:
        warn(
            f"{ws.registry_path} not found locally — run `uv run finops pull-drive` "
            "(or `uv run finops seed` to generate starter files)."
        )

    click.echo("")
    if failed:
        raise SystemExit(1)
    if warned:
        click.secho("Setup check finished with warnings (see above).", fg="yellow", bold=True)
    else:
        console.success("All checks passed! Ready to run `uv run finops sync`.")
