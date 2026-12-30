"""Shared visual language for EDITH: compact panels and semantic notifications."""
import discord
import config

COLORS = {
    "neutral": 0x22CFE8,
    "success": 0x32D9A0,
    "warning": 0xF5B85B,
    "danger": 0xFF627D,
    "muted": 0x7189A4,
}
PANEL_COLORS = {
    "commands": 0x22CFE8, "tickets": 0x22CFE8, "birthdays": 0xF18BC5,
    "confessions": 0xA393FF, "colors": 0x32D9A0, "nicknames": 0x6BAEFF,
    "voice": 0x8A9DFF, "roles": 0x22CFE8, "levels": 0xF5B85B,
    "rules": 0x32D9A0, "bump": 0xF5B85B,
}
PANEL_LABELS = {
    "commands": "Command Matrix", "tickets": "Support", "birthdays": "Birthdays",
    "confessions": "Confessions", "colors": "Color Studio", "nicknames": "Identity",
    "voice": "Private Voice", "roles": "Role Nexus", "levels": "Progression",
    "rules": "Registration", "bump": "DISBOARD",
}

def make_embed(title, description=None, *, tone="neutral", section=None, timestamp=None):
    embed = discord.Embed(title=title, description=description,
                          color=COLORS[tone], timestamp=timestamp)
    embed.set_footer(text=f"EDITH • {section}" if section else "EDITH")
    return embed


def panel_embed(module, title, description, *, banner=True):
    embed = discord.Embed(title=title, description=description, color=PANEL_COLORS[module])
    embed.set_footer(text=f"EDITH 2.0 • {PANEL_LABELS[module]}")
    if banner:
        embed.set_image(url=config.EDITH_BANNER_URL)
    return embed


# Recolor only familiar legacy theme accents, not arbitrary member-supplied colors.
_LEGACY_TONES = {
    0x5865F2: "neutral", 0x3498DB: "neutral", 0x7289DA: "neutral",
    0x2ECC71: "success", 0x2E9B73: "success", 0x57F287: "success",
    0xF1C40F: "warning", 0xE67E22: "warning", 0xD69E32: "warning",
    0xE74C3C: "danger", 0x992D22: "danger", 0xD55353: "danger",
    0xED4245: "danger", 0x747D8C: "muted", 0x607D8B: "muted",
}

def styled_embed(**kwargs):
    """Compatibility styling for older notifications; callers retain control of fields."""
    key = "colour" if "colour" in kwargs else "color"
    color = kwargs.get(key)
    value = getattr(color, "value", color)
    if value in _LEGACY_TONES:
        kwargs[key] = COLORS[_LEGACY_TONES[value]]
    elif color is None:
        kwargs[key] = COLORS["neutral"]
    embed = discord.Embed(**kwargs)
    embed.set_footer(text="EDITH")
    return embed
