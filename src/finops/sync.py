"""High-level Drive + live Google Sheets workflows: status, pull-drive, push-drive, and sync."""

from __future__ import annotations

import pathlib
from typing import Any

import click
from googleapiclient.errors import HttpError

from finops import console
from finops.config import (
    DEFAULT_RECEIPT_CATEGORIES,
    HISTORICAL_CACHE_HEADERS,
    MARKER_FILENAME,
    PN_CACHE_HEADERS,
    REGISTRY_CACHE_HEADERS,
    REGISTRY_SHEET_NAME,
    REGISTRY_TAB_NAME,
    STATEMENT_NOTES_CACHE_HEADERS,
    Settings,
    Workspace,
    legacy_config_path,
    load_drive_state,
    load_raw_registry_rows,
    read_csv_rows,
    resolve_table_path,
    save_drive_state,
    write_csv_rows,
)
from finops.drive import (
    SHEET_MIME,
    DriveAuthError,
    DriveClient,
    format_http_error,
    is_folder_item,
    resolve_transfer_owner,
)
from finops.ledger import build_ledger_tables
from finops.models import file_sha256
from finops.reconcile import print_parse_summary
from finops.report import build_settlement_report
from finops.sheets import (
    ALL_TABS,
    SheetsClient,
    format_sheets_error,
    normalize_generic_sheet_rows,
    normalize_pn_sheet_rows,
)


def _require_client(
    ws: Workspace,
    settings: Settings,
    client: DriveClient | None,
) -> DriveClient:
    if client is not None:
        return client
    try:
        return DriveClient.from_workspace(ws, settings)
    except DriveAuthError as exc:
        raise SystemExit(str(exc)) from exc


def _require_sheets_client(
    ws: Workspace,
    settings: Settings,
    drive_client: DriveClient,
    sheets_client: SheetsClient | None,
) -> SheetsClient:
    if sheets_client is not None:
        return sheets_client
    creds = getattr(drive_client, "credentials", None)
    if creds is not None:
        return SheetsClient.from_credentials(creds)
    try:
        return SheetsClient.from_workspace(ws, settings)
    except DriveAuthError as exc:
        raise SystemExit(str(exc)) from exc


def resolve_root_id(
    client: DriveClient,
    settings: Settings,
    state: dict[str, Any],
    override_root_id: str | None = None,
) -> str:
    root_id = (
        override_root_id
        or settings.drive_root_id
        or state.get("folders", {}).get("root")
        or client.find_child_id(None, settings.drive_root_name, is_folder=True)
    )
    if not isinstance(root_id, str) or not root_id:
        raise SystemExit(
            f"Could not find Google Drive folder '{settings.drive_root_name}'. "
            "Set FINOPS_DRIVE_ROOT_ID in .env (recommended for shared folders) "
            "or run `uv run finops push-drive` first."
        )
    return root_id


def _item_owner_emails(item: dict[str, Any]) -> list[str]:
    owners = item.get("owners") or []
    out: list[str] = []
    for o in owners:
        if isinstance(o, dict):
            email = str(o.get("emailAddress", "")).strip()
            if email:
                out.append(email)
        elif isinstance(o, str) and o.strip():
            out.append(o.strip())
    return out


def _is_foreign_owned(item: dict[str, Any], target_owner: str) -> bool:
    """Return True when item is owned by a third party (neither me nor `target_owner`)."""
    if item.get("ownedByMe"):
        return False
    owners = _item_owner_emails(item)
    if not owners:
        return False
    return target_owner.lower() not in {o.lower() for o in owners}


def local_data_files(ws: Workspace) -> dict[str, pathlib.Path]:
    """Return all local raw data files keyed by relative path under data/."""
    out: dict[str, pathlib.Path] = {}
    for sub in (ws.receipts_dir, ws.statements_dir, ws.pn_requests_dir):
        if not sub.exists():
            continue
        for f in sorted(sub.rglob("*")):
            if not f.is_file() or f.name.startswith("."):
                continue
            rel = f.relative_to(ws.data_dir).as_posix()
            out[rel] = f
    return out


def inspect_drive_changes(
    ws: Workspace,
    settings: Settings,
    client: DriveClient,
    root_id: str,
    state: dict[str, Any],
) -> dict[str, Any]:
    """Read-only inspection of Drive vs. local state for Sheets and raw data folders."""
    folders: dict[str, str] = {"root": root_id}
    sheet_id: str | None = state.get("sheet_id")
    registry_sheet_id: str | None = state.get("registry_sheet_id")
    for it in client.list_folder_items(root_id):
        name, fid = it.get("name"), it.get("id")
        if not isinstance(name, str) or not isinstance(fid, str):
            continue
        if is_folder_item(it) and name in ("_config", "receipts", "statements", "pn"):
            key = "config" if name == "_config" else name
            folders[key] = fid
        elif (
            not is_folder_item(it)
            and name == settings.drive_sheet_name
            and "spreadsheet" in str(it.get("mimeType", "")).lower()
        ):
            sheet_id = fid

    if "config" in folders:
        for it in client.list_folder_items(folders["config"]):
            name, fid = it.get("name"), it.get("id")
            if (
                not is_folder_item(it)
                and name == REGISTRY_SHEET_NAME
                and "spreadsheet" in str(it.get("mimeType", "")).lower()
                and isinstance(fid, str)
            ):
                registry_sheet_id = fid
                break

    remote_data: dict[str, dict[str, str]] = {}
    remote_data_folders: dict[str, str] = {}
    for top in ("receipts", "statements"):
        if top in folders:
            f_map, d_map = client.list_drive_tree_files(folders[top], prefix=top)
            remote_data.update(f_map)
            remote_data_folders.update(d_map)

    if "pn" in folders:
        for it in client.list_folder_items(folders["pn"]):
            name, fid = it.get("name"), it.get("id")
            if is_folder_item(it) and name == "requests" and isinstance(fid, str):
                folders["pn_requests"] = fid
                f_map, d_map = client.list_drive_tree_files(fid, prefix="pn/requests")
                remote_data.update(f_map)
                remote_data_folders.update(d_map)
            elif is_folder_item(it) and name == "settlements" and isinstance(fid, str):
                folders["pn_settlements"] = fid

    local_files = local_data_files(ws)
    saved_files = state.get("files", {})
    new_on_drive: list[str] = []
    updated_on_drive: list[str] = []
    unchanged_data: list[str] = []
    for rel_key, meta in sorted(remote_data.items()):
        local_path = ws.data_dir / rel_key
        saved_meta = saved_files.get(rel_key, {})
        remote_mtime = meta.get("modifiedTime", "")
        saved_mtime = str(saved_meta.get("modified_time", ""))
        if not local_path.exists():
            new_on_drive.append(rel_key)
        elif remote_mtime and saved_mtime and remote_mtime != saved_mtime:
            updated_on_drive.append(rel_key)
        else:
            unchanged_data.append(rel_key)

    new_local = [rel_key for rel_key in sorted(local_files) if rel_key not in remote_data]

    return {
        "folders": folders,
        "sheet_id": sheet_id,
        "registry_sheet_id": registry_sheet_id,
        "remote_data": remote_data,
        "remote_data_folders": remote_data_folders,
        "new_on_drive": new_on_drive,
        "updated_on_drive": updated_on_drive,
        "new_local": new_local,
        "unchanged_data": unchanged_data,
    }


def _pull_registry_sheet(
    ws: Workspace,
    sheets_client: SheetsClient,
    registry_sheet_id: str,
) -> int:
    """Pull the native `_config/Registry` Google Sheet into `data/cache/registry.csv`."""
    try:
        meta = sheets_client.get_spreadsheet_meta(registry_sheet_id)
    except HttpError as exc:
        raise SystemExit(format_sheets_error(exc)) from exc
    tabs: dict[str, int] = meta["sheets"]
    if not tabs:
        return 0
    tab_name = REGISTRY_TAB_NAME if REGISTRY_TAB_NAME in tabs else next(iter(tabs))
    raw_rows = sheets_client.read_tab_values(registry_sheet_id, tab_name)
    rows = normalize_generic_sheet_rows(raw_rows, REGISTRY_CACHE_HEADERS)
    write_csv_rows(ws.registry_path, REGISTRY_CACHE_HEADERS, rows)
    rel_dest = ws.registry_path.relative_to(ws.root).as_posix()
    click.secho(f"Pulled _config/Registry -> {rel_dest} ({len(rows)} rows)", fg="cyan")
    return len(rows)


def _sync_registry_sheet(
    ws: Workspace,
    drive_client: DriveClient,
    sheets_client: SheetsClient,
    config_id: str,
    registry_sheet_id: str | None,
) -> str:
    """Create `_config/Registry` Google Sheet if missing and seed once without overwriting edits."""
    try:
        if isinstance(registry_sheet_id, str) and registry_sheet_id:
            target_id = registry_sheet_id
            action = "Verified"
        else:
            target_id = drive_client.create_spreadsheet(REGISTRY_SHEET_NAME, config_id)
            action = "Created"
        tab_ids = sheets_client.ensure_tabs(target_id, (REGISTRY_TAB_NAME,))
        seed_rows = [
            [row.get(col, "") for col in REGISTRY_CACHE_HEADERS]
            for row in load_raw_registry_rows(ws)
        ]
        seeded = sheets_client.seed_live_tab_if_empty(
            target_id,
            REGISTRY_TAB_NAME,
            tab_ids[REGISTRY_TAB_NAME],
            REGISTRY_CACHE_HEADERS,
            seed_rows,
        )
    except HttpError as exc:
        raise SystemExit(format_sheets_error(exc)) from exc

    if action == "Created":
        click.secho(
            f"Created _config/{REGISTRY_SHEET_NAME} Google Sheet -> {target_id}",
            fg="green",
        )
    if seeded:
        click.secho(
            f"Seeded empty _config/{REGISTRY_SHEET_NAME} Sheet ({len(seed_rows)} rows)",
            fg="green",
        )
    return target_id


def _pull_live_sheet_tabs(
    ws: Workspace,
    sheets_client: SheetsClient,
    sheet_id: str,
) -> int:
    """Pull live-editable Google Sheet tabs into `data/cache/*.csv`."""
    try:
        meta = sheets_client.get_spreadsheet_meta(sheet_id)
    except HttpError as exc:
        raise SystemExit(format_sheets_error(exc)) from exc
    existing_tabs: dict[str, int] = meta["sheets"]
    tab_specs = (
        ("Promissory_Notes", ws.promissory_notes_path, PN_CACHE_HEADERS, "pn"),
        ("Historical", ws.historical_path, HISTORICAL_CACHE_HEADERS, "generic"),
        ("Statement_Notes", ws.statement_notes_path, STATEMENT_NOTES_CACHE_HEADERS, "generic"),
    )
    pulled_tabs = 0
    for tab_name, dest_path, headers, mode in tab_specs:
        if tab_name not in existing_tabs:
            continue
        raw_rows = sheets_client.read_tab_values(sheet_id, tab_name)
        rows = (
            normalize_pn_sheet_rows(raw_rows)
            if mode == "pn"
            else normalize_generic_sheet_rows(raw_rows, headers)
        )
        write_csv_rows(dest_path, headers, rows)
        rel_dest = dest_path.relative_to(ws.root).as_posix()
        click.secho(f"Pulled Sheet tab: {tab_name} -> {rel_dest} ({len(rows)} rows)", fg="cyan")
        pulled_tabs += 1
    return pulled_tabs


def _print_cache_line(
    ws: Workspace,
    label: str,
    cache_path: pathlib.Path,
    legacy_name: str,
) -> None:
    active_path = resolve_table_path(cache_path, legacy_config_path(ws, legacy_name))
    if active_path.exists():
        row_count = len(read_csv_rows(active_path))
        origin = "cache" if active_path == cache_path else "legacy config/"
        console.badge(
            "CACHED" if origin == "cache" else "LEGACY",
            f"{label} ({row_count} local rows via {origin})",
            fg="cyan" if origin == "cache" else "yellow",
            bold=True,
            indent="  ",
        )
    else:
        console.badge("NOT CACHED", label, fg="yellow", indent="  ")


def run_status(
    ws: Workspace,
    settings: Settings,
    *,
    root_id: str | None = None,
    client: DriveClient | None = None,
) -> None:
    """Print read-only Drive vs. local status."""
    drive_client = _require_client(ws, settings, client)
    state = load_drive_state(ws)
    resolved_root = resolve_root_id(drive_client, settings, state, root_id)
    info = inspect_drive_changes(ws, settings, drive_client, resolved_root, state)

    sheet_label = info["sheet_id"] or "not created yet"
    reg_label = info["registry_sheet_id"] or "not created yet"
    click.echo(
        f"{click.style('Drive root:', bold=True)} {resolved_root}  "
        f"(Ledger: {click.style(sheet_label, fg='cyan' if info['sheet_id'] else 'yellow')}, "
        f"Registry: {click.style(reg_label, fg='cyan' if info['registry_sheet_id'] else 'yellow')})"
    )
    console.header("\n--- data/_config/ (native Google Sheet mirror) ---")
    _print_cache_line(ws, "Registry", ws.registry_path, "registry.csv")

    console.header("\n--- data/FinOps_Ledger/ (live Sheet tabs mirror) ---")
    for tab_name, cache_path, legacy_name in (
        ("Promissory_Notes", ws.promissory_notes_path, "promissory_notes.csv"),
        ("Historical", ws.historical_path, "historical.csv"),
        ("Statement_Notes", ws.statement_notes_path, "statement_notes.csv"),
    ):
        _print_cache_line(ws, tab_name, cache_path, legacy_name)

    console.header("\n--- raw data (receipts/, statements/, pn/requests/) ---")
    n_new_drive = len(info["new_on_drive"])
    n_upd_drive = len(info["updated_on_drive"])
    n_new_local = len(info["new_local"])
    n_unchanged = len(info["unchanged_data"])
    click.echo(
        f"  {click.style(f'+{n_new_drive} new on Drive', fg='green')}, "
        f"{click.style(f'~{n_upd_drive} updated on Drive', fg='yellow')}, "
        f"{click.style(f'+{n_new_local} new locally', fg='cyan')}, "
        f"{click.style(f'{n_unchanged} unchanged', dim=True)}"
    )
    for rel in info["new_on_drive"]:
        console.badge("+DRIVE", rel, fg="green", indent="  ")
    for rel in info["updated_on_drive"]:
        console.badge("~DRIVE", rel, fg="yellow", indent="  ")
    for rel in info["new_local"]:
        console.badge("+LOCAL", rel, fg="cyan", indent="  ")


def run_pull_drive(
    ws: Workspace,
    settings: Settings,
    *,
    root_id: str | None = None,
    skip_config: bool = False,
    force: bool = False,
    client: DriveClient | None = None,
    sheets_client: SheetsClient | None = None,
) -> None:
    """Download `_config/Registry`, live Sheet tabs (into data/cache/), and Drive files."""
    drive_client = _require_client(ws, settings, client)
    state = load_drive_state(ws)
    state.setdefault("folders", {})
    state.setdefault("files", {})
    state.setdefault("config_files", {})
    state.setdefault("reports", {})

    resolved_root = resolve_root_id(drive_client, settings, state, root_id)
    info = inspect_drive_changes(ws, settings, drive_client, resolved_root, state)
    state["folders"].update(info["folders"])
    if info["sheet_id"]:
        state["sheet_id"] = info["sheet_id"]
    if info["registry_sheet_id"]:
        state["registry_sheet_id"] = info["registry_sheet_id"]

    sc: SheetsClient | None = None
    if not skip_config and info["registry_sheet_id"]:
        sc = _require_sheets_client(ws, settings, drive_client, sheets_client)
        _pull_registry_sheet(ws, sc, info["registry_sheet_id"])

    if info["sheet_id"]:
        sc = sc or _require_sheets_client(ws, settings, drive_client, sheets_client)
        _pull_live_sheet_tabs(ws, sc, info["sheet_id"])

    new_count = 0
    upd_count = 0
    unchanged_count = 0
    new_set = set(info["new_on_drive"])
    upd_set = set(info["updated_on_drive"])
    for rel_key, meta in sorted(info["remote_data"].items()):
        dest = ws.data_dir / rel_key
        if force or rel_key in new_set or rel_key in upd_set:
            drive_client.download_file(meta["id"], dest)
            if rel_key in new_set:
                new_count += 1
                click.secho(f"Pulled (+new): {rel_key}", fg="green")
            else:
                upd_count += 1
                click.secho(f"Pulled (~updated): {rel_key}", fg="yellow")
        else:
            unchanged_count += 1
        state["files"][rel_key] = {
            "id": meta["id"],
            "url": f"https://drive.google.com/file/d/{meta['id']}/view",
            "modified_time": meta.get("modifiedTime", ""),
            "local_sha256": file_sha256(dest) if dest.exists() else "",
        }

    save_drive_state(ws, state)
    target_owner = resolve_transfer_owner(drive_client, resolved_root, settings)
    if target_owner:
        for rel_key, meta in sorted(info["remote_data"].items()):
            if _is_foreign_owned(meta, target_owner):
                owner_str = ", ".join(_item_owner_emails(meta)) or "unknown"
                console.warn(
                    f"Foreign-owned file '{rel_key}' (owner={owner_str}) — "
                    f"run `uv run finops push-drive` or `transfer-ownership --adopt` "
                    f"to adopt a copy owned by {target_owner}."
                )
    click.secho(
        f"Pull complete: +{new_count} new, ~{upd_count} updated, {unchanged_count} unchanged.",
        bold=True,
    )


def _sync_google_sheet(
    settings: Settings,
    drive_client: DriveClient,
    sheets_client: SheetsClient,
    resolved_root: str,
    sheet_id: str | None,
    tables: dict[str, Any],
) -> str:
    """Create/update computed Sheet tabs in-place, seed empty live tabs, refresh PN formulas."""
    try:
        if isinstance(sheet_id, str) and sheet_id:
            target_id = sheet_id
            action = "Updated"
        else:
            target_id = drive_client.create_spreadsheet(settings.drive_sheet_name, resolved_root)
            action = "Created"

        tab_ids = sheets_client.ensure_tabs(target_id, ALL_TABS)
        sheets_client.replace_tab(
            target_id,
            "Invoices",
            tab_ids["Invoices"],
            tables["invoices_rows"],
            number_cols=(9, 11),
            decimal4_cols=(12,),
        )
        m_meta = tables["monthly_meta"]
        sheets_client.replace_tab(
            target_id,
            "Monthly_Summary",
            tab_ids["Monthly_Summary"],
            tables["monthly_rows"],
            number_cols=range(1, m_meta["total_col_idx"]),
            percent_cols=(m_meta["mom_col_idx"] - 1,),
        )
        sheets_client.replace_tab(
            target_id,
            "Registry",
            tab_ids["Registry"],
            tables["registry_rows"],
        )

        seeded_tabs: list[str] = []
        live_seeds = (
            ("Promissory_Notes", tables["pn_headers"], tables["pn_seed_rows"], (5, 6, 7, 8)),
            ("Historical", tables["historical_headers"], tables["historical_seed_rows"], (6, 8)),
            (
                "Statement_Notes",
                tables["statement_notes_headers"],
                tables["statement_notes_seed_rows"],
                (),
            ),
        )
        for tab_name, headers, seed_rows, num_cols in live_seeds:
            if sheets_client.seed_live_tab_if_empty(
                target_id,
                tab_name,
                tab_ids[tab_name],
                headers,
                seed_rows,
                number_cols=num_cols,
            ):
                seeded_tabs.append(tab_name)

        pn_refreshed = sheets_client.refresh_pn_formulas(
            target_id, tables["last_inv_row"], settings.currency
        )
    except HttpError as exc:
        raise SystemExit(format_sheets_error(exc)) from exc

    click.secho(
        f"{action} Google Sheet computed tabs in-place: {target_id} "
        f"(PN formulas refreshed: {pn_refreshed})",
        fg="cyan" if action == "Updated" else "green",
    )
    if seeded_tabs:
        click.secho(
            f"Seeded empty live Sheet tab(s): {', '.join(seeded_tabs)}",
            fg="green",
        )
    return target_id


def run_push_drive(
    ws: Workspace,
    settings: Settings,
    *,
    root_id: str | None = None,
    skip_config: bool = False,
    force: bool = False,
    client: DriveClient | None = None,
    sheets_client: SheetsClient | None = None,
) -> None:
    """Upload marker, README, `_config/Registry` Sheet, raw files, Ledger, and Settlement PDFs."""
    drive_client = _require_client(ws, settings, client)
    state = load_drive_state(ws)
    state.setdefault("folders", {})
    state.setdefault("files", {})
    state.setdefault("config_files", {})
    state.setdefault("reports", {})

    resolved_root = (
        root_id
        or settings.drive_root_id
        or state["folders"].get("root")
        or drive_client.ensure_folder(settings.drive_root_name)
    )
    root_items = drive_client.list_folder_items(resolved_root)
    marker_status, _ = drive_client.read_remote_marker(root_items)
    if marker_status in ("unrelated", "invalid") and not force:
        raise SystemExit(
            f"Refusing to push into folder '{resolved_root}': it contains unrelated files and no "
            f"valid {MARKER_FILENAME} marker. Check FINOPS_DRIVE_ROOT_ID in .env "
            "(or pass --force)."
        )
    target_owner = resolve_transfer_owner(drive_client, resolved_root, settings)
    drive_client.auto_owner_email = target_owner
    if target_owner:
        click.secho(
            f"Auto-transferring newly created Drive items to {target_owner}",
            dim=True,
        )
    drive_client.ensure_remote_marker(resolved_root, root_items)
    drive_client.ensure_remote_readme(
        resolved_root,
        root_items,
        repo_url=settings.repo_url,
        sheet_name=settings.drive_sheet_name,
    )
    info = inspect_drive_changes(ws, settings, drive_client, resolved_root, state)

    config_id = info["folders"].get("config") or drive_client.ensure_folder(
        "_config", resolved_root
    )
    receipts_id = info["folders"].get("receipts") or drive_client.ensure_folder(
        "receipts", resolved_root
    )
    statements_id = info["folders"].get("statements") or drive_client.ensure_folder(
        "statements", resolved_root
    )
    pn_id = info["folders"].get("pn") or drive_client.ensure_folder("pn", resolved_root)
    pn_requests_id = info["folders"].get("pn_requests") or drive_client.ensure_folder(
        "requests", pn_id
    )
    pn_settlements_id = info["folders"].get("pn_settlements") or drive_client.ensure_folder(
        "settlements", pn_id
    )

    state["folders"].update(
        {
            "root": resolved_root,
            "config": config_id,
            "receipts": receipts_id,
            "statements": statements_id,
            "pn": pn_id,
            "pn_requests": pn_requests_id,
            "pn_settlements": pn_settlements_id,
        }
    )

    folder_cache: dict[str, str] = dict(info["remote_data_folders"])
    for cat in DEFAULT_RECEIPT_CATEGORIES:
        drive_client.ensure_folder_path(receipts_id, [cat], folder_cache)

    sc = _require_sheets_client(ws, settings, drive_client, sheets_client)
    reg_sheet_id = info["registry_sheet_id"] or state.get("registry_sheet_id")
    if not skip_config:
        reg_sheet_id = _sync_registry_sheet(ws, drive_client, sc, config_id, reg_sheet_id)
        state["registry_sheet_id"] = reg_sheet_id
        save_drive_state(ws, state)

    base_map = {"receipts": receipts_id, "statements": statements_id, "pn": pn_id}
    for rel_key, fpath in sorted(local_data_files(ws).items()):
        if rel_key in info["remote_data"]:
            continue
        parts = rel_key.split("/")
        base_id = base_map.get(parts[0])
        if not base_id:
            continue
        parent_rel = "/".join(parts[:-1])
        parent_id = folder_cache.get(parent_rel) or drive_client.ensure_folder_path(
            base_id, parts[1:-1], folder_cache
        )
        folder_cache[parent_rel] = parent_id
        res = drive_client.upload_file(fpath, parent_id, name=fpath.name)
        fid = res["id"]
        mtime = res.get("modifiedTime") or drive_client.get_remote_modified_time(fid)
        state["files"][rel_key] = {
            "id": fid,
            "url": f"https://drive.google.com/file/d/{fid}/view",
            "modified_time": mtime,
            "local_sha256": file_sha256(fpath),
        }
        click.secho(f"Uploaded raw: {rel_key} -> {fid}", fg="green")
        save_drive_state(ws, state)

    if target_owner:
        for rel_key, meta in sorted(info["remote_data"].items()):
            if meta.get("mimeType") == SHEET_MIME or not _is_foreign_owned(meta, target_owner):
                continue
            owner_str = ", ".join(_item_owner_emails(meta)) or "unknown"
            if not settings.auto_adopt_foreign:
                console.warn(
                    f"Foreign-owned file '{rel_key}' (owner={owner_str}) — "
                    "not adopted (FINOPS_AUTO_ADOPT_FOREIGN=false)."
                )
                continue
            console.warn(
                f"Adopting foreign-owned file '{rel_key}' (owner={owner_str}): "
                f"copying -> transferring to {target_owner} -> unlinking original "
                "(Drive File ID will change)."
            )
            try:
                copied, unlinked = drive_client.adopt_foreign_file(
                    str(meta["id"]),
                    str(meta["parent_id"]),
                    str(meta["name"]),
                    target_owner,
                )
                new_fid = copied["id"]
                local_path = ws.data_dir / rel_key
                state["files"][rel_key] = {
                    "id": new_fid,
                    "url": f"https://drive.google.com/file/d/{new_fid}/view",
                    "modified_time": copied.get("modifiedTime", ""),
                    "local_sha256": file_sha256(local_path) if local_path.exists() else "",
                }
                if not unlinked:
                    console.warn(
                        f"Could not unlink original '{rel_key}' ({meta['id']}) from its folder — "
                        f"ask {owner_str} to remove the duplicate."
                    )
            except HttpError as exc:
                console.warn(
                    f"Failed adopting '{rel_key}' (original kept intact): {format_http_error(exc)}"
                )

    save_drive_state(ws, state)
    tables = build_ledger_tables(ws, settings)

    sheet_id = _sync_google_sheet(
        settings,
        drive_client,
        sc,
        resolved_root,
        info["sheet_id"] or state.get("sheet_id"),
        tables,
    )
    state["sheet_id"] = sheet_id

    existing_settlements, _ = drive_client.list_drive_tree_files(pn_settlements_id)
    for rpdf in sorted(ws.pn_settlements_dir.glob("*-Settlement.pdf")):
        rid = state["reports"].get(rpdf.name, {}).get("id") or (
            existing_settlements.get(rpdf.name, {}).get("id")
        )
        if rid:
            drive_client.update_file(rid, rpdf, source_mime_type="application/pdf")
            click.secho(f"Updated Settlement PDF: pn/settlements/{rpdf.name} -> {rid}", fg="cyan")
        else:
            res = drive_client.upload_file(
                rpdf,
                pn_settlements_id,
                name=rpdf.name,
                source_mime_type="application/pdf",
            )
            rid = res["id"]
            click.secho(f"Uploaded Settlement PDF: pn/settlements/{rpdf.name} -> {rid}", fg="green")
        state["reports"][rpdf.name] = {
            "id": rid,
            "url": f"https://drive.google.com/file/d/{rid}/view",
        }

    save_drive_state(ws, state)
    console.success(f"\nDone! Drive state saved to {ws.drive_state_path}")
    click.echo(
        f"  {click.style('Root folder   :', fg='cyan', bold=True)} "
        f"https://drive.google.com/drive/folders/{resolved_root}"
    )
    if reg_sheet_id:
        click.echo(
            f"  {click.style('Registry Sheet:', fg='cyan', bold=True)} "
            f"https://docs.google.com/spreadsheets/d/{reg_sheet_id}/edit"
        )
    click.echo(
        f"  {click.style('Ledger Sheet  :', fg='cyan', bold=True)} "
        f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
    )
    for rname, rinfo in state["reports"].items():
        click.echo(
            f"  {click.style('Settlement    :', fg='cyan', bold=True)} {rname} -> {rinfo['url']}"
        )


def run_sync(
    ws: Workspace,
    settings: Settings,
    *,
    root_id: str | None = None,
    month: str | None = None,
    grant: str | None = None,
    skip_config: bool = False,
    force: bool = False,
    client: DriveClient | None = None,
    sheets_client: SheetsClient | None = None,
) -> None:
    """Run pull-drive -> parse -> (build-report) -> push-drive."""
    drive_client = _require_client(ws, settings, client)
    sc = _require_sheets_client(ws, settings, drive_client, sheets_client)
    run_pull_drive(
        ws,
        settings,
        root_id=root_id,
        skip_config=skip_config,
        force=force,
        client=drive_client,
        sheets_client=sc,
    )
    print_parse_summary(ws, settings, month=month)
    if month:
        build_settlement_report(ws, settings, month=month, grant=grant or settings.default_grant)
    run_push_drive(
        ws,
        settings,
        root_id=root_id,
        skip_config=skip_config,
        force=force,
        client=drive_client,
        sheets_client=sc,
    )


def _collect_owned_tree(
    client: DriveClient,
    folder_id: str,
    prefix: str = "",
) -> list[tuple[str, dict[str, Any], str]]:
    entries: list[tuple[str, dict[str, Any], str]] = []
    for it in client.list_folder_items(folder_id):
        name, fid = it.get("name"), it.get("id")
        if not isinstance(name, str) or not isinstance(fid, str):
            continue
        rel = f"{prefix}/{name}" if prefix else name
        entries.append((rel, it, folder_id))
        if is_folder_item(it):
            entries.extend(_collect_owned_tree(client, fid, rel))
    return entries


def run_transfer_ownership(
    ws: Workspace,
    settings: Settings,
    *,
    root_id: str | None = None,
    owner_email: str | None = None,
    dry_run: bool = False,
    adopt: bool = False,
    client: DriveClient | None = None,
) -> dict[str, int]:
    """Transfer existing `ownedByMe` items (and optionally adopt foreign-owned files)."""
    drive_client = _require_client(ws, settings, client)
    state = load_drive_state(ws)
    state.setdefault("files", {})
    resolved_root = resolve_root_id(drive_client, settings, state, root_id)
    target_owner = resolve_transfer_owner(
        drive_client,
        resolved_root,
        settings,
        override_email=owner_email,
        force_enable=True,
    )
    if not target_owner:
        console.warn(
            "No ownership transfer performed (already owner, Shared Drive, or cross-domain)."
        )
        return {
            "transferred": 0,
            "adopted": 0,
            "already_owned": 0,
            "foreign_skipped": 0,
            "failed": 0,
        }

    transferred = 0
    adopted = 0
    already_owned = 0
    foreign_skipped = 0
    failed = 0
    state_dirty = False
    for rel, item, parent_id in _collect_owned_tree(drive_client, resolved_root):
        fid = str(item["id"])
        owner_emails = _item_owner_emails(item)
        if target_owner.lower() in {o.lower() for o in owner_emails}:
            already_owned += 1
            continue
        if item.get("ownedByMe"):
            if dry_run:
                click.secho(f"[DRY-RUN] Would transfer {rel} -> {target_owner}", fg="cyan")
                transferred += 1
                continue
            try:
                drive_client.transfer_ownership(fid, target_owner)
                click.secho(f"Transferred ownership: {rel} -> {target_owner}", fg="green")
                transferred += 1
            except HttpError as exc:
                console.warn(f"Failed transferring {rel} -> {target_owner}: {exc}")
                failed += 1
            continue

        if not _is_foreign_owned(item, target_owner):
            continue
        owner_str = ", ".join(owner_emails) or "unknown"
        if is_folder_item(item) or item.get("mimeType") == SHEET_MIME:
            console.warn(
                f"Foreign-owned folder/Sheet '{rel}' (owner={owner_str}) — "
                "cannot adopt automatically; ask owner to transfer manually."
            )
            foreign_skipped += 1
            continue
        if not adopt:
            console.warn(
                f"Foreign-owned file '{rel}' (owner={owner_str}) — "
                f"re-run with --adopt to copy & transfer to {target_owner}."
            )
            foreign_skipped += 1
            continue
        if dry_run:
            console.warn(
                f"[DRY-RUN] Would adopt (copy -> transfer -> unlink) '{rel}' "
                f"(owner={owner_str}) -> {target_owner} (Drive File ID will change)."
            )
            adopted += 1
            continue
        console.warn(
            f"Adopting foreign-owned file '{rel}' (owner={owner_str}): "
            f"copying -> transferring to {target_owner} -> unlinking original "
            "(Drive File ID will change)."
        )
        try:
            copied, unlinked = drive_client.adopt_foreign_file(
                fid, parent_id, str(item["name"]), target_owner
            )
            new_fid = copied["id"]
            if rel in state["files"]:
                local_path = ws.data_dir / rel
                state["files"][rel] = {
                    "id": new_fid,
                    "url": f"https://drive.google.com/file/d/{new_fid}/view",
                    "modified_time": copied.get("modifiedTime", ""),
                    "local_sha256": file_sha256(local_path) if local_path.exists() else "",
                }
                state_dirty = True
            if not unlinked:
                console.warn(
                    f"Could not unlink original '{rel}' ({fid}) — "
                    f"ask {owner_str} to remove the duplicate."
                )
            adopted += 1
        except HttpError as exc:
            console.warn(
                f"Failed adopting '{rel}' (original kept intact): {format_http_error(exc)}"
            )
            failed += 1

    if state_dirty:
        save_drive_state(ws, state)

    action = "Would transfer" if dry_run else "Transferred"
    adopt_label = "would adopt" if dry_run else "adopted"
    click.secho(
        f"{action} {transferred} item(s), {adopt_label} {adopted} foreign file(s) "
        f"to {target_owner} ({already_owned} already owned, "
        f"{foreign_skipped} foreign skipped, {failed} failed).",
        bold=True,
    )
    return {
        "transferred": transferred,
        "adopted": adopted,
        "already_owned": already_owned,
        "foreign_skipped": foreign_skipped,
        "failed": failed,
    }
