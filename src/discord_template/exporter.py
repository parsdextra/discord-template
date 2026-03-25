"""Export a Discord guild's structure to a ServerTemplate."""

from __future__ import annotations

import base64
import logging
from typing import TYPE_CHECKING

from .models import (
    ChannelTemplate,
    ChannelType,
    OverwriteTemplate,
    RoleTemplate,
    ServerTemplate,
)

if TYPE_CHECKING:
    import discord

log = logging.getLogger(__name__)


def _export_overwrites(
    channel: discord.abc.GuildChannel,
) -> list[OverwriteTemplate]:
    results: list[OverwriteTemplate] = []
    for target, overwrite in channel.overwrites.items():
        if not isinstance(target, (discord.Role,)):
            continue
        pair = overwrite.pair()
        results.append(
            OverwriteTemplate(
                role_name=target.name,
                allow=pair[0].value,
                deny=pair[1].value,
            )
        )
    return results


def _channel_type_to_enum(ct: discord.ChannelType) -> ChannelType | None:
    mapping = {
        discord.ChannelType.text: ChannelType.TEXT,
        discord.ChannelType.voice: ChannelType.VOICE,
        discord.ChannelType.category: ChannelType.CATEGORY,
        discord.ChannelType.news: ChannelType.NEWS,
        discord.ChannelType.stage_voice: ChannelType.STAGE,
        discord.ChannelType.forum: ChannelType.FORUM,
    }
    return mapping.get(ct)


def _export_channel(channel: discord.abc.GuildChannel) -> ChannelTemplate | None:
    ctype = _channel_type_to_enum(channel.type)
    if ctype is None:
        log.warning("Skipping unsupported channel type %s: %s", channel.type, channel.name)
        return None

    category_name = None
    if hasattr(channel, "category") and channel.category is not None:
        category_name = channel.category.name

    topic = getattr(channel, "topic", None)
    nsfw = getattr(channel, "nsfw", False)
    slowmode = getattr(channel, "slowmode_delay", 0)
    bitrate = getattr(channel, "bitrate", None)
    user_limit = getattr(channel, "user_limit", None)

    return ChannelTemplate(
        name=channel.name,
        type=ctype,
        topic=topic,
        nsfw=nsfw or False,
        slowmode_delay=slowmode or 0,
        bitrate=bitrate,
        user_limit=user_limit,
        position=channel.position,
        category_name=category_name,
        overwrites=_export_overwrites(channel),
    )


async def export_guild(guild: discord.Guild) -> ServerTemplate:
    """Build a ServerTemplate from a live guild object."""
    log.info("Exporting guild: %s (%s)", guild.name, guild.id)

    icon_b64: str | None = None
    if guild.icon:
        try:
            icon_bytes = await guild.icon.read()
            icon_b64 = base64.b64encode(icon_bytes).decode("ascii")
        except Exception:
            log.warning("Could not download guild icon, skipping")

    roles: list[RoleTemplate] = []
    for role in sorted(guild.roles, key=lambda r: r.position):
        roles.append(
            RoleTemplate(
                name=role.name,
                permissions=role.permissions.value,
                color=role.color.value,
                hoist=role.hoist,
                mentionable=role.mentionable,
                position=role.position,
                is_everyone=role.is_default(),
            )
        )

    channels: list[ChannelTemplate] = []
    for channel in sorted(guild.channels, key=lambda c: (c.position, c.name)):
        exported = _export_channel(channel)
        if exported:
            channels.append(exported)

    afk_name = guild.afk_channel.name if guild.afk_channel else None
    sys_name = guild.system_channel.name if guild.system_channel else None

    template = ServerTemplate(
        name=guild.name,
        icon_base64=icon_b64,
        description=guild.description,
        verification_level=guild.verification_level.value,
        default_notifications=guild.default_notifications.value,
        explicit_content_filter=guild.explicit_content_filter.value,
        afk_channel_name=afk_name,
        afk_timeout=guild.afk_timeout or 300,
        system_channel_name=sys_name,
        system_channel_flags=guild.system_channel_flags.value,
        preferred_locale=str(guild.preferred_locale),
        roles=roles,
        channels=channels,
    )

    log.info(
        "Export complete: %d roles, %d channels",
        len(roles),
        len(channels),
    )
    return template
