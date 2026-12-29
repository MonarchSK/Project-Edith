"""Persistent command navigator. Selection never executes or bypasses command checks."""
import discord
import config
from core.presentation import make_embed, COLORS
from core.role_hub import NEON
from core.routing import guild_prefixes, dedicated_backup_guild, is_backup_channel

PANEL_TITLE = "EDITH · Commands"

SECTIONS = {
    "Community": ("AFK", "Birthdays", "Confessions", "ColorRoles", "RoleHub", "Nicknames", "Welcome"),
    "Activity": ("Leveling", "Bumping", "Revive"),
    "Events": ("Giveaways", "Announcements"),
    "Voice & music": ("Music", "PrivateVC"),
    "Support & safety": ("Tickets", "Moderation", "AutoMod", "AuditLogs"),
    "AI & dashboard": ("AIAssistant", "WebDashboard"),
    "Server administration": ("ServerSettings", "SecuritySetup", "ServerAudit", "LayoutSetup", "DiscordMemoryBackup", "RoleManager", "PanelDispatch"),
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
    embed = discord.Embed(title=PANEL_TITLE, color=NEON, description="**Your community control center.**\nExplore commands by category, then select an action to see how to use it.\nSlash and prefix commands supported.")
    embed.set_image(url=config.COLOR_BANNER)
    embed.set_footer(text="EDITH 2.0 • Command Matrix")
    return embed

def command_link(bot, name, prefix, slash, p):
    if name in slash:
        ids = getattr(bot, "slash_command_ids", {})
        return f"</{name}:{ids[name]}>" if name in ids else f"`/{name}`"
    return f"`{p}{name}`"

async def page_embed(bot, guild, key):
    _, prefix, slash = command_groups(bot)
    p = (await guild_prefixes(bot, guild))[0]
    page = next((page for page in panel_pages(bot) if page[0]==key), None)
    if not page:
        return make_embed("Command center", "This menu has changed. Reopen /panel.", tone="warning")
    links = [command_link(bot,name,prefix,slash,p) for name in page[2]]
    return discord.Embed(title=page[1], description=" · ".join(links), color=NEON)

async def detail_embed(bot,guild,name):
    _,prefix,slash=command_groups(bot)
    p=(await guild_prefixes(bot,guild))[0]
    if name not in prefix and name not in slash:
        return make_embed("Command unavailable","Reopen /panel.",tone="warning")
    parts=[]
    if name in slash:
        parts.append(command_link(bot,name,prefix,slash,p))
    if name in prefix:
        signature=prefix[name].signature
        parts.append(f"`{p}{name}{' '+signature if signature else ''}`")
    desc=getattr(slash.get(name),"description",None) or getattr(prefix.get(name),"short_doc","")
    return discord.Embed(title=name,description=" · ".join(parts)[:500]+("\n"+desc[:200] if desc else ""),color=NEON)

class CommandDetailSelect(discord.ui.Select):
    def __init__(self,bot,key):
        self.bot=bot
        names=next((names for page_key,_,names in panel_pages(bot) if key==page_key),[])
        super().__init__(placeholder="Command details",options=[discord.SelectOption(label=name,value=name) for name in names])
    async def callback(self,interaction):
        embed=await detail_embed(self.bot,interaction.guild,self.values[0])
        await interaction.response.edit_message(embed=embed,view=self.view,allowed_mentions=discord.AllowedMentions.none())

class CommandDetailView(discord.ui.View):
    def __init__(self,bot,key,interaction):
        super().__init__(timeout=180)
        self.user_id=interaction.user.id
        self.guild_id=interaction.guild.id
        self.add_item(CommandDetailSelect(bot,key))
    async def interaction_check(self,interaction):
        return bool(interaction.guild and interaction.guild.id==self.guild_id
                    and interaction.user.id==self.user_id and not is_backup_channel(interaction.channel))

class CategorySelect(discord.ui.Select):
    def __init__(self, bot):
        options = [discord.SelectOption(label=label, value=key) for key,label,names in panel_pages(bot)]
        if len(options)>25:
            # Current command set fits. Do not create an invalid component if future cogs grow.
            options = options[:24] + [discord.SelectOption(label="Full command list", value="full")]
        super().__init__(placeholder="Select category", options=options,
                         custom_id="edith:command-panel:category:v1")
        self.bot = bot

    async def callback(self, interaction):
        if not interaction.guild or dedicated_backup_guild(interaction.guild.id) or is_backup_channel(interaction.channel):
            return await interaction.response.send_message("Command center is unavailable here.", ephemeral=True)
        key=self.values[0]
        view=None
        if key=="full":
            groups, prefix, slash = command_groups(self.bot)
            embed=make_embed("All commands", "Open /panel for the interactive categories.", section="Command center")
            for label,names in groups.items():
                commands=" · ".join(f"/{name}" if name in slash else f".{name}" for name in names)
                for start in range(0,len(commands),1000):
                    embed.add_field(name=label,value=commands[start:start+1000],inline=False)
        else:
            embed=await page_embed(self.bot, interaction.guild, key)
            if any(k==key for k,_,_ in panel_pages(self.bot)):
                view=CommandDetailView(self.bot,key,interaction)
        kwargs={"view": view} if view is not None else {}
        await interaction.response.send_message(embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **kwargs)

class CommandPanel(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=None)
        self.add_item(CategorySelect(bot))
