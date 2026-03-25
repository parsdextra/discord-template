"""Export a Discord guild via REST API, or fetch a native Discord template.

Supports two bot-free export paths:

1. User-token export: hits REST endpoints with the user's own Discord token
   to read the full guild structure (roles, channels, overwrites, settings).

2. Template fetch: hits the public /guilds/templates/{code} endpoint (no auth)
   to convert a discord.new link into our template format.
"""

from __future__ import annotations

import base64
import logging
import re

import aiohttp

from .models import (
    ChannelTemplate,
    ChannelType,
    OverwriteTemplate,
    RoleTemplate,
    ServerTemplate,
)

log = logging.getLogger(__name__)

API_BASE = "https://discord.com/api/v10"

CHANNEL_TYPE_MAP: dict[int, ChannelType] = {
    0: ChannelType.TEXT,
    2: ChannelType.VOICE,
    4: ChannelType.CATEGORY,
    5: ChannelType.NEWS,
    13: ChannelType.STAGE,
    15: ChannelType.FORUM,
}


async def _get(session: aiohttp.ClientSession, path: str) -> dict | list:
    url = f"{API_BASE}{path}"
    async with session.get(url) as resp:
        if resp.status == 401:
            raise RuntimeError("Invalid token (HTTP 401). Check your token and try again.")
        if resp.status == 403:
            raise RuntimeError(
                "Forbidden (HTTP 403). Your account may not have access to this guild."
            )
        if resp.status != 200:
            body = await resp.text()
            raise RuntimeError(f"Discord API error {resp.status}: {body}")
        return await resp.json()


def _parse_overwrites(
    raw_overwrites: list[dict],
    role_id_to_name: dict[str, str],
) -> list[OverwriteTemplate]:
    results: list[OverwriteTemplate] = []
    for ow in raw_overwrites:
        if str(ow.get("type")) != "0":
            # type 0 = role, type 1 = member — we only store role overwrites
            continue
        role_name = role_id_to_name.get(str(ow["id"]))
        if role_name is None:
            log.warning("Unknown role ID %s in overwrite, skipping", ow["id"])
            continue
        results.append(
            OverwriteTemplate(
                role_name=role_name,
                allow=int(ow.get("allow", 0)),
                deny=int(ow.get("deny", 0)),
            )
        )
    return results


async def export_guild_rest(token: str, guild_id: int) -> ServerTemplate:
    """Export a guild using raw REST calls with any Discord token."""
    headers = {"Authorization": token}

    async with aiohttp.ClientSession(headers=headers) as session:
        log.info("Fetching guild %s via REST API", guild_id)

        guild_data = await _get(session, f"/guilds/{guild_id}")
        roles_data = await _get(session, f"/guilds/{guild_id}/roles")
        channels_data = await _get(session, f"/guilds/{guild_id}/channels")

        # ── Icon ──
        icon_b64: str | None = None
        icon_hash = guild_data.get("icon")
        if icon_hash:
            ext = "gif" if icon_hash.startswith("a_") else "png"
            icon_url = f"https://cdn.discordapp.com/icons/{guild_id}/{icon_hash}.{ext}?size=1024"
            try:
                async with session.get(icon_url) as resp:
                    if resp.status == 200:
                        icon_b64 = base64.b64encode(await resp.read()).decode("ascii")
            except Exception:
                log.warning("Could not download guild icon, skipping")

        # ── Roles ──
        role_id_to_name: dict[str, str] = {}
        roles: list[RoleTemplate] = []
        for r in sorted(roles_data, key=lambda r: r["position"]):
            rid = str(r["id"])
            role_id_to_name[rid] = r["name"]
            roles.append(
                RoleTemplate(
                    name=r["name"],
                    permissions=int(r["permissions"]),
                    color=r.get("color", 0),
                    hoist=r.get("hoist", False),
                    mentionable=r.get("mentionable", False),
                    position=r["position"],
                    is_everyone=r["id"] == guild_data["id"],  # @everyone role id == guild id
                )
            )

        # ── Build a category-id-to-name map ──
        cat_id_to_name: dict[str, str] = {}
        for ch in channels_data:
            if ch.get("type") == 4:
                cat_id_to_name[str(ch["id"])] = ch["name"]

        # ── Channels ──
        channels: list[ChannelTemplate] = []
        for ch in sorted(channels_data, key=lambda c: (c.get("position", 0), c.get("name", ""))):
            ctype = CHANNEL_TYPE_MAP.get(ch.get("type"))
            if ctype is None:
                log.warning("Skipping unsupported channel type %s: %s", ch.get("type"), ch.get("name"))
                continue

            parent_id = ch.get("parent_id")
            category_name = cat_id_to_name.get(str(parent_id)) if parent_id else None

            channels.append(
                ChannelTemplate(
                    name=ch["name"],
                    type=ctype,
                    topic=ch.get("topic"),
                    nsfw=ch.get("nsfw", False),
                    slowmode_delay=ch.get("rate_limit_per_user", 0),
                    bitrate=ch.get("bitrate"),
                    user_limit=ch.get("user_limit"),
                    position=ch.get("position", 0),
                    category_name=category_name,
                    overwrites=_parse_overwrites(
                        ch.get("permission_overwrites", []),
                        role_id_to_name,
                    ),
                )
            )

        # ── Resolve special channel names ──
        afk_id = guild_data.get("afk_channel_id")
        sys_id = guild_data.get("system_channel_id")
        channel_id_to_name = {str(ch["id"]): ch["name"] for ch in channels_data}

        template = ServerTemplate(
            name=guild_data["name"],
            icon_base64=icon_b64,
            description=guild_data.get("description"),
            verification_level=guild_data.get("verification_level", 0),
            default_notifications=guild_data.get("default_message_notifications", 0),
            explicit_content_filter=guild_data.get("explicit_content_filter", 0),
            afk_channel_name=channel_id_to_name.get(str(afk_id)) if afk_id else None,
            afk_timeout=guild_data.get("afk_timeout", 300),
            system_channel_name=channel_id_to_name.get(str(sys_id)) if sys_id else None,
            system_channel_flags=guild_data.get("system_channel_flags", 0),
            preferred_locale=guild_data.get("preferred_locale", "en-US"),
            roles=roles,
            channels=channels,
        )

        log.info("REST export complete: %d roles, %d channels", len(roles), len(channels))
        return template


# ── Discord native template fetch ────────────────────────────────────────

_TEMPLATE_CODE_RE = re.compile(
    r"(?:https?://)?(?:discord\.new/|discord\.com/template/)([A-Za-z0-9]+)"
)


def parse_template_code(code_or_url: str) -> str:
    """Extract a template code from a discord.new URL or bare code string."""
    m = _TEMPLATE_CODE_RE.search(code_or_url)
    if m:
        return m.group(1)
    # Assume it's a bare code if it looks alphanumeric
    stripped = code_or_url.strip().rstrip("/")
    if stripped.isalnum():
        return stripped
    raise ValueError(
        f"Could not parse template code from: {code_or_url!r}. "
        "Expected a code like 'aBcDeFgH' or a URL like 'https://discord.new/aBcDeFgH'."
    )


async def fetch_discord_template(code_or_url: str) -> ServerTemplate:
    """Fetch a native Discord server template (no authentication required).

    Accepts a bare code, a discord.new/CODE URL, or a discord.com/template/CODE URL.
    The serialized_source_guild uses integer placeholder IDs which we resolve
    internally to produce a portable template.
    """
    code = parse_template_code(code_or_url)
    log.info("Fetching Discord template: %s", code)

    async with aiohttp.ClientSession() as session:
        data = await _get(session, f"/guilds/templates/{code}")

    guild = data["serialized_source_guild"]

    # ── Roles ──
    # The template uses integer placeholder IDs (0, 1, 2, …)
    role_id_to_name: dict[int, str] = {}
    roles: list[RoleTemplate] = []
    raw_roles = sorted(guild.get("roles", []), key=lambda r: r.get("position", 0))
    for r in raw_roles:
        rid = r["id"]
        role_id_to_name[rid] = r["name"]
        roles.append(
            RoleTemplate(
                name=r["name"],
                permissions=int(r.get("permissions", 0)),
                color=r.get("color", 0),
                hoist=r.get("hoist", False),
                mentionable=r.get("mentionable", False),
                position=r.get("position", 0),
                is_everyone=(rid == 0),  # placeholder 0 is @everyone
            )
        )

    # ── Categories (build id→name map) ──
    cat_id_to_name: dict[int, str] = {}
    raw_channels = guild.get("channels", [])
    for ch in raw_channels:
        if ch.get("type") == 4:
            cat_id_to_name[ch["id"]] = ch["name"]

    # ── Channels ──
    channels: list[ChannelTemplate] = []
    for ch in sorted(raw_channels, key=lambda c: (c.get("position", 0), c.get("name", ""))):
        ctype = CHANNEL_TYPE_MAP.get(ch.get("type"))
        if ctype is None:
            log.warning("Skipping unsupported channel type %s: %s", ch.get("type"), ch.get("name"))
            continue

        parent_id = ch.get("parent_id")
        category_name = cat_id_to_name.get(parent_id) if parent_id is not None else None

        # Template overwrites use placeholder role IDs
        overwrites: list[OverwriteTemplate] = []
        for ow in ch.get("permission_overwrites", []):
            if ow.get("type") != 0:
                continue
            rname = role_id_to_name.get(ow["id"])
            if rname is None:
                continue
            overwrites.append(
                OverwriteTemplate(
                    role_name=rname,
                    allow=int(ow.get("allow", 0)),
                    deny=int(ow.get("deny", 0)),
                )
            )

        channels.append(
            ChannelTemplate(
                name=ch["name"],
                type=ctype,
                topic=ch.get("topic"),
                nsfw=ch.get("nsfw", False),
                slowmode_delay=ch.get("rate_limit_per_user", 0),
                bitrate=ch.get("bitrate"),
                user_limit=ch.get("user_limit"),
                position=ch.get("position", 0),
                category_name=category_name,
                overwrites=overwrites,
            )
        )

    # ── Resolve special channels by placeholder ID ──
    ch_id_to_name: dict[int, str] = {ch["id"]: ch["name"] for ch in raw_channels}
    afk_id = guild.get("afk_channel_id")
    sys_id = guild.get("system_channel_id")

    template = ServerTemplate(
        name=data.get("name") or guild.get("name", "Unnamed"),
        description=data.get("description") or guild.get("description"),
        verification_level=guild.get("verification_level", 0),
        default_notifications=guild.get("default_message_notifications", 0),
        explicit_content_filter=guild.get("explicit_content_filter", 0),
        afk_channel_name=ch_id_to_name.get(afk_id) if afk_id is not None else None,
        afk_timeout=guild.get("afk_timeout", 300),
        system_channel_name=ch_id_to_name.get(sys_id) if sys_id is not None else None,
        system_channel_flags=guild.get("system_channel_flags", 0),
        preferred_locale=guild.get("preferred_locale", "en-US"),
        roles=roles,
        channels=channels,
    )

    log.info(
        "Template fetch complete: %r — %d roles, %d channels",
        template.name,
        len(roles),
        len(channels),
    )
    return template
