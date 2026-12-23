# finops — Workspace Guidelines

## Python Engineering Preferences
- **Toolchain & Layout:** Use **`uv`** with `pyproject.toml` and `src/finops/` (no loose single-file scripts). Keep `pyproject.toml`, `.python-version`, and `uv.lock` aligned; omit personal emails from `authors`. Format/lint with **`ruff`** and type-check with **`ty`**.
- **CLI Design:** Use **`click`** (`@click.group`, `@click.option`, `click.testing.CliRunner`) instead of `argparse`. Resolve `.env`-driven defaults inside commands via `ctx.obj` rather than at import time.
- **Modularity:** Keep modules focused and single-responsibility (~100–400 lines). Pass explicit frozen dataclasses (`Workspace`, `Settings`) instead of module-level global path state, and split tests to mirror `src/finops/`.
- **Human-Operated Config:** Prefer **flat CSV files** read with `utf-8-sig` (Excel/Google Sheets BOM-safe) over nested YAML when non-engineers edit config. Keep secrets and environment-specific IDs in gitignored `.env`, paired with `.env.example`.
- **Console & CLI Ergonomics:** Use colored `click.secho` / `click.style` helpers in `finops.console` (auto-disabled when piped or `NO_COLOR` is set) instead of bare `print()`.
- **Self-Contained Google APIs & Auth:** Use pure-Python Google Drive API v3 + Sheets API v4 (no external `gdrive` CLI or `openpyxl`). Auto-discover OAuth/service-account JSONs from gitignored repo-root `.credentials/` (`0o700` dir, `0o600` token).
- **Generated Starter Config & Safe Editor Tasks:** Generate starter `data/` mirror CSVs via `uv run finops seed` rather than committing `*.example.csv`. In `.vscode/tasks.json`, pin only read-safe tasks (`Doctor`, `Status`, `Pull`) to the Status Bar; keep write/push tasks hidden in **Run Task…**.
- **Post-Refactor Hygiene:** After architectural changes, prune unused functions, constants, stale state keys, and drifted docstrings/CLI help/`README.md` references.

## Domain Terminology: PN vs. Settlement
- **PN (Promissory Note)** = advance cash requested and received upfront (`PN_Requested_*`, `PN_Received_*` in `FinOps Ledger → Promissory_Notes`, cached at `data/FinOps_Ledger/promissory_notes.csv`).
- **Settlement** = submitting actual receipts (`Settlement_Receipts_<CURR>`, auto-summed from `Invoices` via `SUMIFS`), which may differ from the PN amount.
- Always compute and preserve the variance and action on the `Promissory_Notes` tab:
  - `Settlement_Diff_<CURR>` = `PN_Received - Settlement_Receipts`
  - `Settlement_Action` = `Return to Finance` (`> 0`), `Reimburse from Finance` (`< 0`), or `Balanced`.
- Do not revert terminology back to "advances" or "cleared".

## Public-Repo Safety Boundary
- This repository is **Public**: track only generic code (`src/finops/`), tests (`tests/`), `README.md`, `LICENSE`, `.env.example`, and `.vscode/`.
- Never commit `.env`, `.credentials/`, `.finops-token.json`, `client_secret*.json`, `*.csv`, `drive_state.json`, `data/`, `out/`, PDFs, PNGs, or spreadsheets.
- Never place real org emails, central storage emails, account IDs, Drive IDs, or real Looker Studio report URLs in tracked files or docs; use `example.org` placeholders only.
- Keep `.githooks/pre-commit` (`uv run --offline finops check-leaks --staged`) passing on every commit.
- Run `git check-ignore` on private files and a leak grep across `git ls-files --cached --others --exclude-standard` after adding docs, templates, or config migrations.

## Google Drive Shared-Folder Architecture & Safety Invariants
- Expected Drive root layout (`finops/`, owned by a central storage account and shared with individual Editor accounts via `FINOPS_DRIVE_ROOT_ID`), mirrored 1-to-1 locally under gitignored `data/` (`data/.drive_state.json`, `data/_config/registry.csv`, `data/FinOps_Ledger/{promissory_notes,historical,statement_notes}.csv`, `data/FinOps_Ledger/reconciliation.json`, `data/pn/settlements/*.pdf`):
  - `.finops-root.json` (folder marker verified by `doctor` and `push-drive`)
  - `README.md` (brief Drive folder guide linking back to the Git repo, kept updated by `push-drive`)
  - `_config/` (`Registry` native editable Google Sheet account-to-grant mapper, cached locally in `data/_config/registry.csv`)
  - `receipts/` (category-first, recursively scanned; `cloud/<YYYY-MM>/` and flat `github/`, `zoom/`, `subscriptions/`)
  - `statements/` (monthly bank PDFs + `card-proofs/`)
  - `pn/requests/` and `pn/settlements/` (`<YYYY-MM>-<GRANT>-Settlement.pdf`)
  - `FinOps Ledger` (native Google Sheet feeding Looker Studio: computed tabs `Invoices`, `Monthly_Summary`, `Registry`; live-editable DB tabs `Promissory_Notes`, `Historical`, `Statement_Notes`, cached locally in `data/FinOps_Ledger/*.csv`)
- Never replace or delete/re-upload `FinOps Ledger` or `_config/Registry` on Drive; always update **in-place** via Google Sheets API v4 / Drive API v3 to preserve File IDs, sharing permissions, version history, and Looker Studio connections. Never overwrite human-edited rows in `_config/Registry`, `Promissory_Notes`, `Historical`, or `Statement_Notes` (only refresh computed formulas `H:J` on `Promissory_Notes`).
- Preserve automatic change detection (`modifiedTime` + local `sha256`), ownership auto-transfer to the central storage owner on newly created My Drive items (same domain; skipped on Shared Drives), and the wrong-folder guard checking `.finops-root.json`.
- Keep all Excel `SUMIFS` column references synchronized whenever `Invoices` columns change (currently `F = category`, `L = paid_thb`).

## Reconciliation, Live-Sheet & Report Invariants
- **Live Sheets Are Source of Truth:** `_config/Registry` and `FinOps Ledger` (`Promissory_Notes`, `Historical`, `Statement_Notes`) are authoritative. Never edit only local cache CSVs under `data/` for persistent changes (`pull-drive` will overwrite them); update the live Sheet tab in-place (preserving existing rows) and run `pull-drive` to refresh the cache.
- **Zero-Payment & Unmatched Auto-Detected Receipts:**
  - GCP monthly statements with `Total payments received = 0.00` (e.g., prepaid credit consumption) return `total_payments_thb = 0.0` (`is_statement = True`) and are routed to `zero_payment_receipts` (excluded from `Invoices`/totals; PDF kept on Drive as an audit trail). Legacy GCP invoices (non-statements) return `None`.
  - Auto-detected receipts with no matching bank statement transaction (`not refs`) are routed to `unmatched_receipts` (excluded from `Invoices`/totals) and surface automatically once the bank PDF arrives.
  - Populate `unassigned_accounts` **before** filtering so `uv run finops register` still detects unregistered accounts without a bank statement match.
  - Never filter out `Historical` entries lacking bank statement matches.
- **Statement Ignore Rules:** `Statement_Notes` uses the 3-column schema (`ref_code`, `action`, `note`); `action = ignore` suppresses reviewed unmatched bank rows from `parse` warnings.
- **Settlement PDF Links:** Preserve clickable Google Drive `LINK_URI` annotations in `data/pn/settlements/<YYYY-MM>-<GRANT>-Settlement.pdf` — Page 1 (`Invoice Filename`, `Bank Ref(s)`, and `Source Bank Statements` list below `GRAND TOTAL`) and `[Open on Drive]` on every evidence page header.
- **Ownership & Foreign File Adoption:** Keep `--adopt` restricted to raw files (copy → transfer copy → unlink original only after both succeed); never adopt folders or Google Sheets.

## Verification Before Finishing Changes
```bash
uv run ruff format --check .
uv run ruff check .
uv run ty check
uv run finops check-leaks
uv run python -m unittest discover -s tests -v
```
