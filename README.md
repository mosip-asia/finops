# finops

Multi-cloud (GCP/AWS) and SaaS billing reconciliation, Google Sheet ledger sync for **Looker Studio**, and **PN → Settlement** PDF reporting.

This repository is **strictly code, templates, and documentation**. All private configuration, real account IDs, receipts, bank statements, and generated PDFs live in a **shared Google Drive folder** (never committed to Git).

---

## Architecture & Access Model

1. **Central Storage Account** (e.g. `finops-storage@example.org`) owns the single `finops/` folder in Google Drive.
2. **Operators** (owner + future teammates) are granted **Editor** access to `finops/` on their own work Google accounts — no shared passwords needed.
3. **Executives / Finance** receive **Viewer** access to `finops/pn/settlements/` and/or the **Looker Studio** dashboard URL.

```text
GitHub (mosip-asia/finops — public code only)
├── .githooks/pre-commit               ← blocks leaks & private files on every commit
├── pyproject.toml                     ← uv package config, ruff & ty rules
├── src/finops/
│   ├── __init__.py                    ← `finops` CLI entrypoint export
│   ├── cli.py                         ← click CLI subcommands
│   ├── console.py                     ← colored click console helpers (auto-off when piped)
│   ├── models.py                      ← dataclasses & pure date/hash helpers
│   ├── config.py                      ← Workspace, Settings, CSV loaders, Drive state
│   ├── leaks.py                       ← staged/repo leak scanner for pre-commit hook
│   ├── parsers.py                     ← content-based PDF parsers (KBank/GCP/AWS/SaaS)
│   ├── reconcile.py                   ← receipt-to-bank matching engine
│   ├── register.py                    ← interactive unassigned-account registration helper
│   ├── ledger.py                      ← Google Sheets table builders (computed + live seeds)
│   ├── report.py                      ← A4 Settlement PDF generator (red highlights)
│   ├── drive.py                       ← Google Drive API v3 client, auth & .finops-root.json marker
│   ├── sheets.py                      ← Google Sheets API v4 client (live DB tabs & computed tabs)
│   ├── doctor.py                      ← .env, auth, Editor permission & marker checks
│   ├── seed.py                        ← starter `data/` mirror & example CSV generator
│   └── sync.py                        ← status, pull-drive, push-drive, sync
├── .env.example                       ← environment defaults (.env is gitignored)
└── tests/                             ← unit tests with synthetic PDFs & mocked Drive API

Google Drive ("finops/", owned by central storage account)
├── .finops-root.json                 ← marker file verified by `doctor` & `push-drive`
├── README.md                          ← brief folder guide linking back to this Git repo
├── _config/
│   └── Registry                       ← native editable Google Sheet (account -> grant mapper)
├── receipts/                          ← category drop-zone (recursively scanned; YYYY-MM optional)
│   ├── cloud/<YYYY-MM>/               ← GCP & AWS PDFs/PNGs
│   ├── github/                        ← flat or by year
│   ├── zoom/                          ← flat or by year
│   └── subscriptions/                 ← other SaaS (domains, AI tools, etc.)
├── statements/                        ← monthly bank statements + card-proofs/ (keep restricted)
├── pn/
│   ├── requests/                      ← signed PN advance request forms
│   └── settlements/                   ← generated <YYYY-MM>-<GRANT>-Settlement.pdf
└── FinOps Ledger                      ← native Google Sheet (6 tabs) → Looker Studio (Free)
    ├── Invoices, Monthly_Summary, Registry             (auto-regenerated on push-drive)
    └── Promissory_Notes, Historical, Statement_Notes   (live-editable DB)

Local mirror ("data/" — 100% gitignored, matches Google Drive 1-to-1)
├── .drive_state.json                  ← internal sync state (modifiedTime + sha256 + Sheet IDs)
├── _config/registry.csv               ← cached copy of `_config/Registry` Sheet
├── receipts/                          ← downloaded receipts
├── statements/                        ← downloaded statements + card-proofs/
├── pn/
│   ├── requests/                      ← downloaded PN requests
│   └── settlements/                   ← generated <YYYY-MM>-<GRANT>-Settlement.pdf
└── FinOps_Ledger/                     ← local cache of `FinOps Ledger` Sheet
    ├── promissory_notes.csv
    ├── historical.csv
    ├── statement_notes.csv
    └── reconciliation.json
```

---

## Prerequisites

- **Editor** permission on the shared `finops` Google Drive folder from the central storage account (e.g. `finops-storage@example.org`)
- [uv](https://docs.astral.sh/uv/) (Python 3.14 recommended; pinned in `.python-version`)
- **ONE** pure-Python Google Drive + Sheets API auth method (no external Drive CLI needed; enable both **Google Drive API `drive.googleapis.com`** and **Google Sheets API `sheets.googleapis.com`** — both free, no billing required):
  1. **Drop-in `.credentials/` folder *(recommended)*:**
     - **OAuth Desktop login:** enable the Google Drive API in a Google Cloud project, create an OAuth 2.0 Client ID (*Desktop app*), save its JSON as `.credentials/client_secret.json` (gitignored), and run `uv run finops login` (auto-saves `.credentials/token.json`).
     - **Service Account (Shared Drives / CI/CD):** save the key JSON as `.credentials/credentials.json` — auto-detected with no `.env` change needed. *(Note: Service Accounts have 0 GB personal My Drive quota, so uploading new files requires a Google Workspace Shared Drive.)*
  2. **Application Default Credentials (ADC):** run `gcloud auth application-default login --scopes=https://www.googleapis.com/auth/drive`
  3. **Explicit paths (optional):** set `FINOPS_OAUTH_CLIENT_FILE`, `FINOPS_SERVICE_ACCOUNT_FILE`, or `GOOGLE_APPLICATION_CREDENTIALS`

---

## Quick Start

### Finding `FINOPS_DRIVE_ROOT_ID`
Open the shared `finops` folder in Google Drive (either in the central storage account or under **Shared with me** in your own account) and copy the ID right after `/folders/` — ignore any `?usp=...` query string at the end:
```text
https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz?usp=sharing
                                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^
                                       FINOPS_DRIVE_ROOT_ID
```

### `.env` Configuration Reference

| Key | Required | Default | Description |
|---|---|---|---|
| `FINOPS_OAUTH_CLIENT_FILE` | No *(auto-detected)* | *(blank)* | Optional override if OAuth Desktop client JSON is outside `.credentials/` |
| `FINOPS_TOKEN_FILE` | No | `.credentials/token.json` | Local path where `finops login` stores the OAuth token (gitignored) |
| `FINOPS_SERVICE_ACCOUNT_FILE` | No *(auto-detected)* | *(blank)* | Optional override if service account JSON is outside `.credentials/` |
| `FINOPS_DRIVE_ROOT_ID` | Yes *(shared folder)* | *(blank)* | Folder ID of the shared `finops/` root (see above) |
| `FINOPS_DRIVE_ROOT_NAME` | No | `finops` | Root folder name used only if `FINOPS_DRIVE_ROOT_ID` is blank |
| `FINOPS_DRIVE_SHEET_NAME` | No | `FinOps Ledger` | Name of the native Google Sheet created inside `finops/` |
| `FINOPS_REPO_URL` | No | `https://github.com/mosip-asia/finops` | Documentation link placed inside Drive `finops/README.md` |
| `FINOPS_AUTO_TRANSFER_OWNERSHIP` | No | `true` | Auto-transfer newly created Drive items to the root folder's owner (same Workspace domain; skipped on Shared Drives) |
| `FINOPS_AUTO_ADOPT_FOREIGN` | No | `true` | On `push-drive`, warn and adopt foreign-owned raw files (copy → transfer copy → unlink original; never touches folders or Sheets) |
| `FINOPS_DRIVE_OWNER_EMAIL` | No | *(auto-detect)* | Optional override target owner email for ownership transfers (defaults to the `finops/` folder owner) |
| `FINOPS_DEFAULT_GRANT` | No | `GRANT-A` | Default `--grant` code for `build-report` and `sync` |
| `FINOPS_CURRENCY` | No | `THB` | Base reporting currency across Sheet headers and PDFs |
| `FINOPS_REPORT_TITLE` | No | `Cloud Expense Settlement Summary` | Page 1 header title in generated Settlement PDFs |
| `FINOPS_REPORT_FOOTER` | No | `FinOps Settlement Report` | Footer label printed on every page of Settlement PDFs |
| `FINOPS_PARTIAL_MONTHS` | No | *(blank)* | Comma-separated `YYYY-MM` months excluded from the 3-month rolling average (e.g. `2026-12`) |

### For the Owner (First-Time Setup)
1. Create a `finops` folder on the central Google Drive account and share it (**Editor**) with your own work email. Copy its Folder ID into `FINOPS_DRIVE_ROOT_ID` (see above).
2. Install dependencies, enable the pre-commit leak guard, and verify the CLI:
   ```bash
   uv sync
   git config core.hooksPath .githooks
   ```
3. Generate `.env` and starter `data/` mirror files (safe to re-run — skips existing files and never overwrites `.env`):
   ```bash
   uv run finops seed
   ```
   Edit `data/_config/registry.csv` and `data/FinOps_Ledger/*.csv` in **Excel, Numbers**, or any editor (all files under `data/` and `.env` are gitignored).
   Fill in `FINOPS_DRIVE_ROOT_ID` (and any optional keys above) in `.env`.
4. Place your OAuth Desktop client JSON in `.credentials/client_secret.json` and sign in (auto-saves `.credentials/token.json`; skip if using a Service Account JSON in `.credentials/` or `gcloud` ADC):
   ```bash
   uv run finops login
   ```
5. Verify your `.env`, Google Drive API auth, Editor permissions, and target folder before syncing:
   ```bash
   uv run finops doctor
   ```
6. Run an initial push to create `.finops-root.json`, `_config/`, `receipts/` category folders, `statements/`, `pn/requests/`, `pn/settlements/`, and the **`FinOps Ledger`** Google Sheet:
   ```bash
   uv run finops push-drive
   ```
   > **Migrating from an older Drive folder?** Delete your local `data/.drive_state.json` before running `uv run finops push-drive` so it initializes cleanly against the new `FINOPS_DRIVE_ROOT_ID`.

### For Teammates (Onboarding)
1. Grant the teammate **Editor** access on the shared `finops/` folder in Google Drive.
2. Clone this repository and run `uv sync`.
3. Copy `.env.example` → `.env`, set `FINOPS_DRIVE_ROOT_ID`, and place the OAuth client JSON in `.credentials/client_secret.json` (then run `uv run finops login`), or use `gcloud auth application-default login --scopes=https://www.googleapis.com/auth/drive`.
4. Verify `.env`, Editor access, and the `.finops-root.json` folder marker:
   ```bash
   uv run finops doctor
   ```
5. Pull private config and raw files:
   ```bash
   uv run finops pull-drive
   ```

---

## Monthly Workflow (5 Minutes)

1. Drop raw receipts into **`finops/receipts/<category>/`** (`cloud/2026-12/`, `github/`, `zoom/`, `subscriptions/`). Keep original vendor filenames — provider is detected automatically from PDF contents (with folder-name fallback for SaaS).
2. Drop the monthly bank statement PDF into **`finops/statements/`**.
3. Check what changed, then run the pipeline:
   ```bash
   # Preview changes without modifying anything (like `git status` for Drive):
   uv run finops status

   # One-command full cycle:
   uv run finops sync --month 2026-12 --grant GRANT-A

   # Or step by step:
   uv run finops pull-drive
   uv run finops parse --month 2026-12
   uv run finops build-report --month 2026-12 --grant GRANT-A
   uv run finops push-drive
   ```

> **VS Code shortcut:** `.vscode/tasks.json` exposes all `finops` commands under **Terminal → Run Task…** (or `Cmd+Shift+P` → **Tasks: Run Task**), including interactive `YYYY-MM` prompts for monthly sync/parse/report tasks. **`Cmd+Shift+B`** runs **`FinOps: Status`**. Install the recommended **`actboy168.tasks`** extension (`.vscode/extensions.json`) to pin only the three safe buttons (**Doctor**, **Status**, **Pull**) to the bottom Status Bar — write/push tasks stay in **Run Task…**.

   > **Migrating existing or teammate-uploaded files?** Preview with `uv run finops transfer-ownership --dry-run` (add `--adopt` to copy-and-transfer foreign-owned raw receipts and unlink originals — warns and skips folders/Sheets), then run `uv run finops transfer-ownership [--adopt]`. New items uploaded by `push-drive` auto-transfer automatically.

### Safe Change Detection & Conflict Guard
`data/.drive_state.json` tracks Drive's `modifiedTime` and local `sha256` for every synced file:
- **New or replaced receipts/statements** on Drive are pulled automatically (`+X new, ~Y updated, Z unchanged`).
- **Live Sheet protection:** `FinOps Ledger` and `_config/Registry` are native Google Sheets updated in-place on the same Drive File IDs — human-edited tabs are never overwritten on `push-drive`, keeping **Looker Studio**, sharing permissions, and version history intact.
- **In-place cache sync:** `pull-drive` refreshes local caches under `data/_config/registry.csv` and `data/FinOps_Ledger/*.csv` straight from the live Google Sheets.

---

## Configuration vs. Live Google Sheet Database

### Static Mapper Config: `_config/Registry` (Native Google Sheet)
An editable Google Sheet inside `_config/` mapping cloud/SaaS accounts to grants and budget lines (effective-dated; cached locally in `data/_config/registry.csv` on `pull-drive`). Keeping it separate from `FinOps Ledger` lets admins restrict edit access to `_config/`. Use `;` to separate multiple values inside `aliases` or `match_keywords`.
- **Adding a new cloud or SaaS account:** Run `uv run finops register` (or `uv run finops register --pdf <path>`) to interactively register any `UNASSIGNED` account — pre-fills extracted IDs, updates `data/_config/registry.csv`, and appends directly to the live `_config/Registry` Google Sheet.
- **Changing a budget line mid-grant:** Never move Drive folders. Set `to_month` (e.g. `2026-12`) on the old row and add a new row with the same `account_id` and `from_month = 2027-01`.

### Live Database Tabs in `FinOps Ledger` (Cached Locally in `data/FinOps_Ledger/*.csv`)
Growing records live directly inside the native **`FinOps Ledger`** Google Sheet so non-developers can edit them collaboratively with zero CSV merge conflicts:
- **`Promissory_Notes`** — edit columns `A:G` and `K:M` (`PN_ID`, `PN_Request_Date`, `Month`, `Grant`, `Budget_Line`, `PN_Requested_*`, `PN_Received_*`, `Settlement_Date`, `Status`, `Notes`). Columns **`H:J`** (`Settlement_Receipts_*`, `Settlement_Diff_*`, `Settlement_Action` = `Return to Finance` / `Reimburse from Finance` / `Balanced`) are refreshed automatically on every `push-drive`.
- **`Historical`** — preserves legacy receipts, pre-bank-PDF payments, FX overrides, or `reimbursed` statuses.
- **`Statement_Notes`** — annotates or ignores unmatched bank statement rows (`ref_code`, `action`, `note`). Set `action = ignore` to hide reviewed rows (e.g. refunded card holds or delayed settlements) from `parse`.

> **`pull-drive`** downloads these three live tabs into your gitignored local mirror (`data/FinOps_Ledger/promissory_notes.csv`, `data/FinOps_Ledger/historical.csv`, `data/FinOps_Ledger/statement_notes.csv`) alongside any newly dropped receipts/statements. **`push-drive`** never overwrites existing human-edited rows in these tabs — it only refreshes the computed tabs (`Invoices`, `Monthly_Summary`, `Registry`) and the `H:J` formulas on `Promissory_Notes`.

- Set `FINOPS_PARTIAL_MONTHS=2026-12` in `.env` to exclude in-progress months from the trailing 3-month rolling average and next-month PN buffer.

---

## Connecting Looker Studio (Free)

1. Open [Looker Studio](https://lookerstudio.google.com/) and sign in.
2. Click **Create → Report → Google Sheets**.
3. Select **`FinOps Ledger`** → **`Invoices`** tab (*Use first row as headers*).
4. Suggested widgets:
   - **Stacked bar / time series:** Dimension `month`, Breakdown `budget_line`, Metric `paid_thb`.
   - **Scorecards:** `SUM(paid_thb)` and pending total (`status = pending`).
   - **Table:** `invoice_date`, `category`, `budget_line`, `project`, `paid_thb`, `kbank_refs`, `status`, **`drive_url`**.
   - **Controls:** Filters for `category`, `grant`, `budget_line`, `month`, and `project`.
5. Optionally add **`Monthly_Summary`** for the rolling 3-month average and suggested next-month PN (+20% buffer).
6. Share the read-only Looker Studio URL with Executives / Finance.

---

## Development (`uv`, `ruff`, `ty`)

```bash
uv sync
git config core.hooksPath .githooks
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run finops check-leaks
uv run python -m unittest discover -s tests -v
```
