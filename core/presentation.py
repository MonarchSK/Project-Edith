"""Consistent, text-first presentation for EDITH notifications."""
import discord

COLORS = {
    "neutral": 0x5865F2,
    "success": 0x2E9B73,
    "warning": 0xD69E32,
    "danger": 0xD55353,
    "muted": 0x747D8C,
}


def make_embed(title, description=None, *, tone="neutral", section=None, timestamp=None):
    embed = discord.Embed(title=title, description=description,
                          color=COLORS[tone], timestamp=timestamp)
    embed.set_footer(text=f"EDITH • {section}" if section else "EDITH")
    return embed
