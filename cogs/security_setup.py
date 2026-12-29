"""Configure the audited staff layout without editing roles or channels."""
import re
import unicodedata
import discord
from discord.ext import commands
from core.security import STAFF_TIERS,unique_named_role
from core.routing import private_log_channel
import config

# Names are generic mappings from the requested community layout. No private IDs in code.
CHANNEL_NAMES={"commands":"bot-commands","errors":"bot-errors","audit":"audit-logs",
    "announcements":"announcements","confessions":"confession","welcome":"welcome",
    "ticket_category":"TICKETS & DISPATCH","ticket_logs":"audit-logs",
    "bump":"bump","ai":"chat-ai","giveaways":"giveaways"}


def channel_match(guild,key,name):
    # Strip decorative emoji/separators from channel names, but require full exact slug.
    def normalized(value):
        return re.sub(r"[^\w-]+","",unicodedata.normalize("NFKC",value).casefold())
    n=normalized(name)
    kind=discord.CategoryChannel if key=="ticket_category" else discord.TextChannel
    found=[c for c in guild.channels if isinstance(c,kind) and normalized(c.name)==n
           and c.guild.id==guild.id and c.id!=config.BACKUP_CHANNEL_ID]
    if len(found)!=1:
        return None
    c=found[0]
    if key in ("errors","audit","ticket_logs") and not private_log_channel(c,guild):
        return None
    return c


class SecuritySetup(commands.Cog):
    def __init__(self,bot):
        self.bot=bot

    @commands.hybrid_command(name="securitysetup",description="Apply existing staff role IDs and safe channel mappings.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def securitysetup(self,ctx):
        if not ctx.guild or not ctx.author.guild_permissions.administrator:
            await ctx.send("Administrators only.",ephemeral=True)
            return
        guild=ctx.guild
        mapping={}
        missing=[]
        for name,tier in STAFF_TIERS.items():
            role=unique_named_role(guild,name)
            if not role or role.managed or role.is_default():
                missing.append(name)
            else:
                mapping[str(role.id)]=tier
        if missing:
            await ctx.send("No settings changed. Missing or ambiguous roles: "+", ".join(missing)+
                ". Use securityrole to configure individual role IDs.",ephemeral=True)
            return
        # One statement for profile fields: preserve settings that cannot be validated.
        settings={"staff_roles":mapping,"automod_mode":"monitor","anti_raid":True}
        for key,name in CHANNEL_NAMES.items():
            channel=channel_match(guild,key,name)
            if channel:
                settings[key]=channel.id
        revive=unique_named_role(guild,"Chat Revive")
        if revive:
            settings["revive_role"]=revive.id
        bump=unique_named_role(guild,"Bump Pings")
        # Store the existing reminder target; no self-service role assignment is provided.
        if bump:
            settings["bump_role"]=bump.id
        await self.bot.guild_settings.set_many(guild.id,settings)
        await ctx.send("Profile saved for this server. Existing roles/channels were not edited. "
            "AutoMod starts in monitor mode. Bump Pings is staff-managed; review its Discord permissions. "
            "Run /securityrole to adjust mappings.",ephemeral=True)

    @commands.hybrid_command(name="securityrole",description="Configure a staff role and its EDITH access tier.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def securityrole(self,ctx,role: discord.Role,tier:int):
        if not ctx.guild or not ctx.author.guild_permissions.administrator or role.guild.id!=ctx.guild.id:
            return await ctx.send("Administrators only.",ephemeral=True)
        if not 0<=tier<=5 or role.is_default() or role.managed:
            return await ctx.send("Choose a normal role and tier 0–5 (0 removes).",ephemeral=True)
        mapping=await self.bot.guild_settings.get(ctx.guild.id,"staff_roles",{})
        if tier:
            mapping[str(role.id)]=tier
        else:
            mapping.pop(str(role.id),None)
        await self.bot.guild_settings.set(ctx.guild.id,"staff_roles",mapping)
        await ctx.send("Server role policy saved. Native Discord permissions are still required.",ephemeral=True)

    @commands.hybrid_command(name="securitypingrole",description="Choose the existing role used by bump or revive notifications.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def securitypingrole(self,ctx,kind:str,role:discord.Role):
        if not ctx.guild or not ctx.author.guild_permissions.administrator or role.guild.id!=ctx.guild.id:
            return await ctx.send("Administrators only.",ephemeral=True)
        kind=kind.lower()
        if kind not in ("bump","revive") or role.is_default() or role.managed:
            return await ctx.send("Choose bump or revive and a normal role.",ephemeral=True)
        await self.bot.guild_settings.set(ctx.guild.id,kind+"_role",role.id)
        await ctx.send("Role selection saved. Bump Pings has no member self-service; unsafe revive roles cannot be self-assigned.",ephemeral=True)


async def setup(bot):
    await bot.add_cog(SecuritySetup(bot))
