"""The commands that belong to no single component. For now that is ``swish doctor``."""

import typer

from swish.common.doctor import Status, run_doctor


def doctor() -> None:
    """Check this Mac's setup, and create any folders that are missing.

    Safe to run at any time: it creates folders for its own environment only and never changes a file
    that exists.
    """
    checks = run_doctor()
    width = max(len(check.name) for check in checks)
    for check in checks:
        typer.echo(f"  {check.status.value:<8} {check.name:<{width}}  {check.detail}")
    failed = sum(check.status is Status.FAIL for check in checks)
    warned = sum(check.status is Status.WARN for check in checks)
    typer.echo("")
    if failed:
        typer.echo(f"{failed} failed, {warned} to look at.")
        raise typer.Exit(1)
    typer.echo(f"Nothing failed, {warned} to look at." if warned else "Everything is in place.")
