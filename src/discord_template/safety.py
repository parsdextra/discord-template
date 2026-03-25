"""Safety checks to verify a Discord guild is blank before importing."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import discord

log = logging.getLogger(__name__)


@dataclass
class SafetyResult:
    passed: bool = True
    failures: list[str] = field(default_factory=list)

    def fail(self, reason: str) -> None:
        self.passed = False
        self.failures.append(reason)


def check_blank_server(guild: discord.Guild) -> SafetyResult:
    """Verify that a guild looks like a freshly created server.

    Returns a SafetyResult with pass/fail status and explanations for
    every check that did not pass.
    """
    result = SafetyResult()

    text_channels = [
        c for c in guild.channels if c.type.name == "text"
    ]
    voice_channels = [
        c for c in guild.channels if c.type.name == "voice"
    ]
    categories = [
        c for c in guild.channels if c.type.name == "category"
    ]

    if len(text_channels) > 1:
        result.fail(
            f"Expected at most 1 text channel, found {len(text_channels)}: "
            + ", ".join(c.name for c in text_channels)
        )

    if len(voice_channels) > 0:
        result.fail(
            f"Expected 0 voice channels, found {len(voice_channels)}: "
            + ", ".join(c.name for c in voice_channels)
        )

    if len(categories) > 0:
        result.fail(
            f"Expected 0 categories, found {len(categories)}: "
            + ", ".join(c.name for c in categories)
        )

    custom_roles = [r for r in guild.roles if not r.is_default()]
    bot_roles = [r for r in custom_roles if r.is_bot_managed()]
    non_bot_roles = [r for r in custom_roles if not r.is_bot_managed()]

    if len(non_bot_roles) > 0:
        result.fail(
            f"Expected only @everyone role (+ bot-managed roles), "
            f"found {len(non_bot_roles)} extra role(s): "
            + ", ".join(r.name for r in non_bot_roles)
        )

    if guild.emojis:
        result.fail(
            f"Expected no custom emoji, found {len(guild.emojis)}"
        )

    if guild.stickers:
        result.fail(
            f"Expected no stickers, found {len(guild.stickers)}"
        )

    me = guild.me
    if me is None:
        result.fail("Bot member not found in guild")
    elif not me.guild_permissions.administrator:
        result.fail(
            "Bot does not have Administrator permission on this server"
        )

    if result.passed:
        log.info("Safety checks passed for guild %s", guild.name)
    else:
        log.warning(
            "Safety checks FAILED for guild %s: %s",
            guild.name,
            "; ".join(result.failures),
        )

    return result
