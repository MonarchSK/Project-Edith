"""Guild-scoped, repeatable startup dispatch of EDITH's permanent interactive panels."""
import asyncio
from collections import defaultdict
import re
from typing import Union

import discord
from discord.ext import commands

import config
from core.command_panel import PANEL_TITLE
from core.onboarding_ui import onboarding_view
from core.member_hub import HUB_NAME, HUB_TOPIC, MODULES, MemberHubView, hub_embed, interaction_failure
from core.presentation import panel_embed
from core.routing import configured_channel, dedicated_backup_guild, is_backup_channel

# Exact normalized aliases: no fuzzy match to staff, audit or backup channels.
TARGETS = {
    "tickets": ("tickets", "ticket", "support", "ticket-support"),
    "birthdays": ("birthdays", "birthday"),
    "confessions": ("confession", "confessions"),
    "colors": ("colours", "colors", "colour-roles", "color-roles"),
    "nicknames": ("change-nickname", "nicknames", "nickname"),
    "voice": ("private-vc", "private-voice", "private-voice-lounges"),
    "roles": ("roles", "self-roles", "role-menu", "role-nexus"),
    "levels": ("level-perks", "level-rewards", "leveling", "levels", "rank"),
    "rules": ("server-rules", "rules", "rules-and-info", "registration"),
    "bump": ("bump", "server-bump", "bumping"),
    "giveaways": ("giveaways", "giveaway"),
    "competitions": ("competitions", "competition", "contests", "contest"),
    "music": ("edith-music", "music-commands"),
    "commands": ("bot-commands", "commands", "bot-cmd", "cmds", "bot-directives"),
}
FALLBACK = ("roles", "levels")
ROUTES = {"commands": "commands", "confessions": "confessions", "bump": "bump", "giveaways": "giveaways"}
OLD_TITLES = {
    "tickets": ("Server Dispatch & Assistance Hub",),
    "birthdays": ("Register your birthday",),
    "confessions": ("Confessions Booth Plugin",),
    "colors": ("EDITH · Color Studio", "EDITH · Color", "Color Studio Plugin", "Color Studio"),
    "nicknames": ("Identity Studio // Nickname Terminal",),
    "voice": ("Private Voice Lounge Terminal",),
    "roles": ("EDITH · Role Nexus",),
    "levels": ("EDITH · Level Milestones",),
    "bump": ("EDITH · DISBOARD Terminal",),
    "commands": (PANEL_TITLE, "EDITH · Commands", "Active Command Roster", "Command Matrix", "Command Roster", "EDITH command directory"),
}

def normalized(name):
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")

def find_channel(guild, aliases):
    found = [c for c in guild.text_channels if not is_backup_channel(c)
             and normalized(c.name) in aliases]
    return found[0] if len(found) == 1 else None

def permitted(channel, guild, *, music=False):
    expected = (discord.TextChannel, discord.VoiceChannel) if music else discord.TextChannel
    if not isinstance(channel, expected) or channel.guild.id != guild.id or is_backup_channel(channel):
        return False
    perms = channel.permissions_for(guild.me)
    return perms.view_channel and perms.send_messages and perms.embed_links and perms.read_message_history

def legacy(guild):
    return bool(config.LEGACY_GUILD_ID and guild.id == config.LEGACY_GUILD_ID)

class ActivityView(discord.ui.View):
    def __init__(self, bot, mode):
        super().__init__(timeout=None)
        self.bot, self.mode = bot, mode
        button = discord.ui.Button(label="My rank" if mode == "levels" else "My bump status",
            emoji="📊" if mode == "levels" else "⏱️", style=discord.ButtonStyle.primary,
            custom_id=f"edith:dispatch:{mode}:v1")
        button.callback = self.show
        self.add_item(button)

    async def show(self, interaction):
        guild = interaction.guild
        if not guild or dedicated_backup_guild(guild.id) or is_backup_channel(interaction.channel):
            return await interaction.response.send_message("Unavailable here.", ephemeral=True)
        cog = self.bot.get_cog("Leveling" if self.mode == "levels" else "Bumping")
        if not cog:
            return await interaction.response.send_message("Module unavailable.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if self.mode == "levels":
                payload = await asyncio.wait_for(cog.rank_message(interaction.user,interaction.channel,private=True),timeout=20)
            else:
                payload = {"embed": await asyncio.wait_for(cog.status_embed(guild,interaction.user),timeout=20)}
            await interaction.followup.send(**payload,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        except Exception as exc:
            await interaction_failure(interaction,exc,label=f"Activity {self.mode}")

def levels_embed():
    from core.progression import MILESTONE_ROLES, MAX_LEVEL
    from cogs.leveling import BOOSTER_XP_MULTIPLIER
    embed = panel_embed("levels", "EDITH // Rank Milestones", "**Earn XP. Unlock ranks.**\nChat, join voice lounges, bump through DISBOARD and claim XP drops.")
    rewards = [f"**LVL {level:02d}** {role.split(' · ',1)[-1]}" for level, (role, _) in MILESTONE_ROLES.items()]
    embed.add_field(name="Milestone rewards", value="\n".join(
        " · ".join(rewards[i:i+3]) for i in range(0,len(rewards),3)), inline=False)
    embed.set_footer(text=f"Max level {MAX_LEVEL} • Server boosters: {BOOSTER_XP_MULTIPLIER}× XP • /rank")
    return embed

def bump_embed():
    return panel_embed("bump", "EDITH // DISBOARD", "**Promote the server with DISBOARD's /bump.**\nVerified bumps earn **200 base XP**. EDITH tracks your streak and reminds the assigned Bump Pings role when the next bump is due.") 

class PanelDispatch(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.locks = defaultdict(asyncio.Lock)
        self.views = {key: ActivityView(bot, key) for key in ("levels", "bump")}

    async def cog_load(self):
        self.bot.add_view(MemberHubView(self))
        for view in self.views.values():
            self.bot.add_view(view)

    async def enabled(self, guild):
        return not dedicated_backup_guild(guild.id) and await self.bot.guild_settings.get(guild.id, "auto_panels", legacy(guild))

    async def prepare(self, guild):
        """One-time requested activation on the original server, not other public guilds."""
        if not legacy(guild) or dedicated_backup_guild(guild.id):
            return
        s = self.bot.guild_settings
        if await s.get(guild.id, "auto_panels_initialized", False):
            await self.repair_giveaway_route(guild)
            return
        values = {"auto_panels": True, "role_autosetup": True, "rolehub_enabled": True,
                  "auto_panels_initialized": True, "auto_panels_registration_pending": True}
        for key, field in ROUTES.items():
            # Preserve a valid explicit route; recover absent/zero routes from this guild.
            if not await configured_channel(self.bot, guild, field) and not await s.get(guild.id, field):
                channel = find_channel(guild, TARGETS[key])
                if channel:
                    values[field] = channel.id
        for field, names in (("announcements", ("announcements",)),):
            if not await configured_channel(self.bot, guild, field) and not await s.get(guild.id, field):
                channel = find_channel(guild, names)
                if channel:
                    values[field] = channel.id
        await s.set_many(guild.id, values)
        self.dirty()
        await self.repair_giveaway_route(guild)

    async def repair_giveaway_route(self, guild):
        """One-time owner-requested recovery for the original guild only."""
        if not legacy(guild) or not await self.enabled(guild):
            return False
        s = self.bot.guild_settings
        if await s.get(guild.id, "giveaway_panel_route_repaired_v1", False):
            return False
        current = await self.target(guild, "giveaways")
        if current is not None:
            # Never route around an existing channel with insufficient permissions.
            if not permitted(current, guild):
                return False
            await s.set_many(guild.id, {"giveaway_panel_route_repaired_v1": True})
            self.dirty()
            return False
        candidate = await configured_channel(self.bot, guild, "giveaways") or find_channel(guild, TARGETS["giveaways"])
        if not permitted(candidate, guild):
            return False
        await s.set_many(guild.id, {"giveaways": candidate.id, "panel_target_giveaways": candidate.id,
                                    "giveaway_panel_route_repaired_v1": True})
        self.dirty()
        print(f"[AUTO-DISPATCH {guild.id}] Restored giveaway route to #{candidate.name}")
        return True

    def dirty(self):
        backup = self.bot.get_cog("DiscordMemoryBackup")
        if backup:
            backup.mark_dirty(reason="Automatic panel settings")

    async def target(self, guild, key):
        s = self.bot.guild_settings
        explicit = await s.get(guild.id, f"panel_target_{key}")
        if explicit is not None:
            return guild.get_channel(explicit) if explicit else None
        if key in ROUTES:
            channel = await configured_channel(self.bot, guild, ROUTES[key])
            if channel:
                return channel
            # Don't silently route around a configured target.
            if await s.get(guild.id, ROUTES[key]) is not None:
                return None
        if key == "roles":
            stored = await s.get(guild.id, "rolehub_channel")
            if stored:
                return guild.get_channel(stored)
        if key == "music":
            # Prefer the exact existing EDITH Music regular voice channel.
            # Never route to its old Stage/Beta channel or another bot's music room.
            voice = [c for c in getattr(guild, "voice_channels", ())
                     if normalized(c.name) == "edith-music" and not is_backup_channel(c)]
            if voice:
                return voice[0] if len(voice) == 1 else None
        channel = find_channel(guild, TARGETS[key])
        if not channel and key in FALLBACK:
            channel = await configured_channel(self.bot, guild, "commands") or find_channel(guild, TARGETS["commands"])
        return channel

    async def activate_registration(self, guild, posted=False):
        s = self.bot.guild_settings
        if not legacy(guild) or not await s.get(guild.id, "auto_panels_registration_pending", False):
            return
        welcome = self.bot.get_cog("Welcome")
        channel = await self.target(guild, "rules")
        if posted and welcome and await welcome.member_role(guild) and permitted(channel, guild) and channel.permissions_for(guild.default_role).view_channel:
            await s.set_many(guild.id, {"onboarding_mode": "required", "auto_panels_registration_pending": False})
            self.dirty()
            print(f"[AUTO-DISPATCH {guild.id}] Mandatory registration enabled")
        else:
            print(f"[AUTO-DISPATCH {guild.id}] Registration not changed: safe Member role and accessible rules channel required")

    async def content(self, guild, key):
        cogs = {"tickets":"Tickets", "birthdays":"Birthdays", "confessions":"Confessions",
                "colors":"ColorRoles", "nicknames":"Nicknames", "voice":"PrivateVC"}
        if key in cogs:
            cog = self.bot.get_cog(cogs[key])
            if not cog:
                return None
            embed = (await cog.create_panel_embed(guild) if key == "birthdays" else
                     cog.create_panel_embed(guild) if key == "voice" else cog.create_panel_embed())
            return embed, cog.active_view
        if key == "roles":
            from cogs.role_hub import nexus_embed
            cog = self.bot.get_cog("RoleHub")
            if cog and await self.bot.guild_settings.get(guild.id, "rolehub_enabled", False):
                return nexus_embed(), cog.view
        if key == "rules":
            cog = self.bot.get_cog("Welcome")
            pending = legacy(guild) and await self.bot.guild_settings.get(guild.id, "auto_panels_registration_pending", False)
            if cog and (await cog.onboarding_mode(guild.id) != "off" or pending):
                return cog.onboarding_embed(guild), onboarding_view(guild.id)
        if key == "levels" and self.bot.get_cog("Leveling"):
            return levels_embed(), self.views[key]
        if key == "bump" and self.bot.get_cog("Bumping"):
            return bump_embed(), self.views[key]
        if key == "competitions":
            from cogs.competitions import panel_embed as competition_panel_embed
            cog = self.bot.get_cog("Competitions")
            if cog:
                return competition_panel_embed(), cog.hub_view
        if key == "giveaways":
            from cogs.giveaways import giveaway_panel_embed
            cog = self.bot.get_cog("Giveaways")
            if cog:
                return giveaway_panel_embed(), cog.create_view
        if key == "music":
            from cogs.music import music_control_embed
            cog = self.bot.get_cog("Music")
            if cog:
                return music_control_embed(), cog.control_view
        if key == "commands":
            from core.command_panel import panel_home, CommandPanel
            return await panel_home(self.bot, guild), CommandPanel(self.bot)
        return None

    async def upsert(self, guild, channel, key, embed, view):
        s = self.bot.guild_settings
        titles = {normalized(t) for t in (*OLD_TITLES.get(key, ()), embed.title)}
        def matches(msg):
            return (msg.author.id == self.bot.user.id and msg.embeds
                    and (normalized(msg.embeds[0].title or "") in titles
                         or (key == "commands" and any(t in normalized(msg.embeds[0].title or "") for t in titles))))
        stored = await s.get(guild.id, f"panel_message_{key}")
        if not stored and key == "roles" and channel.id == await s.get(guild.id, "rolehub_channel"):
            stored = await s.get(guild.id, "rolehub_message")
        msg = None
        if stored:
            try:
                candidate = await channel.fetch_message(stored)
                if matches(candidate):
                    msg = candidate
            except discord.NotFound:
                pass
        if not msg:
            async for candidate in channel.pins():
                if matches(candidate):
                    msg = candidate
                    break
        if not msg:
            async for candidate in channel.history(limit=100):
                if matches(candidate):
                    msg = candidate
                    break
        kwargs = dict(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        if msg:
            await msg.edit(**kwargs)
            action = "refreshed"
        else:
            msg = await channel.send(**kwargs)
            action = "posted"
        updates = {f"panel_message_{key}": msg.id}
        if key == "roles":
            updates.update(rolehub_channel=channel.id, rolehub_message=msg.id)
        await s.set_many(guild.id, updates)
        return action

    async def hub_enabled(self, guild):
        # This is the original server's requested layout, not a global public-bot change.
        return legacy(guild) and await self.enabled(guild)

    async def hub_channel(self, guild, *, create=False):
        if not await self.hub_enabled(guild):
            return None
        s = self.bot.guild_settings
        stored = await s.get(guild.id, "member_hub_channel")
        channel = guild.get_channel(stored) if stored else None
        if channel is not None:
            return channel if permitted(channel, guild) and channel.topic == HUB_TOPIC else None
        matches = [c for c in guild.text_channels if normalized(c.name) == HUB_NAME]
        if matches:
            # Recover only our own marked channel; never appropriate similarly named channels.
            if len(matches) != 1 or matches[0].topic != HUB_TOPIC or not permitted(matches[0], guild):
                return None
            channel = matches[0]
        elif create:
            welcome = self.bot.get_cog("Welcome")
            # If mandatory registration is about to be enabled, fail closed as well.
            required = bool(welcome and await welcome.onboarding_mode(guild.id) == "required"
                or await s.get(guild.id, "auto_panels_registration_pending", False))
            member = await welcome.member_role(guild) if required and welcome else None
            if required and member is None:
                return None
            if not guild.me.guild_permissions.manage_channels:
                return None
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=not required, read_message_history=not required, send_messages=False,
                    create_public_threads=False, create_private_threads=False, send_messages_in_threads=False),
                guild.me: discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                    send_messages=True, embed_links=True)
            }
            if member:
                overwrites[member] = discord.PermissionOverwrite(view_channel=True, read_message_history=True,
                    send_messages=False, use_application_commands=True, create_public_threads=False,
                    create_private_threads=False, send_messages_in_threads=False)
            categories = [c for c in guild.categories if normalized(c.name) == "startup-support"]
            channel = await guild.create_text_channel(HUB_NAME,
                category=categories[0] if len(categories) == 1 else None,
                overwrites=overwrites, topic=HUB_TOPIC, reason="Owner requested one EDITH member hub")
        else:
            return None
        if not permitted(channel, guild):
            return None
        await s.set_many(guild.id, {"member_hub_channel": channel.id})
        self.dirty()
        return channel

    async def retire_member_panels(self, guild, hub):
        """Retire only positively identified, tracked EDITH panels, not channels/history."""
        s = self.bot.guild_settings
        for key in MODULES:
            try:
                channel = await self.target(guild, key)
                mid = await s.get(guild.id, f"panel_message_{key}")
                if not mid and key == "roles":
                    mid = await s.get(guild.id, "rolehub_message")
                if not channel or channel.id == hub.id or not mid or not permitted(channel, guild):
                    continue
                msg = await channel.fetch_message(mid)
                content = await self.content(guild, key)
                # An exact tracked ID and matching EDITH title are both required.
                if (msg.author.id != self.bot.user.id or not msg.embeds or not content):
                    continue
                titles = {normalized(t) for t in (*OLD_TITLES.get(key, ()), content[0].title)}
                if normalized(msg.embeds[0].title or "") not in titles:
                    continue
                await msg.edit(content=f"Moved to {hub.mention}. Open EDITH Nexus to use this module.",
                               embed=None, view=None, allowed_mentions=discord.AllowedMentions.none())
            except discord.NotFound:
                continue
            except Exception as exc:
                print(f"[MEMBER HUB {guild.id}] {key} old panel retained ({type(exc).__name__})")

    async def refresh_member_hub(self, guild):
        """Caller holds dispatch lock; publish before retiring any old controls."""
        channel = await self.hub_channel(guild, create=True)
        if not channel:
            return None
        action = await self.upsert(guild, channel, "member_hub", hub_embed(), MemberHubView(self))
        await self.retire_member_panels(guild, channel)
        self.dirty()
        result = f"{action} in #{channel.name}"
        print(f"[MEMBER HUB {guild.id}] {result}")
        return result

    async def dispatch(self, guild):
        if not await self.enabled(guild):
            return []
        results = []
        async with self.locks[guild.id]:
            rules_posted = False
            merged = False
            if await self.hub_enabled(guild):
                try:
                    hub_result = await self.refresh_member_hub(guild)
                    if hub_result:
                        merged = True
                        results.append(f"member_hub: {hub_result}")
                    else:
                        results.append("member_hub: unavailable; existing panels preserved")
                except Exception as exc:
                    results.append(f"member_hub: failed ({type(exc).__name__}); existing panels preserved")
                    print(f"[MEMBER HUB {guild.id}] failed ({type(exc).__name__})")
            for key in TARGETS:
                if merged and key in MODULES:
                    continue
                try:
                    channel = await self.target(guild, key)
                    if channel is None:
                        result = "skipped (no configured or uniquely named target)"
                    elif not permitted(channel, guild, music=key == "music"):
                        result = "skipped (unsafe target or missing bot channel permissions)"
                    else:
                        content = await self.content(guild, key)
                        result = (f"{await self.upsert(guild, channel, key, *content)} in #{channel.name}"
                                  if content else "skipped (module disabled)")
                        if key == "rules" and content:
                            rules_posted = True
                except Exception as exc:
                    result = f"failed ({type(exc).__name__})"
                results.append(f"{key}: {result}")
                print(f"[AUTO-DISPATCH {guild.id}] {key}: {result}")
            await self.activate_registration(guild, rules_posted)
            self.dirty()
        return results

    @commands.hybrid_command(name="autopanels", description="Administrator: enable, refresh or disable automatic panel dispatch.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def autopanels(self, ctx, mode: str = "refresh"):
        if dedicated_backup_guild(ctx.guild.id) or is_backup_channel(ctx.channel):
            return await ctx.send("Unavailable here.", ephemeral=True)
        if mode not in ("enable", "refresh", "disable"):
            return await ctx.send("Choose enable, refresh or disable.", ephemeral=True)
        await ctx.defer(ephemeral=True)
        if mode != "refresh":
            await self.bot.guild_settings.set(ctx.guild.id, "auto_panels", mode == "enable")
            self.dirty()
        if mode == "disable":
            return await ctx.send("Automatic dispatch disabled. Existing panels remain.", ephemeral=True)
        results = await self.dispatch(ctx.guild)
        await ctx.send("\n".join(results) or "Automatic dispatch is disabled.", ephemeral=True,
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.hybrid_command(name="panelchannel", description="Administrator: select an existing channel for an automatic panel.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def panelchannel(self, ctx, panel: str, channel: Union[discord.TextChannel, discord.VoiceChannel]):
        if panel not in TARGETS or dedicated_backup_guild(ctx.guild.id) or is_backup_channel(ctx.channel) or not permitted(channel, ctx.guild, music=panel == "music"):
            return await ctx.send("Choose a valid panel and accessible channel (voice is supported for music only): " + ", ".join(TARGETS), ephemeral=True)
        updates = {f"panel_target_{panel}": channel.id}
        if panel in ROUTES:
            updates[ROUTES[panel]] = channel.id
        await self.bot.guild_settings.set_many(ctx.guild.id, updates)
        self.dirty()
        await ctx.send(f"{panel}: {channel.mention}. Use /autopanels refresh to dispatch.", ephemeral=True)

async def setup(bot):
    await bot.add_cog(PanelDispatch(bot))
