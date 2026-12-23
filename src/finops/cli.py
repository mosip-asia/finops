"""Click CLI entrypoint for the `finops` command."""

from __future__ import annotations

from dataclasses import dataclass

import click

from finops.config import Settings, Workspace, load_dotenv
from finops.doctor import run_doctor
from finops.drive import run_oauth_login
from finops.leaks import run_leak_check
from finops.reconcile import print_parse_summary
from finops.register import run_register
from finops.report import build_settlement_report
from finops.seed import run_seed
from finops.sync import (
    run_pull_drive,
    run_push_drive,
    run_status,
    run_sync,
    run_transfer_ownership,
)


@dataclass(frozen=True)
class CliContext:
    """Shared workspace and runtime settings passed to Click subcommands."""

    ws: Workspace
    settings: Settings


pass_cli = click.make_pass_decorator(CliContext)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Cloud & SaaS FinOps Settlement Pipeline."""
    ws = Workspace.from_root()
    load_dotenv(ws.env_path)
    ctx.obj = CliContext(ws=ws, settings=Settings.from_env())


@cli.command(help="Sign in to Google Drive & Sheets APIs via OAuth Desktop flow.")
@click.option(
    "--client-secrets",
    default=None,
    help="Path to OAuth Desktop client secrets JSON (overrides FINOPS_OAUTH_CLIENT_FILE).",
)
@click.option(
    "--token-file",
    default=None,
    help="Path to save the OAuth token JSON (overrides FINOPS_TOKEN_FILE).",
)
@pass_cli
def login(state: CliContext, client_secrets: str | None, token_file: str | None) -> None:
    run_oauth_login(
        state.ws,
        state.settings,
        client_secrets_override=client_secrets,
        token_file_override=token_file,
    )


@cli.command(help="Generate starter data/ mirror folders and example CSV files.")
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite existing starter CSV files (never overwrites .env).",
)
@pass_cli
def seed(state: CliContext, force: bool) -> None:
    run_seed(state.ws, state.settings, force=force)


@cli.command(help="Check .env, Drive API auth, Editor access, and .finops-root.json marker.")
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@pass_cli
def doctor(state: CliContext, root_id: str | None) -> None:
    run_doctor(state.ws, state.settings, root_id_override=root_id)


@cli.command(name="check", help="Alias for doctor.")
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@pass_cli
def check_cmd(state: CliContext, root_id: str | None) -> None:
    run_doctor(state.ws, state.settings, root_id_override=root_id)


@cli.command(name="check-leaks", help="Scan staged or non-ignored files for sensitive leaks.")
@click.option("--staged", is_flag=True, help="Scan only Git staged files (for pre-commit hooks).")
@pass_cli
def check_leaks(state: CliContext, staged: bool) -> None:
    if run_leak_check(state.ws, staged_only=staged):
        raise SystemExit(1)


@cli.command(help="Show Drive vs. local changes without modifying files.")
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@pass_cli
def status(state: CliContext, root_id: str | None) -> None:
    run_status(state.ws, state.settings, root_id=root_id)


@cli.command(name="pull-drive", help="Download new/updated files from Google Drive.")
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@click.option("--skip-config", is_flag=True, help="Skip pulling _config/Registry Sheet.")
@click.option(
    "--force",
    is_flag=True,
    help="Re-download raw files regardless of modifiedTime.",
)
@pass_cli
def pull_drive(
    state: CliContext,
    root_id: str | None,
    skip_config: bool,
    force: bool,
) -> None:
    run_pull_drive(
        state.ws,
        state.settings,
        root_id=root_id,
        skip_config=skip_config,
        force=force,
    )


@cli.command(help="Parse PDFs and reconcile against bank statements.")
@click.option("--month", default=None, help="Month to print summary check for (YYYY-MM).")
@pass_cli
def parse(state: CliContext, month: str | None) -> None:
    print_parse_summary(state.ws, state.settings, month=month)


@cli.command(help="Interactively register unassigned accounts into _config/Registry.")
@click.option(
    "--pdf",
    "pdf_path",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="Inspect a specific receipt PDF instead of scanning unassigned accounts.",
)
@click.option(
    "--local-only",
    is_flag=True,
    help="Update local data/_config/registry.csv without appending to Google Sheets.",
)
@pass_cli
def register(state: CliContext, pdf_path: str | None, local_only: bool) -> None:
    run_register(state.ws, state.settings, pdf_path=pdf_path, local_only=local_only)


@cli.command(name="build-report", help="Generate A4 PN Settlement PDF.")
@click.option("--month", required=True, help="Target month (YYYY-MM).")
@click.option("--grant", default=None, help="Grant code override.")
@pass_cli
def build_report(state: CliContext, month: str, grant: str | None) -> None:
    build_settlement_report(
        state.ws,
        state.settings,
        month=month,
        grant=grant or state.settings.default_grant,
    )


@cli.command(
    name="push-drive",
    help="Sync _config/Registry, raw files, FinOps Ledger (in-place), and Settlement PDFs.",
)
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@click.option("--skip-config", is_flag=True, help="Skip syncing _config/Registry Sheet.")
@click.option("--force", is_flag=True, help="Force push even if remote state changed.")
@pass_cli
def push_drive(
    state: CliContext,
    root_id: str | None,
    skip_config: bool,
    force: bool,
) -> None:
    run_push_drive(
        state.ws,
        state.settings,
        root_id=root_id,
        skip_config=skip_config,
        force=force,
    )


@cli.command(name="upload-drive", help="Alias for push-drive.")
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@click.option("--skip-config", is_flag=True, help="Skip syncing _config/Registry Sheet.")
@click.option("--force", is_flag=True, help="Force push even if remote state changed.")
@pass_cli
def upload_drive(
    state: CliContext,
    root_id: str | None,
    skip_config: bool,
    force: bool,
) -> None:
    run_push_drive(
        state.ws,
        state.settings,
        root_id=root_id,
        skip_config=skip_config,
        force=force,
    )


@cli.command(help="Run pull-drive -> parse -> (build-report) -> push-drive.")
@click.option("--month", default=None, help="Target month for Settlement PDF (YYYY-MM).")
@click.option("--grant", default=None, help="Grant code override.")
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@click.option("--skip-config", is_flag=True, help="Skip syncing _config/Registry Sheet.")
@click.option("--force", is_flag=True, help="Force overwrite on conflicts.")
@pass_cli
def sync(
    state: CliContext,
    month: str | None,
    grant: str | None,
    root_id: str | None,
    skip_config: bool,
    force: bool,
) -> None:
    run_sync(
        state.ws,
        state.settings,
        root_id=root_id,
        month=month,
        grant=grant or state.settings.default_grant,
        skip_config=skip_config,
        force=force,
    )


@cli.command(
    name="transfer-ownership",
    help="Transfer existing items under finops/ owned by you to the shared folder owner.",
)
@click.option("--root-id", default=None, help="Google Drive root folder ID override.")
@click.option("--owner", default=None, help="Target owner email override.")
@click.option("--dry-run", is_flag=True, help="Preview items without transferring ownership.")
@click.option(
    "--adopt",
    is_flag=True,
    help="Copy foreign-owned raw files, transfer copies to owner, and unlink originals.",
)
@pass_cli
def transfer_ownership(
    state: CliContext,
    root_id: str | None,
    owner: str | None,
    dry_run: bool,
    adopt: bool,
) -> None:
    run_transfer_ownership(
        state.ws,
        state.settings,
        root_id=root_id,
        owner_email=owner,
        dry_run=dry_run,
        adopt=adopt,
    )


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
