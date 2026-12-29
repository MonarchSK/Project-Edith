"""Guild-administrator configuration; the global backup vault is never exposed."""
import re
import discord
from discord.ext import commands
import config
from core.routing import CHANNEL_FIELDS, configured_channel, guild_prefixes


class ServerSettings(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="serverconfig", description="View or change EDITH settings for this server.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def serverconfig(self, ctx, field: str = "", value: str = ""):
        if not ctx.guild or not ctx.author.guild_permissions.administrator:
            await ctx.send("Server administrators only.", ephemeral=True)
            return
        guild = ctx.guild
        field = field.lower().strip()
        value = value.strip()
        if not field:
            lines = ["**Server settings**", "Prefixes: " + ", ".join(await guild_prefixes(self.bot,guild))]
            for key in CHANNEL_FIELDS:
                channel = await configured_channel(self.bot,guild,key)
                lines.append(f"{key}: {channel.mention if channel else 'Not configured'}")
            lines.append("Usage: serverconfig <field> <channel mention or ID>; prefix <value>; reset with off.")
            await ctx.send("\n".join(lines), allowed_mentions=discord.AllowedMentions.none(), ephemeral=True)
            return
        if field == "prefix":
            if value.lower() == "off":
                await self.bot.guild_settings.delete(guild.id,field)
            elif not value or len(value)>8 or any(c.isspace() or c in "`@<>" for c in value):
                await ctx.send("Enter a prefix of 1–8 non-space characters, or off.",ephemeral=True)
                return
            else:
                await self.bot.guild_settings.set(guild.id,field,value)
        elif field in CHANNEL_FIELDS:
            if value.lower()=="off":
                await self.bot.guild_settings.set(guild.id,field,0)
            else:
                match = re.fullmatch(r"(?:<#(\d+)>|(\d+))",value)
                if not match:
                    await ctx.send("Provide a channel mention or ID from this server.",ephemeral=True)
                    return
                channel_id=int(match.group(1) or match.group(2))
                channel=guild.get_channel(channel_id)
                expected=discord.CategoryChannel if field=="ticket_category" else discord.TextChannel
                if channel_id==config.BACKUP_CHANNEL_ID or not isinstance(channel,expected) or channel.guild.id!=guild.id:
                    await ctx.send("That channel cannot be used for this setting in this server.",ephemeral=True)
                    return
                if field in ("errors","audit","ticket_logs") and channel.permissions_for(guild.default_role).view_channel:
                    await ctx.send("Choose a private channel that ordinary members cannot see.",ephemeral=True)
                    return
                await self.bot.guild_settings.set(guild.id,field,channel_id)
        else:
            await ctx.send("Unknown field. Run serverconfig without arguments for available settings.",ephemeral=True)
            return
        await ctx.send(f"Updated {field} for this server.",ephemeral=True)


async def setup(bot):
    await bot.add_cog(ServerSettings(bot))
