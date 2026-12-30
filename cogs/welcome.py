import os
import asyncio
from core.presentation import panel_embed, styled_embed
import discord
from core.presentation import make_embed, member_embed
from discord import app_commands
from discord.ext import commands
from datetime import datetime, timezone
import config
from core.routing import configured_channel, dedicated_backup_guild, is_backup_channel
from core.security import safe_self_role,unique_named_role,allowed
from core.onboarding import (RULES, RULES_VERSION, parse_registration, membership_key,
    profile_for, register, accepted_for, safe_member_role)
from core.onboarding_ui import onboarding_view, OnboardingButton


def is_welcome_authorized(member: discord.Member) -> bool:
    if not isinstance(member, discord.Member):
        return False
    if member.guild_permissions.administrator:
        return True
    director_role = getattr(config, "DIRECTOR_ROLE_NAME", "Director").lower()
    allowed_roles = {director_role, "authority", "admin", "administrator", "head mod"}
    return any(r.name.lower() in allowed_roles for r in member.roles)


class WelcomePortalView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Server Rules", style=discord.ButtonStyle.secondary, custom_id="btn_welcome_view_rules")
    async def rules_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed = make_embed(
            "Server rules",
            description=(
                "**1. Respect Everyone:** Zero tolerance for toxicity, hate speech, or harassment.\n"
                "**2. Keep Channels On-Topic:** Use appropriate channels for media, commands, and bots.\n"
                "**3. No Unauthorized Promotion:** Advertising or solicitation in DMs is strictly prohibited.\n"
                "**4. Respect Discord ToS:** Follow all Discord Community Guidelines.\n"
                "**5. Staff Authority:** Decisions made by Administrators and Directors are final."
            ),
            section="Welcome"
        )
        embed.set_footer(text="EDITH • Server rules")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Channel Directory", style=discord.ButtonStyle.secondary, custom_id="btn_welcome_view_directory")
    async def directory_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        embed = make_embed(
            "Channel guide",
            description=(
                f"Welcome to **{guild.name}**! Quick navigation links:\n\n"
                f"• **💬 General Lounge:** Main discussion & hangout hub.\n"
                f"• **🎙️ Voice Lounges:** Low-latency voice, gaming lobbies, and party chats.\n"
                f"• **🎁 Giveaways:** Special events, XP milestones, and Nitro draws.\n"
                f"• **🛠️ Support Desk:** Open a private ticket with staff at any time.\n"
                f"• **🏷️ Identity Studio:** Customize your nickname and cosmetic colors."
            ),
            section="Welcome"
        )
        embed.set_footer(text="EDITH • Channel guide")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Roles and perks", style=discord.ButtonStyle.success, custom_id="btn_welcome_view_roles")
    async def roles_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        embed = make_embed(
            "Roles and perks",
            description=(
                "• **Rank Milestones:** Chat and stay in voice to hit Levels **5, 10, 20, 30 … 100** for exclusive roles!\n"
                "• **Server Boosters:** Enjoy an automatic **1.5x XP Multiplier** on all activities.\n"
                "• **Bump Pings:** Administrator-managed access and notifications for DISBOARD bump reminders. Check `.bumpstatus` anytime.\n"
                "• **Revive Alerts:** Opt in using the Revive alerts button on a chat revive message."
            ),
            section="Welcome"
        )
        embed.set_footer(text="EDITH • Roles and perks")
        await interaction.response.send_message(embed=embed, ephemeral=True)


class Welcome(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.portal_view = WelcomePortalView()

    async def cog_load(self):
        """Self-registers persistent view once to keep buttons functional across bot restarts."""
        self.bot.add_view(self.portal_view)
        self.bot.add_dynamic_items(OnboardingButton)

    async def cog_unload(self):
        self.bot.remove_dynamic_items(OnboardingButton)

    async def onboarding_mode(self,guild_id):
        if dedicated_backup_guild(guild_id):
            return "off"
        return await self.bot.guild_settings.get(guild_id,"onboarding_mode","off")

    async def member_role(self,guild):
        role=unique_named_role(guild,config.MEMBER_ROLE_NAME)
        staff=await self.bot.guild_settings.get(guild.id,"staff_roles",{})
        if safe_member_role(role,guild,staff):
            return role
        return None

    def onboarding_embed(self,guild):
        text=RULES+"\n\nBy selecting **Accept rules & register** and submitting the form, you agree to these rules. "
        text+="Use a preferred name, not a legal name. The joining reason is stored privately for server administrators. "
        text+="Birthday registration is required and uses only day/month; birthdays may be announced in this server. "
        text+="No birth year, passwords or private information. Finish any native Discord rules screening too."
        dashboard=self.bot.get_cog("WebDashboard")
        if dashboard and dashboard.service:
            origin=dashboard.service.config.public_url
            text+=f"\n\n[EDITH Terms]({origin}/terms) · [Privacy Policy]({origin}/privacy)"
        embed = panel_embed("rules", f"Join {guild.name}", text, banner=False)
        embed.set_footer(text=f"EDITH 2.0 • Registration • rules v{RULES_VERSION}")
        return embed

    def dirty_onboarding(self):
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup and hasattr(backup,"mark_dirty"):
            backup.mark_dirty(reason="Member onboarding")

    async def grant_member(self,member,profile):
        if await self.onboarding_mode(member.guild.id)!="required":
            return "Onboarding complete. No role change is required."
        if not accepted_for(profile,member):
            return "Please complete registration for your current membership."
        if member.pending:
            return "Registration saved. Complete Discord's native Rules Screening first."
        role=await self.member_role(member.guild)
        if not role:
            return "Registration saved, but the Member role is missing or unsafe. Contact an administrator, then retry /onboard."
        if role not in member.roles:
            try:
                await member.add_roles(role,reason="Member accepted server rules and registered")
            except discord.HTTPException:
                return "Registration saved, but Discord refused the role update. Ask an administrator to check EDITH's role position, then retry /onboard."
        return f"Registration complete. Your {discord.utils.escape_markdown(role.name)} role is active."

    async def submit_onboarding(self,interaction,guild_id,name,birthday,reason):
        guild=self.bot.get_guild(guild_id)
        if not guild or await self.onboarding_mode(guild_id)=="off":
            return await interaction.followup.send("Registration is unavailable.",ephemeral=True)
        try:
            member=await guild.fetch_member(interaction.user.id)
            if member.bot or member.guild.id!=guild_id or member.id!=interaction.user.id:
                raise ValueError("A current server membership is required.")
            name,date,reason=parse_registration(name,birthday,reason)
            created,added=await asyncio.to_thread(register,self.bot.db_path,guild_id,member.id,
                membership_key(member),name,date,reason)
            if created:
                self.dirty_onboarding()
            profile=await asyncio.to_thread(profile_for,self.bot.db_path,guild_id,member.id)
            status=await self.grant_member(member,profile)
            if date:
                status+="\nBirthday registered." if added else "\nExisting birthday or registration retained."
            await interaction.followup.send(status,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        except ValueError as error:
            await interaction.followup.send(str(error)+" Open /onboard to retry.",ephemeral=True)
        except discord.HTTPException:
            await interaction.followup.send("Could not verify your current membership. Try /onboard again.",ephemeral=True)
        except Exception as error:
            print(f"[ONBOARDING] Registration failed: {type(error).__name__}")
            await interaction.followup.send("Registration could not be saved. Please retry /onboard.",ephemeral=True)

    @commands.hybrid_command(name="onboard",description="Open or resume private member registration.")
    @commands.guild_only()
    async def onboard(self,ctx):
        if await self.onboarding_mode(ctx.guild.id)=="off" or is_backup_channel(ctx.channel):
            return await ctx.send("Registration is not enabled here.",ephemeral=True)
        profile=await asyncio.to_thread(profile_for,self.bot.db_path,ctx.guild.id,ctx.author.id)
        if accepted_for(profile,ctx.author):
            try:
                member=await ctx.guild.fetch_member(ctx.author.id)
            except discord.HTTPException:
                return await ctx.send("Could not verify membership. Please retry /onboard.",ephemeral=True)
            status=await self.grant_member(member,profile)
            return await ctx.send(status,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        await ctx.send(embed=self.onboarding_embed(ctx.guild),
            view=onboarding_view(ctx.guild.id,ctx.author.id),ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())

    @commands.hybrid_command(name="onboardconfig",description="Administrator: configure join registration (off, optional, required).")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def onboardconfig(self,ctx,mode:str=""):
        mode=mode.strip().lower()
        if dedicated_backup_guild(ctx.guild.id) or is_backup_channel(ctx.channel):
            return await ctx.send("Registration is not available in the backup vault.",ephemeral=True)
        if not mode:
            return await ctx.send(f"Onboarding: {await self.onboarding_mode(ctx.guild.id)}. Modes: off, optional, required.",ephemeral=True)
        if mode not in ("off","optional","required"):
            return await ctx.send("Choose off, optional or required.",ephemeral=True)
        if mode=="required" and not await self.member_role(ctx.guild):
            return await ctx.send("Create a safe Member role below EDITH, with ordinary community permissions only. Do not grant staff privileges or backup access.",ephemeral=True)
        await self.bot.guild_settings.set(ctx.guild.id,"onboarding_mode",mode)
        self.dirty_onboarding()
        await ctx.send(f"Onboarding set to {mode}. Existing roles remain unchanged. For required mode, make sure new members can use /onboard in an accessible channel.",ephemeral=True)

    @commands.hybrid_command(name="onboardpanel",description="Administrator: post the registration button in the current accessible channel.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def onboardpanel(self,ctx):
        if await self.onboarding_mode(ctx.guild.id)=="off" or is_backup_channel(ctx.channel):
            return await ctx.send("Enable onboarding first and choose a non-backup channel.",ephemeral=True)
        await ctx.send(embed=self.onboarding_embed(ctx.guild),view=onboarding_view(ctx.guild.id),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.hybrid_command(name="onboardinginfo",description="Administrator: review a member's private registration.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def onboardinginfo(self,ctx,member:discord.Member):
        if member.guild.id!=ctx.guild.id or dedicated_backup_guild(ctx.guild.id) or is_backup_channel(ctx.channel):
            return
        profile=await asyncio.to_thread(profile_for,self.bot.db_path,ctx.guild.id,member.id)
        if not profile:
            text="No onboarding registration found for this member."
        elif not accepted_for(profile,member):
            text="This member has no completed registration for their current membership."
        else:
            clean=lambda value: discord.utils.escape_mentions(discord.utils.escape_markdown(value))
            text=(f"**Registration for {clean(member.display_name)}**\n"
                  f"Preferred name: {clean(profile['preferred_name'])}\n"
                  f"Reason: {clean(profile['join_reason'])}\n"
                  f"Accepted rules v{profile['rules_version']}: <t:{profile['accepted_at']}:f>")
        if ctx.interaction:
            await ctx.send(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
        else:
            try:
                await ctx.author.send(text,allowed_mentions=discord.AllowedMentions.none())
                await ctx.send("Registration details sent privately.")
            except discord.HTTPException:
                await ctx.send("Could not send a private message. Use /onboardinginfo.")

    @commands.Cog.listener()
    async def on_member_update(self,before,after):
        if before.pending and not after.pending and await self.onboarding_mode(after.guild.id)=="required":
            profile=await asyncio.to_thread(profile_for,self.bot.db_path,after.guild.id,after.id)
            if accepted_for(profile,after):
                await self.grant_member(after,profile)

    def create_welcome_embed(self, guild: discord.Guild) -> discord.Embed:
        embed = make_embed(
            f"Welcome to {guild.name}",
            description=(
                f"Welcome to **{guild.name}** — your premiere destination for community hangouts, "
                f"gaming lobbies, active voice lounges, exclusive giveaways, and events!\n\n"
                f"Whether you're looking to squad up for games, share media, earn XP milestones, or relax in voice, "
                f"you have found your new digital home."
            ),
            section="Welcome",
            timestamp=datetime.now(timezone.utc)
        )

        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)

        banner_url = (
            getattr(config, "WELCOME_BANNER", None)
            or getattr(config, "COLOR_BANNER", None)
            or getattr(config, "TICKET_BANNER", None)
        )
        if banner_url:
            embed.set_image(url=banner_url)

        embed.add_field(
            name="Community",
            value=(
                "Join our public text lounges to chat about hobbies, tech, music, and daily life. "
                "Active conversation spawns **Random XP Drops (10–1000 XP)** that you can claim in real time!"
            ),
            inline=False
        )

        embed.add_field(
            name="Voice and gaming",
            value=(
                "Jump into open **Voice Lounges** to stream gameplay, listen to music, or hop into co-op matches. "
                "Earning voice time grants passive **10 XP per minute** toward your operative rank!"
            ),
            inline=False
        )

        embed.add_field(
            name="Events and rewards",
            value=(
                "We host regular community giveaways, Discord Nitro drops, and custom server perks. "
                "**Server Boosters** receive an automatic **1.5x XP Boost** across chat and voice channels."
            ),
            inline=False
        )

        embed.add_field(
            name="Profile and support",
            value=(
                "• **Level 10+ Nicknames:** Unlock custom alias modification in our Identity Studio.\n"
                "• **Birthday Tracking:** Register your birthday to receive an automated celebration.\n"
                "• **Staff Dispatch:** Open a private ticket with our Directorate team anytime."
            ),
            inline=False
        )

        embed.set_footer(
            text=f"EDITH • Members: {guild.member_count}",
            icon_url=guild.icon.url if guild.icon else None
        )
        return embed

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        """Greets new members and optionally assigns the base member role."""
        guild = member.guild
        if member.bot:
            return

        mode=await self.onboarding_mode(guild.id)
        if mode in ("required","optional"):
            # Never grant Member on join in required mode; do not send a public welcome.
            if mode=="optional" and not member.pending:
                role=unique_named_role(guild,config.MEMBER_ROLE_NAME)
                if role and await self.member_role(guild)==role:
                    try:
                        await member.add_roles(role,reason="Existing optional onboarding auto-role")
                    except discord.HTTPException:
                        pass
            try:
                await member.send(embed=self.onboarding_embed(guild),
                    view=onboarding_view(guild.id,member.id),allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                # DM privacy settings may block this. /onboard and a staff-posted panel
                # remain available; never expose registration or create channels.
                print(f"[ONBOARDING] DM unavailable in guild {guild.id}; use /onboard.")
            return

        # 1. Auto-assign default member role if configured
        role_name = getattr(config, "MEMBER_ROLE_NAME", None)
        if role_name:
            role = unique_named_role(guild,role_name)
            if safe_self_role(role,guild):
                try:
                    await member.add_roles(role, reason="Auto-role assigned on join")
                except discord.Forbidden:
                    pass

        # 2. Dispatch arrival greeting to welcome channel
        channel = await configured_channel(self.bot,guild,"welcome")
        if not channel and await self.bot.guild_settings.get(guild.id,"welcome") is None:
            channel=guild.system_channel
        if not channel:
            return

        embed = member_embed(
            "New member connected", member,
            description=(
                f"Welcome {member.mention} to **{guild.name}**!\n\n"
                f"• Check out our server rules and navigation directory below.\n"
                f"• Level up by joining text chats and voice lounges!\n"
                f"• You are member **#{guild.member_count}**."
            ),
            section="Welcome",
            timestamp=datetime.now(timezone.utc)
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.set_footer(text="EDITH • Welcome")

        try:
            await channel.send(content=member.mention, embed=embed, view=self.portal_view, allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False))
        except Exception as e:
            print(f"[WELCOME JOIN ERROR] {e}")

    @app_commands.command(name="welcome", description="Post the official long-form server welcome guide into a designated channel.")
    @app_commands.describe(channel="Channel where the welcome message should be published")
    async def slash_welcome(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        if not await allowed(self.bot,interaction.user,"broadcast"):
            embed = styled_embed(
                title="⛔ Authority Clearance Required",
                description="This protocol is restricted to **Administrators**, **Directors**, and **Authority Staff**.",
                color=discord.Color.red()
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        target_channel = channel or interaction.channel
        embed = self.create_welcome_embed(interaction.guild)

        try:
            await target_channel.send(embed=embed, view=self.portal_view)
            await interaction.followup.send(f"✅ Official server welcome guide deployed to {target_channel.mention}!", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send(f"❌ Missing permissions to send messages in {target_channel.mention}.", ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"⚠️ Failed to dispatch welcome message: `{e}`", ephemeral=True)

    @commands.command(name="welcome", aliases=["postwelcome", "welcomepanel"])
    async def prefix_welcome(self, ctx: commands.Context, channel: discord.TextChannel = None):
        """Deploy the welcome guide: .welcome [#channel]"""
        if not await allowed(self.bot,ctx.author,"broadcast"):
            try:
                await ctx.message.delete()
            except Exception:
                pass
            await ctx.send("⛔ **Access Denied:** Only Administrators, Directors, and Authority roles may run this command.", delete_after=5)
            return

        target_channel = channel or ctx.channel
        try:
            await ctx.message.delete()
        except Exception:
            pass

        embed = self.create_welcome_embed(ctx.guild)
        try:
            await target_channel.send(embed=embed, view=self.portal_view)
            if target_channel.id != ctx.channel.id:
                await ctx.send(f"✅ Welcome guide published to {target_channel.mention}.", delete_after=5)
        except discord.Forbidden:
            await ctx.send(f"❌ Edith lacks permissions to post in {target_channel.mention}.", delete_after=5)


async def setup(bot):
    await bot.add_cog(Welcome(bot))

