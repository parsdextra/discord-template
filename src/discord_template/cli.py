"""CLI entry point for discord-template export/import."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import click
import discord

from .exporter import export_guild
from .importer import import_template
from .models import ServerTemplate
from .rest_exporter import export_guild_rest, fetch_discord_template
from .safety import check_blank_server

log = logging.getLogger("discord_template")


def _setup_logging(verbose: bool) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)-8s %(message)s"))
    log.setLevel(level)
    log.addHandler(handler)


# ---------------------------------------------------------------------------
# Shared options
# ---------------------------------------------------------------------------

def token_option(fn):
    return click.option(
        "--token",
        envvar="DISCORD_BOT_TOKEN",
        required=True,
        help="Bot token (or set DISCORD_BOT_TOKEN env var).",
    )(fn)


def guild_id_option(fn):
    return click.option(
        "--guild-id",
        required=True,
        type=int,
        help="Discord guild (server) ID.",
    )(fn)


def verbose_option(fn):
    return click.option("-v", "--verbose", is_flag=True, help="Enable debug logging.")(fn)


# ---------------------------------------------------------------------------
# CLI group
# ---------------------------------------------------------------------------

@click.group()
@click.version_option(package_name="discord-template")
def cli() -> None:
    """Export and import Discord server structures."""


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

@cli.command()
@click.option("--token", envvar="DISCORD_BOT_TOKEN", default=None, help="Bot token (or set DISCORD_BOT_TOKEN env var).")
@click.option("--user-token", envvar="DISCORD_USER_TOKEN", default=None, help="User token for bot-free export (or set DISCORD_USER_TOKEN env var).")
@guild_id_option
@click.option("-o", "--output", required=True, type=click.Path(), help="Output JSON file path.")
@verbose_option
def export(token: str | None, user_token: str | None, guild_id: int, output: str, verbose: bool) -> None:
    """Export a server's structure to a JSON template file.

    Supply --token for bot-based export, or --user-token for bot-free export
    using your own Discord account token (read-only REST calls).
    """
    _setup_logging(verbose)

    if user_token:
        _export_rest(user_token, guild_id, output)
    elif token:
        _export_bot(token, guild_id, output)
    else:
        raise click.UsageError("Provide either --token (bot) or --user-token (user account).")


def _export_rest(user_token: str, guild_id: int, output: str) -> None:
    """Export via REST API with a user token -- no bot or gateway needed."""

    async def _run() -> None:
        try:
            template = await export_guild_rest(user_token, guild_id)
            out_path = Path(output)
            out_path.write_text(template.model_dump_json(indent=2), encoding="utf-8")
            click.secho(f"Template saved to {out_path}", fg="green")
            click.echo(template.summary())
        except Exception as exc:
            click.secho(f"Export failed: {exc}", fg="red")
            log.debug("Traceback:", exc_info=True)

    asyncio.run(_run())


def _export_bot(token: str, guild_id: int, output: str) -> None:
    """Export via discord.py bot gateway connection."""

    async def _run() -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = False

        client = discord.Client(intents=intents)

        @client.event
        async def on_ready() -> None:
            try:
                guild = client.get_guild(guild_id)
                if guild is None:
                    click.secho(f"Error: Guild {guild_id} not found. Is the bot a member?", fg="red")
                    await client.close()
                    return

                click.secho(f"Connected to: {guild.name}", fg="green")
                template = await export_guild(guild)

                out_path = Path(output)
                out_path.write_text(
                    template.model_dump_json(indent=2),
                    encoding="utf-8",
                )
                click.secho(f"Template saved to {out_path}", fg="green")
                click.echo(template.summary())
            except Exception as exc:
                click.secho(f"Export failed: {exc}", fg="red")
                log.debug("Traceback:", exc_info=True)
            finally:
                await client.close()

        await client.start(token)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

@cli.command(name="import")
@token_option
@guild_id_option
@click.option("-t", "--template", "template_path", required=True, type=click.Path(exists=True), help="Template JSON file.")
@click.option("--dry-run", is_flag=True, help="Preview changes without applying them.")
@click.option("--force", is_flag=True, help="Skip blank-server safety checks (dangerous).")
@click.option("--keep-defaults", is_flag=True, help="Don't delete the server's pre-existing default channels.")
@verbose_option
def import_cmd(
    token: str,
    guild_id: int,
    template_path: str,
    dry_run: bool,
    force: bool,
    keep_defaults: bool,
    verbose: bool,
) -> None:
    """Import a template into a blank Discord server."""
    _setup_logging(verbose)

    raw = Path(template_path).read_text(encoding="utf-8")
    template = ServerTemplate.model_validate_json(raw)

    click.echo(f"Loaded template: {template.name}")
    click.echo(template.summary())

    async def _run() -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.members = True  # needed to see guild.me

        client = discord.Client(intents=intents)

        @client.event
        async def on_ready() -> None:
            try:
                guild = client.get_guild(guild_id)
                if guild is None:
                    click.secho(f"Error: Guild {guild_id} not found. Is the bot a member?", fg="red")
                    await client.close()
                    return

                click.secho(f"Target server: {guild.name} ({guild.id})", fg="cyan")

                # --- Safety checks ---
                if not force:
                    result = check_blank_server(guild)
                    if not result.passed:
                        click.secho("\nSafety checks FAILED:", fg="red", bold=True)
                        for failure in result.failures:
                            click.secho(f"  - {failure}", fg="red")
                        click.secho(
                            "\nUse --force to bypass (dangerous).",
                            fg="yellow",
                        )
                        await client.close()
                        return
                    click.secho("Safety checks passed.", fg="green")
                else:
                    click.secho(
                        "WARNING: --force used, skipping safety checks!",
                        fg="yellow",
                        bold=True,
                    )

                # --- Dry run ---
                if dry_run:
                    click.secho("\n--- DRY RUN (no changes will be made) ---\n", fg="yellow")
                    _print_dry_run(template, guild)
                    await client.close()
                    return

                # --- Confirm ---
                if not force:
                    click.echo()
                    if not click.confirm("Proceed with import?"):
                        click.secho("Aborted.", fg="yellow")
                        await client.close()
                        return

                await import_template(
                    guild,
                    template,
                    delete_default_channels=not keep_defaults,
                )
                click.secho("\nImport complete!", fg="green", bold=True)
            except Exception as exc:
                click.secho(f"Import failed: {exc}", fg="red")
                log.debug("Traceback:", exc_info=True)
            finally:
                await client.close()

        await client.start(token)

    asyncio.run(_run())


def _print_dry_run(template: ServerTemplate, guild: discord.Guild | None = None) -> None:
    """Pretty-print what an import would create or update."""
    everyone = next((r for r in template.roles if r.is_everyone), None)
    if everyone:
        click.echo(f"  Update @everyone permissions -> {everyone.permissions}")

    roles = [r for r in template.roles if not r.is_everyone]
    if roles:
        click.secho("Roles to create/update:", bold=True)
        for r in roles:
            extras = []
            if r.hoist:
                extras.append("hoisted")
            if r.mentionable:
                extras.append("mentionable")
            if r.color:
                extras.append(f"#{r.color:06x}")
            suffix = f"  ({', '.join(extras)})" if extras else ""
            if guild:
                existing = discord.utils.get(
                    guild.roles, name=r.name
                )
                tag = click.style(" [update]", fg="yellow") if existing and not existing.is_default() else click.style(" [create]", fg="green")
            else:
                tag = ""
            click.echo(f"  {r.name}{suffix}{tag}")

    cats = template.categories()
    if cats:
        click.secho("Categories to create/update:", bold=True)
        for c in cats:
            ow_count = len(c.overwrites)
            suffix = f"  ({ow_count} overwrites)" if ow_count else ""
            if guild:
                existing = discord.utils.get(guild.categories, name=c.name)
                tag = click.style(" [update]", fg="yellow") if existing else click.style(" [create]", fg="green")
            else:
                tag = ""
            click.echo(f"  {c.name}{suffix}{tag}")

    channels = template.non_category_channels()
    if channels:
        click.secho("Channels to create/update:", bold=True)
        for ch in channels:
            parent = f" (in {ch.category_name})" if ch.category_name else ""
            if guild:
                from .importer import _find_existing_channel, DISCORD_CHANNEL_TYPE
                existing = _find_existing_channel(guild, ch.name, ch.type, ch.category_name)
                tag = click.style(" [update]", fg="yellow") if existing else click.style(" [create]", fg="green")
            else:
                tag = ""
            click.echo(f"  #{ch.name}  [{ch.type.name}]{parent}{tag}")

    click.echo(f"\nServer will be renamed to: {template.name}")
    click.echo(f"Verification level: {template.verification_level}")


# ---------------------------------------------------------------------------
# Fetch (native Discord template — no auth)
# ---------------------------------------------------------------------------

@cli.command()
@click.argument("code_or_url")
@click.option("-o", "--output", required=True, type=click.Path(), help="Output JSON file path.")
@verbose_option
def fetch(code_or_url: str, output: str, verbose: bool) -> None:
    """Fetch a native Discord server template (no token needed).

    Accepts a template code, a discord.new/CODE URL, or a
    discord.com/template/CODE URL.

    Note: native templates only contain roles and channel structure —
    channel topics, NSFW flags, slowmode, and per-channel permission
    overwrites may be limited compared to a full export.
    """
    _setup_logging(verbose)

    async def _run() -> None:
        try:
            template = await fetch_discord_template(code_or_url)
            out_path = Path(output)
            out_path.write_text(template.model_dump_json(indent=2), encoding="utf-8")
            click.secho(f"Template saved to {out_path}", fg="green")
            click.echo(template.summary())
        except Exception as exc:
            click.secho(f"Fetch failed: {exc}", fg="red")
            log.debug("Traceback:", exc_info=True)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Inspect
# ---------------------------------------------------------------------------

@cli.command()
@click.option("-t", "--template", "template_path", required=True, type=click.Path(exists=True), help="Template JSON file.")
def inspect(template_path: str) -> None:
    """Pretty-print the contents of a template file."""
    raw = Path(template_path).read_text(encoding="utf-8")
    template = ServerTemplate.model_validate_json(raw)
    _print_dry_run(template)
    click.echo()
    click.echo(template.summary())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    cli()


if __name__ == "__main__":
    main()
