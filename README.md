<div align="center">

# finops

**Multi-cloud (GCP/AWS) & SaaS billing reconciliation, live Google Sheets ledger sync for Looker Studio, and A4 PN → Settlement PDF reporting.**

[![Python 3.11–3.14](https://img.shields.io/badge/python-3.11--3.14-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![uv](https://img.shields.io/badge/package%20manager-uv-DE5FE9?logo=astral&logoColor=white)](https://docs.astral.sh/uv/)
[![Click](https://img.shields.io/badge/CLI-Click-0F172A)](https://click.palletsprojects.com/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![ty](https://img.shields.io/badge/type%20check-ty-00ADD8)](https://github.com/astral-sh/ty)
[![Google Drive & Sheets API](https://img.shields.io/badge/Google-Drive%20v3%20%26%20Sheets%20v4-34A853?logo=googledrive&logoColor=white)](https://developers.google.com/drive)
[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

[Features](#features) · [Architecture](#architecture) · [Quick Start](#quick-start) · [CLI Reference](#cli-reference) · [Workflow](#monthly-workflow) · [Looker Studio](#looker-studio-dashboard) · [Security](#security--development)

</div>

---

> [!IMPORTANT]
> **Public-repo boundary:** This repository contains **code, templates, and documentation only**. All real account IDs, receipts, bank statements, credentials, and generated PDFs live inside a **shared Google Drive folder** (`finops/`) and its gitignored local mirror (`data/`).

---

## Features

| Area | What `finops` does |
| --- | --- |
| **PDF Auto-Detection** | Content-based parsers for **GCP** (monthly statements & legacy invoices), **AWS** (consolidated invoices with linked-account breakdown), **SaaS** (Zoom, GitHub, and custom vendors with folder-name fallback), and **KBank** statements with exact row bounding boxes. |
| **Smart Reconciliation** | Matches single, split-threshold, and FX-converted debit card charges automatically. Skips zero-payment prepaid GCP statements as an audit trail, holds unmatched auto-detected receipts out of totals while preserving `Historical` claims, and supports `Statement_Notes` `action = ignore`. |
| **A4 PN → Settlement PDFs** | Bundles the original vendor invoices/receipts paired with red-highlighted bank proof pages into `<YYYY-MM>-<GRANT>-Settlement.pdf`. Includes **clickable Google Drive links** on Page 1 (`Invoice Filename`, `Bank Ref(s)`, `Source Bank Statements`) and `[Open on Drive]` on every evidence page. |
| **Live Google Sheets DB** | Updates **`FinOps Ledger`** and **`_config/Registry`** **in-place** via Google Sheets API v4 — preserving File IDs, sharing permissions, version history, and Looker Studio bindings. Never overwrites human-edited tabs; refreshes `Promissory_Notes` settlement variance formulas (`H:J`) automatically. |
| **Team-Ready Drive Sync** | Mirrors Drive `finops/` 1-to-1 to local gitignored `data/` using `modifiedTime` + `sha256` change detection, verifies `.finops-root.json` against wrong folders, auto-transfers new item ownership to the central storage account, and can `--adopt` foreign-owned raw uploads. |
| **Interactive Onboarding** | `finops seed` scaffolds a starter `data/` mirror; `finops register` interactively maps `UNASSIGNED` accounts directly into `data/_config/registry.csv` and the live `_config/Registry` Sheet; `finops doctor` validates `.env`, auth, permissions, and folder marker. |
| **Zero-Leak Guard** | Built-in `finops check-leaks` scanner wired to `.githooks/pre-commit` blocks forbidden files (`.env`, `.credentials/`, `*.csv`, `data/`, PDFs, spreadsheets) and non-placeholder emails/secrets before every commit. |

---

## Architecture

A single **Central Storage Account** (e.g. `finops-storage@example.org`) owns `finops/` in Google Drive. Operators edit using their own Google accounts (**Editor** permission, no shared passwords). Executives and Finance consume read-only **Looker Studio** dashboards and **Settlement PDFs**.

```mermaid
flowchart LR
  subgraph GDrive["Google Drive: finops/ (Central Owner)"]
    RAW["receipts/ + statements/ + pn/requests/"]
    REG["_config/Registry (Native Sheet)"]
    LEDGER["FinOps Ledger (6-tab Native Sheet)"]
    PDF["pn/settlements/*.pdf"]
  end

  subgraph Local["Operator Machine (gitignored data/)"]
    MIRROR["data/ (1-to-1 local mirror)"]
    CLI["finops CLI (parse / register / report / sync)"]
  end

  LOOKER["Looker Studio (Read-only Executive Dashboard)"]
  ADMIN["Admin / Finance (Settlement PDFs + Drive Links)"]

  RAW -->|"pull-drive"| MIRROR
  REG -->|"pull-drive (cache)"| MIRROR
  LEDGER -->|"pull-drive (live DB tabs)"| MIRROR
  MIRROR --> CLI
  CLI -->|"push-drive (in-place)"| LEDGER
  CLI -->|"push-drive"| PDF
  LEDGER --> LOOKER
  PDF --> ADMIN
```

<details>
<summary><strong>Repository, Google Drive & Local Mirror Layouts</strong></summary>

```text
GitHub (mosip-asia/finops — public code only)
├── .githooks/pre-commit         ← runs `finops check-leaks --staged`
├── .vscode/                     ← tasks.json + recommended actboy168.tasks
├── .env.example                 ← environment defaults (.env is gitignored)
├── pyproject.toml               ← uv config, ruff & ty rules
├── src/finops/
│   ├── __init__.py              ← CLI entrypoint export
│   ├── cli.py                   ← Click command group & options
│   ├── console.py               ← colored Click console helpers (auto-off when piped)
│   ├── models.py                ← dataclasses & pure date/hash helpers
│   ├── config.py                ← Workspace, Settings, CSV loaders, Drive state
│   ├── leaks.py                 ← staged/repo secret & forbidden-file scanner
│   ├── parsers.py               ← PDF parsers (KBank, GCP, AWS, SaaS)
│   ├── reconcile.py             ← receipt-to-bank matching engine
│   ├── register.py              ← interactive unassigned-account registration
│   ├── ledger.py                ← Google Sheets table builders (computed + seeds)
│   ├── report.py                ← A4 Settlement PDF generator with Drive links
│   ├── drive.py                 ← Drive API v3 client, auth, ownership & marker
│   ├── sheets.py                ← Sheets API v4 client (in-place tab updates)
│   ├── doctor.py                ← .env, auth, Editor permission & marker checks
│   ├── seed.py                  ← starter data/ mirror & example CSV generator
│   └── sync.py                  ← status, pull-drive, push-drive, sync, ownership
└── tests/                       ← 41 unit tests (synthetic PDFs & mocked APIs)
```

```text
Google Drive ("finops/", owned by central storage account)
├── .finops-root.json            ← safety marker verified by doctor & push-drive
├── README.md                    ← brief folder guide linking back to this repo
├── _config/
│   └── Registry                 ← native Google Sheet (account -> grant mapper)
├── receipts/                    ← recursively scanned (YYYY-MM optional)
│   ├── cloud/<YYYY-MM>/         ← GCP & AWS PDFs/PNGs
│   ├── github/                  ← flat or by year
│   ├── zoom/                    ← flat or by year
│   └── subscriptions/           ← other SaaS receipts
├── statements/                  ← monthly bank PDFs + card-proofs/ (restricted)
├── pn/
│   ├── requests/                ← signed PN advance request forms
│   └── settlements/             ← generated <YYYY-MM>-<GRANT>-Settlement.pdf
└── FinOps Ledger                ← native Google Sheet (6 tabs) -> Looker Studio
```

```text
Local mirror ("data/" — 100% gitignored, matches Drive 1-to-1)
├── .drive_state.json            ← sync state (modifiedTime, sha256, Sheet IDs)
├── _config/registry.csv         ← cached copy of _config/Registry Sheet
├── receipts/                    ← downloaded vendor PDFs/PNGs
├── statements/                  ← downloaded bank PDFs + card-proofs/
├── pn/
│   ├── requests/                ← downloaded PN request forms
│   └── settlements/             ← generated <YYYY-MM>-<GRANT>-Settlement.pdf
└── FinOps_Ledger/               ← cached tabs + reconciliation.json
    ├── promissory_notes.csv
    ├── historical.csv
    ├── statement_notes.csv
    └── reconciliation.json
```

</details>

---

## Quick Start

### Prerequisites

- **Editor** access to the shared `finops/` folder from the central storage account (e.g. `finops-storage@example.org`).
- [**uv**](https://docs.astral.sh/uv/) (Python 3.14 recommended; pinned in `.python-version`).
- **One** pure-Python Google auth method with **both** `drive.googleapis.com` and `sheets.googleapis.com` enabled (both free, no billing required):
  1. **Drop-in `.credentials/` folder *(recommended)*:**
     - *OAuth Desktop:* save your OAuth 2.0 Client ID (*Desktop app*) JSON as `.credentials/client_secret.json` and run `uv run finops login` (auto-saves `.credentials/token.json`).
     - *Service Account (Shared Drives / CI):* save the key JSON as `.credentials/credentials.json` (auto-detected). *(Note: Personal My Drive uploads require OAuth because Service Accounts have 0 GB My Drive quota.)*
  2. **Application Default Credentials (ADC):**
     ```bash
     gcloud auth application-default login --scopes=https://www.googleapis.com/auth/drive
     ```
  3. **Explicit path override:** set `FINOPS_OAUTH_CLIENT_FILE`, `FINOPS_SERVICE_ACCOUNT_FILE`, or `GOOGLE_APPLICATION_CREDENTIALS` in `.env`.

### Finding `FINOPS_DRIVE_ROOT_ID`

Open the shared `finops` folder in Google Drive and copy the ID after `/folders/` (ignore any `?usp=...` query string):

```text
https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz?usp=sharing
                                       ^^^^^^^^^^^^^^^^^^^^^^^^^^^
                                       FINOPS_DRIVE_ROOT_ID
```

### Owner (First-Time Setup)

```bash
# 1. Install dependencies & enable the pre-commit leak guard
uv sync
git config core.hooksPath .githooks

# 2. Scaffold .env and starter data/ mirror (safe to re-run; never overwrites .env)
uv run finops seed
#    -> Edit .env and set FINOPS_DRIVE_ROOT_ID
#    -> Edit data/_config/registry.csv & data/FinOps_Ledger/*.csv in Excel/Numbers

# 3. Sign in (skip if using a Service Account JSON or gcloud ADC)
uv run finops login

# 4. Verify .env, auth, Editor access, and target folder
uv run finops doctor

# 5. Create Drive folders, .finops-root.json, README.md, and FinOps Ledger Sheet
uv run finops push-drive
```

> [!TIP]
> **Migrating from an older Drive folder?** Remove `data/.drive_state.json` before running `uv run finops push-drive` so state initializes cleanly against the new `FINOPS_DRIVE_ROOT_ID`.

### Teammates (Onboarding)

```bash
uv sync
git config core.hooksPath .githooks
cp .env.example .env       # set FINOPS_DRIVE_ROOT_ID
uv run finops login        # with .credentials/client_secret.json (or use ADC)
uv run finops doctor       # confirms Editor access & .finops-root.json marker
uv run finops pull-drive   # downloads Registry, live Sheet tabs, and raw PDFs
```

<details>
<summary><strong>Environment Variable Reference (<code>.env</code>)</strong></summary>

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `FINOPS_HOME` | No | *(cwd)* | Optional workspace root directory override (shell env var) |
| `FINOPS_OAUTH_CLIENT_FILE` | No | *(auto-detect)* | Override path if OAuth client JSON is outside `.credentials/` |
| `FINOPS_TOKEN_FILE` | No | `.credentials/token.json` | Where `finops login` caches the OAuth token (gitignored) |
| `FINOPS_SERVICE_ACCOUNT_FILE` | No | *(auto-detect)* | Override path if service account JSON is outside `.credentials/` |
| `FINOPS_DRIVE_ROOT_ID` | **Yes** *(shared)* | *(blank)* | Folder ID of the shared `finops/` root |
| `FINOPS_DRIVE_ROOT_NAME` | No | `finops` | Root folder name used only when `FINOPS_DRIVE_ROOT_ID` is blank |
| `FINOPS_DRIVE_SHEET_NAME` | No | `FinOps Ledger` | Name of the native Google Sheet inside `finops/` |
| `FINOPS_REPO_URL` | No | `https://github.com/mosip-asia/finops` | Repo URL embedded inside Drive `finops/README.md` |
| `FINOPS_AUTO_TRANSFER_OWNERSHIP` | No | `true` | Auto-transfer newly created Drive items to the folder owner (same Workspace domain; skipped on Shared Drives) |
| `FINOPS_AUTO_ADOPT_FOREIGN` | No | `true` | On `push-drive`, warn and adopt foreign-owned raw files (copy → transfer copy → unlink original; skips folders/Sheets) |
| `FINOPS_DRIVE_OWNER_EMAIL` | No | *(auto-detect)* | Optional override target owner email for ownership transfers |
| `FINOPS_DEFAULT_GRANT` | No | `GRANT-A` | Default `--grant` value for `build-report` and `sync` |
| `FINOPS_CURRENCY` | No | `THB` | Base reporting currency across Sheet headers and Settlement PDFs |
| `FINOPS_REPORT_TITLE` | No | `Cloud Expense Settlement Summary` | Page 1 header title in Settlement PDFs |
| `FINOPS_REPORT_FOOTER` | No | `FinOps Settlement Report` | Footer label printed on every page of Settlement PDFs |
| `FINOPS_PARTIAL_MONTHS` | No | *(blank)* | Comma-separated `YYYY-MM` months excluded from the 3-month rolling average |

</details>

---

## CLI Reference

| Command | Alias | Key Flags | Purpose |
| --- | --- | --- | --- |
| `finops login` | — | `--client-secrets`, `--token-file` | Sign in to Google Drive & Sheets APIs via OAuth Desktop flow |
| `finops seed` | — | `--force` | Generate starter `data/` mirror folders and example CSV files |
| `finops doctor` | `check` | `--root-id` | Verify `.env`, auth, Editor access, and `.finops-root.json` marker |
| `finops status` | — | `--root-id` | Preview Drive vs. local changes without modifying any file |
| `finops pull-drive` | — | `--root-id`, `--skip-config`, `--force` | Pull `_config/Registry`, live Sheet tabs, and new/updated raw files |
| `finops parse` | — | `--month YYYY-MM` | Parse PDFs, reconcile against bank statements, write `reconciliation.json` |
| `finops register` | — | `--pdf FILE`, `--local-only` | Interactively register unassigned accounts into local cache & live Sheet |
| `finops build-report` | — | `--month YYYY-MM`, `--grant` | Build A4 `<YYYY-MM>-<GRANT>-Settlement.pdf` with clickable Drive links |
| `finops push-drive` | `upload-drive` | `--root-id`, `--skip-config`, `--force` | Sync `_config/Registry`, raw files, `FinOps Ledger` (in-place), & PDFs |
| `finops sync` | — | `--month`, `--grant`, `--root-id`, `--skip-config`, `--force` | Full cycle: `pull-drive → parse → (build-report) → push-drive` |
| `finops transfer-ownership` | — | `--root-id`, `--owner`, `--dry-run`, `--adopt` | Transfer your items (and optionally adopt foreign raw files) to folder owner |
| `finops check-leaks` | — | `--staged` | Scan tracked/staged files for forbidden paths, secrets, and real emails |

---

## Monthly Workflow

1. Drop vendor invoices/receipts into **`finops/receipts/<category>/`** (`cloud/2026-12/`, `github/`, `zoom/`, `subscriptions/`). Keep original vendor filenames.
2. Drop the monthly bank statement PDF into **`finops/statements/`**.
3. Preview changes and run the cycle:
   ```bash
   # Preview changes safely (read-only, like `git status`)
   uv run finops status

   # One-command full monthly cycle
   uv run finops sync --month 2026-12 --grant GRANT-A

   # Optional: register any new UNASSIGNED account shown by `parse`
   uv run finops register

   # Optional: preview & adopt teammate-uploaded raw files to the central owner
   uv run finops transfer-ownership --dry-run --adopt
   uv run finops transfer-ownership --adopt
   ```

> [!TIP]
> **VS Code Tasks:** `.vscode/tasks.json` exposes all commands under **Terminal → Run Task…** with interactive `YYYY-MM` prompts (**`Cmd+Shift+B`** runs `FinOps: Status`). Install the recommended **`actboy168.tasks`** extension to pin only the three safe Status Bar buttons (**Doctor**, **Status**, **Pull**).

---

## Google Sheets Schema & Reconciliation Rules

### Spreadsheet Tabs (`_config/Registry` & `FinOps Ledger`)

| Spreadsheet | Tab | Mode | Purpose |
| --- | --- | --- | --- |
| `_config/Registry` | `Registry` | **Live-editable** *(cached)* | Effective-dated mapper (`account_id`, `billing_account_id`, `provider`, `project`, `currency`, `from_month`, `to_month`, `grant`, `budget_line`, `aliases`, `match_keywords`). Use `;` to separate multiple aliases/keywords. |
| `FinOps Ledger` | `Invoices` | Auto-regenerated | Flat Looker Studio schema (`F = category`, `L = paid_thb`, `Q = drive_url`). |
| `FinOps Ledger` | `Monthly_Summary` | Auto-regenerated | `SUMIFS` by budget line, MoM %, 3-month rolling avg, & next-month PN (+20% buffer). |
| `FinOps Ledger` | `Registry` | Auto-regenerated | Read-only mirror of account assignments for executives. |
| `FinOps Ledger` | `Promissory_Notes` | **Live-editable** *(H:J computed)* | **PN vs. Settlement** tracker. Edit `A:G` & `K:M`; `push-drive` refreshes `H:J` formulas. |
| `FinOps Ledger` | `Historical` | **Live-editable** *(cached)* | Legacy receipts, pre-bank-PDF payments, FX overrides, and `reimbursed` status. |
| `FinOps Ledger` | `Statement_Notes` | **Live-editable** *(cached)* | Annotate or ignore unmatched bank rows (`ref_code`, `action`, `note`). |

### Domain Terminology & Parse Rules

- **PN (Promissory Note)** = advance cash requested & received upfront (`PN_Requested_*`, `PN_Received_*`).
- **Settlement** = actual receipts submitted (`Settlement_Receipts_*`, auto-summed from `Invoices` via `SUMIFS`):
  - `Settlement_Diff_* = PN_Received - Settlement_Receipts`
  - `Settlement_Action` = **`Return to Finance`** (`> 0`), **`Reimburse from Finance`** (`< 0`), or **`Balanced`**.
- **Zero-payment statements** (e.g., GCP prepaid-credit statements with `Total payments received = 0.00`) are skipped from totals/Invoices while keeping the PDF on Drive as an audit trail.
- **Unmatched auto-detected receipts** (no matching bank statement row yet) are listed under `--- Unmatched Receipts (excluded from Invoices/totals) ---` and automatically appear once the statement PDF lands. `Historical` rows without bank matches stay included.
- **Reviewed bank rows** can be suppressed from `parse` warnings by adding `action = ignore` in `FinOps Ledger → Statement_Notes`.

---

## Looker Studio Dashboard

Connect [**Looker Studio**](https://lookerstudio.google.com/) directly to **`FinOps Ledger`** (`Invoices` and `Promissory_Notes` tabs — skip `Monthly_Summary` so its forecast footer rows don't mix into charts):

1. **Page 1 — `Expense Overview` (`Invoices`):**
   - **Calculated fields:**
     - `Receipt_Link` (URL): `HYPERLINK(drive_url, invoice_file)`
     - `Pending_THB` (Currency `THB`): `CASE WHEN status = "pending" THEN paid_thb ELSE 0 END`
   - **Filters:** `month`, `grant`, `budget_line`, `category`, `status`
   - **Scorecards:** Total Spend (`paid_thb`), Pending Settlement (`Pending_THB`), Reimbursed (`paid_thb` filtered to `status = reimbursed`), Invoices Count (`Record Count`)
   - **Charts:** Stacked Column (`month` as **Year Month**, breakdown `budget_line`, metric `paid_thb`) + Donut (`project`, metric `paid_thb`)
   - **Table:** `month`, `invoice_date`, `budget_line`, `project`, `category`, `Receipt_Link`, `kbank_refs`, `status`, `paid_thb` (summary row ON)
2. **Page 2 — `PN vs. Settlement` (`Promissory_Notes`):**
   - **Filters:** `Month`, `Grant`, `Status`
   - **Scorecards:** PN Received, Settlement Receipts, Net Variance (`Settlement_Diff_THB`), Open PNs (`Status = Open`)
   - **Table:** `PN_ID`, `Month`, `Grant`, `Budget_Line`, `Settlement_Action`, `Status`, `Notes`, and all four THB metrics with conditional row formatting on `Settlement_Action` (`Return to Finance` = amber, `Reimburse from Finance` = red, `Balanced` = green).

> [!NOTE]
> Use **Owner's Credentials** in Looker Studio so executives can view the dashboard with a single read-only link. Admins who click `Receipt_Link` (or download PDFs from Page 1 of the Settlement PDF) need **Viewer** access to `finops/receipts/` and `finops/statements/` on Google Drive.

---

## Security & Development

- **Zero-leak pre-commit hook:** Run `git config core.hooksPath .githooks` once per clone. Every commit executes `uv run --offline finops check-leaks --staged`, blocking `.env`, `.credentials/`, `*.csv`, `data/`, PDFs, spreadsheets, secrets, and non-placeholder email domains.
- **In-place safety:** `push-drive` never deletes or replaces `FinOps Ledger` or `_config/Registry`, preserving File IDs, sharing permissions, version history, and Looker Studio links.
- **Local verification suite:**
  ```bash
  uv sync
  uv run ruff format --check .
  uv run ruff check .
  uv run ty check
  uv run finops check-leaks
  uv run python -m unittest discover -s tests -v
  ```

---

<div align="center">
  <sub>Licensed under the <a href="LICENSE">Apache License 2.0</a> · Built with <code>uv</code>, <code>click</code>, <code>pymupdf</code>, <code>ruff</code>, and <code>ty</code>.</sub>
</div>
