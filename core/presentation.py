"""Shared visual language for EDITH: compact panels and semantic notifications."""
import discord
import config

COLORS = {
    "neutral": 0x22E6FF,
    "success": 0x00F5C4,
    "warning": 0xFFC857,
    "danger": 0xFF507E,
    "muted": 0x7189A4,
}
PANEL_COLORS = {
    "nexus": 0x22E6FF, "commands": 0x22E6FF, "tickets": 0x22E6FF, "birthdays": 0xFF43D0,
    "confessions": 0xB989FF, "colors": 0x00F5C4, "nicknames": 0x67AEFF,
    "voice": 0x9B8BFF, "roles": 0x22E6FF, "levels": 0xFFC857,
    "rules": 0x00F5C4, "bump": 0xFFC857,
}
PANEL_LABELS = {
    "nexus": "Member Nexus", "commands": "Command Matrix", "tickets": "Support", "birthdays": "Birthdays",
    "confessions": "Confessions", "colors": "Color Studio", "nicknames": "Identity",
    "voice": "Private Voice", "roles": "Role Nexus", "levels": "Progression",
    "rules": "Registration", "bump": "DISBOARD",
}

def make_embed(title, description=None, *, tone="neutral", section=None, timestamp=None):
    embed = discord.Embed(title=title, description=description,
                          color=COLORS[tone], timestamp=timestamp)
    embed.set_footer(text=f"EDITH • {section}" if section else "EDITH")
    return embed


def panel_art_url(module):
    if module not in PANEL_LABELS:
        raise KeyError(module)
    return f"{config.EDITH_BANNER_URL.rsplit('/', 1)[0]}/panel/{module}.png?v=2"


def panel_embed(module, title, description, *, banner=True):
    embed = discord.Embed(title=title, description=description, color=PANEL_COLORS[module])
    embed.set_footer(text=f"EDITH 2.0 • {PANEL_LABELS[module]}")
    if banner:
        embed.set_image(url=panel_art_url(module))
    return embed


# Recolor only familiar legacy theme accents, not arbitrary member-supplied colors.
_LEGACY_TONES = {
    0x5865F2: "neutral", 0x3498DB: "neutral", 0x7289DA: "neutral",
    0x2ECC71: "success", 0x2E9B73: "success", 0x57F287: "success",
    0xF1C40F: "warning", 0xE67E22: "warning", 0xD69E32: "warning",
    0xE74C3C: "danger", 0x992D22: "danger", 0xD55353: "danger",
    0xED4245: "danger", 0x747D8C: "muted", 0x607D8B: "muted",
}

def styled_embed(*, member=None, section=None, **kwargs):
    """Compatibility styling for older notifications; callers retain control of fields."""
    key = "colour" if "colour" in kwargs else "color"
    color = kwargs.get(key)
    value = getattr(color, "value", color)
    if value in _LEGACY_TONES:
        kwargs[key] = COLORS[_LEGACY_TONES[value]]
    elif color is None:
        kwargs[key] = COLORS["neutral"]
    embed = discord.Embed(**kwargs)
    embed.set_footer(text=f"EDITH • {section}" if section else "EDITH")
    return member_header(embed, member, section) if section else embed


# Member-specific embeds never attach an identity automatically; callers explicitly
# choose the member already disclosed by the message. Anonymous posts stay anonymous.
IDENTITY_ACCENTS = {"Leveling": 0x22E6FF, "DISBOARD": 0x00F5C4,
                    "Birthdays": 0xFF43D0, "Identity": 0xB989FF,
                    "AFK": 0xA68BFF, "Welcome": 0x22E6FF}

def member_header(embed, member, section, *, accent=False):
    if member is None:
        return embed
    name = getattr(member, "display_name", None) or getattr(member, "name", None)
    if not isinstance(name, str):
        return embed
    name = " ".join(name.split())[:100] or "Member"
    avatar = getattr(getattr(member, "display_avatar", None), "url", None)
    header = f"EDITH // {section.upper()} • {name}"
    if isinstance(avatar, str) and avatar.startswith("https://"):
        embed.set_author(name=header, icon_url=avatar)
        embed.set_thumbnail(url=avatar)
    else:
        embed.set_author(name=header)
    if accent and section in IDENTITY_ACCENTS:
        embed.colour = discord.Colour(IDENTITY_ACCENTS[section])
    return embed


def member_embed(title, member, description=None, *, section, tone="neutral", timestamp=None):
    embed = make_embed(title, description, tone=tone, section=section, timestamp=timestamp)
    return member_header(embed, member, section, accent=tone in ("neutral", "success"))
