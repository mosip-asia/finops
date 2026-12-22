"""Colored Click console helpers (auto-disabled when piped or NO_COLOR is set)."""

from __future__ import annotations

import click


def header(text: str) -> None:
    """Print a bold cyan section header."""
    click.secho(text, fg="cyan", bold=True)


def badge(
    label: str,
    msg: str,
    *,
    fg: str | None = None,
    bold: bool = True,
    dim: bool = False,
    indent: str = "",
) -> None:
    """Print `{indent}[{label}] {msg}` with a styled bracketed status label."""
    tag = click.style(f"[{label}]", fg=fg, bold=bold, dim=dim)
    body = click.style(msg, dim=dim) if dim else msg
    click.echo(f"{indent}{tag} {body}")


def ok(msg: str) -> None:
    badge("PASS", msg, fg="green")


def warn(msg: str) -> None:
    badge("WARN", msg, fg="yellow")


def fail(msg: str) -> None:
    badge("FAIL", msg, fg="red")


def success(msg: str) -> None:
    """Print a bold green completion/summary message."""
    click.secho(msg, fg="green", bold=True)


def diff_line(line: str, *, indent: str = "  ") -> None:
    """Print one unified-diff line with git-style coloring."""
    rendered = f"{indent}{line}"
    if line.startswith(("+++", "---")):
        click.secho(rendered, fg="cyan", bold=True)
    elif line.startswith("@@"):
        click.secho(rendered, fg="magenta")
    elif line.startswith("+"):
        click.secho(rendered, fg="green")
    elif line.startswith("-"):
        click.secho(rendered, fg="red")
    else:
        click.echo(rendered)
