"""Pydantic models for the Discord server template schema."""

from __future__ import annotations

from enum import IntEnum
from typing import Optional

from pydantic import BaseModel, Field


class ChannelType(IntEnum):
    TEXT = 0
    VOICE = 2
    CATEGORY = 4
    NEWS = 5
    STAGE = 13
    FORUM = 15


class OverwriteTemplate(BaseModel):
    """A permission overwrite keyed by role name for portability."""

    role_name: str
    allow: int = 0
    deny: int = 0


class RoleTemplate(BaseModel):
    name: str
    permissions: int
    color: int = 0
    hoist: bool = False
    mentionable: bool = False
    position: int = 0
    is_everyone: bool = False


class ChannelTemplate(BaseModel):
    name: str
    type: ChannelType
    topic: Optional[str] = None
    nsfw: bool = False
    slowmode_delay: int = 0
    bitrate: Optional[int] = None
    user_limit: Optional[int] = None
    position: int = 0
    category_name: Optional[str] = None
    overwrites: list[OverwriteTemplate] = Field(default_factory=list)


class ServerTemplate(BaseModel):
    """Root template representing a full server snapshot."""

    version: int = 1
    name: str
    icon_base64: Optional[str] = None
    description: Optional[str] = None
    verification_level: int = 0
    default_notifications: int = 0
    explicit_content_filter: int = 0
    afk_channel_name: Optional[str] = None
    afk_timeout: int = 300
    system_channel_name: Optional[str] = None
    system_channel_flags: int = 0
    preferred_locale: str = "en-US"

    roles: list[RoleTemplate] = Field(default_factory=list)
    channels: list[ChannelTemplate] = Field(default_factory=list)

    def categories(self) -> list[ChannelTemplate]:
        return [c for c in self.channels if c.type == ChannelType.CATEGORY]

    def non_category_channels(self) -> list[ChannelTemplate]:
        return [c for c in self.channels if c.type != ChannelType.CATEGORY]

    def summary(self) -> str:
        roles = [r for r in self.roles if not r.is_everyone]
        cats = self.categories()
        text = [c for c in self.channels if c.type == ChannelType.TEXT]
        voice = [c for c in self.channels if c.type == ChannelType.VOICE]
        forum = [c for c in self.channels if c.type == ChannelType.FORUM]
        stage = [c for c in self.channels if c.type == ChannelType.STAGE]
        news = [c for c in self.channels if c.type == ChannelType.NEWS]

        lines = [
            f"Server: {self.name}",
            f"  Roles:      {len(roles)}",
            f"  Categories: {len(cats)}",
            f"  Text:       {len(text)}",
            f"  Voice:      {len(voice)}",
        ]
        if forum:
            lines.append(f"  Forum:      {len(forum)}")
        if stage:
            lines.append(f"  Stage:      {len(stage)}")
        if news:
            lines.append(f"  News:       {len(news)}")
        lines.append(f"  Verification level: {self.verification_level}")
        return "\n".join(lines)
