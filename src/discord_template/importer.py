"""Import a ServerTemplate into a blank Discord guild."""

from __future__ import annotations

import base64
import logging

import discord

from .models import ChannelTemplate, ChannelType, ServerTemplate

log = logging.getLogger(__name__)

DISCORD_CHANNEL_TYPE = {
    ChannelType.TEXT: discord.ChannelType.text,
    ChannelType.VOICE: discord.ChannelType.voice,
    ChannelType.CATEGORY: discord.ChannelType.category,
    ChannelType.NEWS: discord.ChannelType.news,
    ChannelType.STAGE: discord.ChannelType.stage_voice,
    ChannelType.FORUM: discord.ChannelType.forum,
}


def _resolve_overwrites(
    channel_tmpl: ChannelTemplate,
    role_map: dict[str, discord.Role],
) -> dict[discord.Role, discord.PermissionOverwrite]:
    """Build a discord.py overwrites dict from template overwrite entries."""
    overwrites: dict[discord.Role, discord.PermissionOverwrite] = {}
    for ow in channel_tmpl.overwrites:
        role = role_map.get(ow.role_name)
        if role is None:
            log.warning(
                "Role %r not found when building overwrites for #%s, skipping",
                ow.role_name,
                channel_tmpl.name,
            )
            continue
        overwrites[role] = discord.PermissionOverwrite.from_pair(
            discord.Permissions(ow.allow),
            discord.Permissions(ow.deny),
        )
    return overwrites


# ── Role upsert ──────────────────────────────────────────────────────────


def _find_existing_role(guild: discord.Guild, name: str) -> discord.Role | None:
    """Find a non-default role by exact name (first match)."""
    for role in guild.roles:
        if role.name == name and not role.is_default():
            return role
    return None


# ── Channel upsert helpers ───────────────────────────────────────────────


def _find_existing_channel(
    guild: discord.Guild,
    name: str,
    ch_type: ChannelType,
    category_name: str | None,
) -> discord.abc.GuildChannel | None:
    """Find an existing channel matching name, type, and parent category."""
    target_discord_type = DISCORD_CHANNEL_TYPE.get(ch_type)
    for channel in guild.channels:
        if channel.name != name or channel.type != target_discord_type:
            continue
        parent = getattr(channel, "category", None)
        parent_name = parent.name if parent else None
        if parent_name == category_name:
            return channel
    return None


async def _edit_channel(
    channel: discord.abc.GuildChannel,
    tmpl: ChannelTemplate,
    role_map: dict[str, discord.Role],
    category_map: dict[str, discord.CategoryChannel],
) -> discord.abc.GuildChannel:
    """Edit an existing channel to match the template."""
    overwrites = _resolve_overwrites(tmpl, role_map)
    category = category_map.get(tmpl.category_name) if tmpl.category_name else None

    kwargs: dict = dict(
        position=tmpl.position,
        overwrites=overwrites,
    )
    if category is not None:
        kwargs["category"] = category

    if tmpl.type in (ChannelType.TEXT, ChannelType.NEWS):
        kwargs["topic"] = tmpl.topic
        kwargs["nsfw"] = tmpl.nsfw
        if tmpl.type == ChannelType.TEXT:
            kwargs["slowmode_delay"] = tmpl.slowmode_delay
    elif tmpl.type == ChannelType.VOICE:
        if tmpl.bitrate is not None:
            kwargs["bitrate"] = tmpl.bitrate
        if tmpl.user_limit is not None:
            kwargs["user_limit"] = tmpl.user_limit
    elif tmpl.type == ChannelType.FORUM:
        kwargs["topic"] = tmpl.topic
        kwargs["nsfw"] = tmpl.nsfw
        kwargs["slowmode_delay"] = tmpl.slowmode_delay
    elif tmpl.type == ChannelType.STAGE:
        kwargs["topic"] = tmpl.topic or ""

    await channel.edit(**kwargs)
    return channel


async def _create_channel(
    guild: discord.Guild,
    tmpl: ChannelTemplate,
    role_map: dict[str, discord.Role],
    category_map: dict[str, discord.CategoryChannel],
) -> discord.abc.GuildChannel:
    overwrites = _resolve_overwrites(tmpl, role_map)
    category = category_map.get(tmpl.category_name) if tmpl.category_name else None

    if tmpl.type == ChannelType.TEXT:
        return await guild.create_text_channel(
            name=tmpl.name,
            topic=tmpl.topic,
            nsfw=tmpl.nsfw,
            slowmode_delay=tmpl.slowmode_delay,
            position=tmpl.position,
            category=category,
            overwrites=overwrites,
        )
    elif tmpl.type == ChannelType.VOICE:
        kwargs: dict = dict(
            name=tmpl.name,
            position=tmpl.position,
            category=category,
            overwrites=overwrites,
        )
        if tmpl.bitrate is not None:
            kwargs["bitrate"] = tmpl.bitrate
        if tmpl.user_limit is not None:
            kwargs["user_limit"] = tmpl.user_limit
        return await guild.create_voice_channel(**kwargs)
    elif tmpl.type == ChannelType.STAGE:
        return await guild.create_stage_channel(
            name=tmpl.name,
            topic=tmpl.topic or "",
            position=tmpl.position,
            category=category,
            overwrites=overwrites,
        )
    elif tmpl.type == ChannelType.FORUM:
        return await guild.create_forum(
            name=tmpl.name,
            topic=tmpl.topic,
            nsfw=tmpl.nsfw,
            slowmode_delay=tmpl.slowmode_delay,
            position=tmpl.position,
            category=category,
            overwrites=overwrites,
        )
    elif tmpl.type == ChannelType.NEWS:
        return await guild.create_text_channel(
            name=tmpl.name,
            topic=tmpl.topic,
            nsfw=tmpl.nsfw,
            position=tmpl.position,
            category=category,
            overwrites=overwrites,
            news=True,
        )
    else:
        raise ValueError(f"Unsupported channel type: {tmpl.type}")


# ── Main import logic ────────────────────────────────────────────────────


async def import_template(
    guild: discord.Guild,
    template: ServerTemplate,
    *,
    delete_default_channels: bool = True,
) -> None:
    """Apply a ServerTemplate to a guild, creating or updating all roles and channels.

    This operation is idempotent: running it twice produces the same result
    because existing roles and channels are matched by name/type and updated
    in place rather than duplicated.
    """
    log.info("Importing template %r into guild %s (%s)", template.name, guild.name, guild.id)

    # Snapshot pre-existing channel IDs so we can clean them up later.
    # Only channels that are NOT matched to a template entry get deleted.
    pre_existing_channel_ids = {c.id for c in guild.channels}
    matched_channel_ids: set[int] = set()

    role_map: dict[str, discord.Role] = {}

    # --- @everyone permissions ---
    everyone_tmpl = next((r for r in template.roles if r.is_everyone), None)
    everyone_role = guild.default_role
    if everyone_tmpl:
        await everyone_role.edit(permissions=discord.Permissions(everyone_tmpl.permissions))
        log.info("Updated @everyone permissions")
    role_map[everyone_role.name] = everyone_role

    # --- Upsert roles (lowest position first, skip @everyone) ---
    non_everyone = sorted(
        (r for r in template.roles if not r.is_everyone),
        key=lambda r: r.position,
    )

    for role_tmpl in non_everyone:
        existing = _find_existing_role(guild, role_tmpl.name)
        if existing:
            await existing.edit(
                permissions=discord.Permissions(role_tmpl.permissions),
                color=discord.Color(role_tmpl.color),
                hoist=role_tmpl.hoist,
                mentionable=role_tmpl.mentionable,
            )
            role_map[role_tmpl.name] = existing
            log.info("Updated existing role: %s", role_tmpl.name)
        else:
            new_role = await guild.create_role(
                name=role_tmpl.name,
                permissions=discord.Permissions(role_tmpl.permissions),
                color=discord.Color(role_tmpl.color),
                hoist=role_tmpl.hoist,
                mentionable=role_tmpl.mentionable,
            )
            role_map[role_tmpl.name] = new_role
            log.info("Created role: %s", role_tmpl.name)

    # Reorder roles to match template positions
    role_positions: dict[discord.Role, int] = {}
    for role_tmpl in non_everyone:
        role = role_map.get(role_tmpl.name)
        if role and role_tmpl.position > 0:
            role_positions[role] = role_tmpl.position
    if role_positions:
        try:
            await guild.edit_role_positions(positions=role_positions)
            log.info("Reordered %d roles", len(role_positions))
        except discord.HTTPException as exc:
            log.warning("Could not reorder roles (bot role may be too low): %s", exc)

    # --- Upsert categories ---
    category_map: dict[str, discord.CategoryChannel] = {}
    for cat_tmpl in sorted(template.categories(), key=lambda c: c.position):
        existing = _find_existing_channel(guild, cat_tmpl.name, ChannelType.CATEGORY, None)
        if existing and isinstance(existing, discord.CategoryChannel):
            overwrites = _resolve_overwrites(cat_tmpl, role_map)
            await existing.edit(position=cat_tmpl.position, overwrites=overwrites)
            category_map[cat_tmpl.name] = existing
            matched_channel_ids.add(existing.id)
            log.info("Updated existing category: %s", cat_tmpl.name)
        else:
            overwrites = _resolve_overwrites(cat_tmpl, role_map)
            cat = await guild.create_category(
                name=cat_tmpl.name,
                position=cat_tmpl.position,
                overwrites=overwrites,
            )
            category_map[cat_tmpl.name] = cat
            log.info("Created category: %s", cat_tmpl.name)

    # --- Upsert channels ---
    for ch_tmpl in sorted(template.non_category_channels(), key=lambda c: c.position):
        existing = _find_existing_channel(
            guild, ch_tmpl.name, ch_tmpl.type, ch_tmpl.category_name
        )
        if existing:
            await _edit_channel(existing, ch_tmpl, role_map, category_map)
            matched_channel_ids.add(existing.id)
            log.info("Updated existing channel: #%s (%s)", ch_tmpl.name, ch_tmpl.type.name)
        else:
            await _create_channel(guild, ch_tmpl, role_map, category_map)
            log.info("Created channel: #%s (%s)", ch_tmpl.name, ch_tmpl.type.name)

    # --- Apply server settings ---
    edit_kwargs: dict = dict(
        name=template.name,
        verification_level=discord.VerificationLevel(template.verification_level),
        default_notifications=discord.NotificationLevel(template.default_notifications),
        explicit_content_filter=discord.ContentFilter(template.explicit_content_filter),
        afk_timeout=template.afk_timeout,
        system_channel_flags=discord.SystemChannelFlags._from_value(template.system_channel_flags),
        preferred_locale=discord.Locale(template.preferred_locale),
    )

    if template.description is not None:
        edit_kwargs["description"] = template.description

    if template.icon_base64:
        edit_kwargs["icon"] = base64.b64decode(template.icon_base64)

    if template.afk_channel_name:
        afk_ch = discord.utils.get(guild.voice_channels, name=template.afk_channel_name)
        if afk_ch:
            edit_kwargs["afk_channel"] = afk_ch

    if template.system_channel_name:
        sys_ch = discord.utils.get(guild.text_channels, name=template.system_channel_name)
        if sys_ch:
            edit_kwargs["system_channel"] = sys_ch

    await guild.edit(**edit_kwargs)
    log.info("Applied server settings")

    # --- Delete pre-existing channels that don't match any template entry ---
    if delete_default_channels:
        to_delete = pre_existing_channel_ids - matched_channel_ids
        for channel in list(guild.channels):
            if channel.id in to_delete:
                try:
                    await channel.delete(reason="Cleaning up default channel after template import")
                    log.info("Deleted default channel: #%s", channel.name)
                except discord.HTTPException as exc:
                    log.warning("Could not delete channel #%s: %s", channel.name, exc)

    log.info("Import complete")
