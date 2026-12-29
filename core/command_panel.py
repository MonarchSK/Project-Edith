"""Persistent command navigator. Selection never executes or bypasses command checks."""
import discord
from core.presentation import make_embed
from core.routing import guild_prefixes, dedicated_backup_guild, is_backup_channel

SECTIONS = {
    "Community": ("AFK", "Birthdays", "Confessions", "ColorRoles", "Nicknames", "Welcome"),
    "Activity": ("Leveling", "Bumping", "Revive"),
    "Events": ("Giveaways", "Announcements"),
    "Voice & music": ("Music", "PrivateVC"),
    "Support & safety": ("Tickets", "Moderation", "AutoMod", "AuditLogs"),
    "AI & dashboard": ("AIAssistant", "WebDashboard"),
    "Server administration": ("ServerSettings", "SecuritySetup", "ServerAudit", "LayoutSetup", "DiscordMemoryBackup", "RoleManager"),
}

def command_groups(bot):
    prefix = {c.name: c for c in bot.commands if not c.hidden}
    slash = {c.name: c for c in bot.tree.get_commands()}
    groups = {}
    seen = set()
    for label, cogs in SECTIONS.items():
        names = {name for name, c in prefix.items() if c.cog_name in cogs}
        names.update(name for name, c in slash.items()
                     if getattr(getattr(c, "binding", None), "qualified_name", None) in cogs)
        names -= seen
        if names:
            groups[label] = sorted(names)
            seen.update(names)
    rest = (set(prefix) | set(slash)) - seen
    if rest:
        groups["Other commands"] = sorted(rest)
    return groups, prefix, slash

def panel_pages(bot):
    groups, _, _ = command_groups(bot)
    pages = []
    for label, names in groups.items():
        for i in range(0, len(names), 12):
            page_label = f"{label} ({i//12+1})" if len(names)>12 else label
            pages.append((f"{label}:{i//12}", page_label, names[i:i+12]))
    return pages

async def panel_home(bot, guild):
    group, pref, slash = command_groups(bot)
    prefix = (await guild_prefixes(bot, guild))[0]
    text = "Choose a category below to view commands and usage.\n"
    text += f"**{len(set(pref)|set(slash))} commands** · Prefix: `{prefix}` · Slash: `/`\n\n"
    text += "\n".join(f"**{label}** · {len(names)}" for label, names in group.items())
    return make_embed("EDITH command directory", text, section="Command center")

async def page_embed(bot, guild, key):
    _, prefix, slash = command_groups(bot)
    p = (await guild_prefixes(bot, guild))[0]
    page = next((page for page in panel_pages(bot) if page[0]==key), None)
    if not page:
        return make_embed("Command center", "This menu has changed. Reopen /panel.", tone="warning")
    embed = make_embed(page[1], "Select a slash-command link to run it in Discord, or use the shown prefix syntax. Existing permissions still apply.", section="Command center")
    ids = getattr(bot, "slash_command_ids", {})
    for name in page[2]:
        parts = []
        if name in slash:
            parts.append(f"</{name}:{ids[name]}>" if name in ids else f"`/{name}`")
        if name in prefix:
            signature = prefix[name].signature
            parts.append(f"`{p}{name}{' '+signature if signature else ''}`")
        desc = getattr(slash.get(name), "description", None) or getattr(prefix.get(name), "short_doc", "") or "See Discord command options."
        embed.add_field(name=name, value=(" · ".join(parts)[:230]+"\n"+desc[:150])[:1024], inline=False)
    return embed

class CategorySelect(discord.ui.Select):
    def __init__(self, bot):
        options = [discord.SelectOption(label=label, value=key, description=f"{len(names)} commands") for key,label,names in panel_pages(bot)]
        if len(options)>25:
            # Current command set fits. Do not create an invalid component if future cogs grow.
            options = options[:24] + [discord.SelectOption(label="Full command list", value="full")]
        super().__init__(placeholder="Choose a command category", options=options,
                         custom_id="edith:command-panel:category:v1")
        self.bot = bot

    async def callback(self, interaction):
        if not interaction.guild or dedicated_backup_guild(interaction.guild.id) or is_backup_channel(interaction.channel):
            return await interaction.response.send_message("Command center is unavailable here.", ephemeral=True)
        if self.values[0]=="full":
            groups, prefix, slash = command_groups(self.bot)
            embed=make_embed("All commands", "Open /panel for the interactive categories.", section="Command center")
            for label,names in groups.items():
                commands=" · ".join(f"/{name}" if name in slash else f".{name}" for name in names)
                for start in range(0,len(commands),1000):
                    embed.add_field(name=label,value=commands[start:start+1000],inline=False)
        else:
            embed=await page_embed(self.bot, interaction.guild, self.values[0])
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

class CommandPanel(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.add_item(CategorySelect(bot))
