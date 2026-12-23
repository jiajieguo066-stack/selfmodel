"""SelfModel command-line interface."""

from __future__ import annotations

import json
import os
import webbrowser
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from . import __version__, db, envfile, importer, llm, model, paths
from .config import default_key_env, load, save_llm
from .install import install_client
from .mcp_server import run_stdio
from .runtime import daemon_running, start_daemon, stop_daemon

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Local-first personal memory runtime.")
model_app = typer.Typer(help="Build, inspect, export, and open the personal model.")
llm_app = typer.Typer(help="Configure the optional LLM provider.")
app.add_typer(model_app, name="model")
app.add_typer(llm_app, name="llm")
console = Console()


def _init() -> None:
    paths.ensure_root()
    load()
    with db.cursor():
        pass


@app.callback()
def _callback() -> None:
    """SelfModel CLI."""


@app.command()
def version() -> None:
    """Print the package version."""
    console.print(__version__)


@app.command()
def start(foreground: bool = typer.Option(False, "--foreground", help="Run the HTTP server in this process.")) -> None:
    """Start the loopback HTTP daemon."""
    _init()
    result = start_daemon(foreground=foreground)
    if not result.get("ok"):
        console.print(f"[red]{result}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]SelfModel listening on {result.get('url')}[/green]")


@app.command()
def stop() -> None:
    """Stop the loopback HTTP daemon."""
    _init()
    result = stop_daemon()
    console.print(result)


@app.command()
def status() -> None:
    """Show daemon and data-root status."""
    _init()
    cfg = load()
    running = daemon_running(cfg.root)
    table = Table(title="SelfModel status")
    table.add_column("key")
    table.add_column("value")
    table.add_row("root", str(cfg.root))
    table.add_row("daemon", "running" if running else "stopped")
    table.add_row("url", f"http://{cfg.runtime.host}:{cfg.runtime.port}")
    table.add_row("llm", "configured" if cfg.llm_configured() else "heuristic")
    with db.cursor(cfg.root) as conn:
        captures = conn.execute("SELECT COUNT(*) AS n FROM captures").fetchone()["n"]
        memories = conn.execute("SELECT COUNT(*) AS n FROM memories").fetchone()["n"]
    table.add_row("captures", str(captures))
    table.add_row("memories", str(memories))
    console.print(table)


@app.command("import-data")
def import_data(
    path: Path = typer.Argument(..., exists=True, readable=True, help="Markdown folder, Obsidian vault, or Notion export."),
    source: str = typer.Option("auto", "--source", help="folder, obsidian, notion, or auto."),
    build: bool = typer.Option(False, "--build/--no-build", help="Run model build after import."),
) -> None:
    """Read-only import of local Markdown history."""
    _init()
    source_type = None if source == "auto" else source
    result = importer.import_data(path, source_type=source_type)
    console.print(
        f"[green]Imported {result.imported}[/green] new/changed; "
        f"{result.unchanged} unchanged; {result.skipped} skipped; source={result.source_type}"
    )
    if build:
        built = model.run_model_build()
        console.print(f"model build: {built.status} points={built.stats['points']}")


@app.command()
def mcp() -> None:
    """Run the MCP server over stdio. Exits on stdin EOF."""
    _init()
    run_stdio()


@app.command()
def install(
    client: str = typer.Argument(..., help="claude-code|codex|cursor-agent|claude-desktop|opencode|mcp-json"),
    filename: Optional[str] = typer.Option(None, "--filename", help="Output path for mcp-json."),
) -> None:
    """Register SelfModel as a local stdio MCP server."""
    _init()
    result = install_client(client, filename=filename)
    console.print(f"[green]Installed {result['client']}[/green] → {result['path']}")


@model_app.command("build")
def model_build(
    wait_seconds: float = typer.Option(30.0, "--wait-seconds"),
    no_wait: bool = typer.Option(False, "--no-wait"),
) -> None:
    """Run the shared Point/Line/Face/Volume/Root build."""
    _init()
    try:
        result = model.run_model_build(wait_seconds=wait_seconds, no_wait=no_wait)
    except model.ModelBuildBusy as exc:
        console.print(f"[yellow]busy: {exc}[/yellow]")
        raise typer.Exit(2) from exc
    stats = result.stats
    console.print(
        f"[bold]model build: {result.status}[/bold]  "
        f"points={stats['points']} lines={stats['evolution_lines'] + stats['relation_lines']} "
        f"faces={stats['faces']} volumes={stats['volumes']} roots={stats['roots']}"
    )
    console.print(f"manifest: {result.manifest_path}")
    if result.human_path:
        console.print(f"HUMAN.md: {result.human_path}")
    elif paths.human_md().exists():
        console.print("[yellow]HUMAN.md exists and is not managed; left unchanged.[/yellow]")


@model_app.command("status")
def model_status() -> None:
    """Show live model readiness and geometry counts."""
    _init()
    with db.cursor() as conn:
        info = model.model_status(conn)
    stats = info["stats"]
    console.print(
        f"[bold]model: {'ready' if info['ready'] else 'not ready'}[/bold]  "
        f"points={stats['points']} lines={stats['evolution_lines'] + stats['relation_lines']} "
        f"faces={stats['faces']} volumes={stats['volumes']} roots={stats['roots']}"
    )
    if info["issues"]:
        console.print("issues: " + ", ".join(info["issues"]))
    console.print(f"build status: {info['build']['status']}")
    console.print(f"last build: {info['build'].get('build_id') or 'none'}")


@model_app.command("export")
def model_export(
    out: str = typer.Option("", "--out", help="Output JSON path."),
    raw: bool = typer.Option(False, "--raw", help="Include unredacted local text."),
) -> None:
    """Export the current snapshot; redacted by default."""
    _init()
    if raw:
        console.print("[yellow]warning: --raw may contain sensitive personal data[/yellow]")
    with db.cursor() as conn:
        path = model.export_snapshot(conn, out_path=Path(out) if out else None, raw=raw)
    mode = oct(path.stat().st_mode & 0o777)
    console.print(f"model snapshot: {path} mode={mode}")


@model_app.command("open")
def model_open() -> None:
    """Open the local model viewer through a short-lived browser capability."""
    _init()
    cfg = load()
    if not daemon_running(cfg.root):
        start_daemon(foreground=False)
    token = envfile.ensure_local_token(cfg.root)
    import httpx

    response = httpx.post(
        f"http://{cfg.runtime.host}:{cfg.runtime.port}/auth/browser-bootstrap",
        headers={"Authorization": f"Bearer {token}"},
        timeout=5.0,
    )
    response.raise_for_status()
    url = response.json()["url"]
    console.print(url)
    try:
        webbrowser.open(url)
    except Exception:
        pass


@llm_app.command("setup")
def llm_setup(
    provider: str = typer.Option(..., "--provider", help="openai, anthropic, or a compatible name."),
    protocol: str = typer.Option(..., "--protocol", help="openai or anthropic."),
    model_name: str = typer.Option(..., "--model"),
    base_url: str = typer.Option("", "--base-url"),
    api_key: str = typer.Option("", "--api-key", help="Stored in the owner-only env file."),
    api_key_env: str = typer.Option("", "--api-key-env"),
) -> None:
    """Write LLM routing to config.toml and the credential to env."""
    _init()
    cfg = load()
    protocol = protocol.strip().lower()
    if protocol not in {"openai", "anthropic"}:
        console.print("[red]protocol must be openai or anthropic[/red]")
        raise typer.Exit(2)
    cfg.llm.provider = provider
    cfg.llm.protocol = protocol
    cfg.llm.model = model_name
    cfg.llm.base_url = base_url
    cfg.llm.api_key_env = api_key_env or default_key_env(protocol)
    save_llm(cfg)
    if api_key:
        envfile.set_secret(cfg.llm.api_key_env, api_key, cfg.root)
    console.print("[green]LLM profile saved[/green]")


@llm_app.command("status")
def llm_status() -> None:
    """Show the effective LLM profile without printing secrets."""
    _init()
    cfg = load()
    console.print_json(data=llm.status(cfg))


if __name__ == "__main__":
    app()
