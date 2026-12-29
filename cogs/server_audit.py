"""Administrator-only, read-only export of one Discord server's configuration."""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

MAX_EXPORT_BYTES = 7 * 1024 * 1024


def _id(obj):
    return str(obj.id) if obj is not None else None


def _enum(value):
    return getattr(value, "name", str(value)) if value is not None else None


def _permissions(permissions):
    return {
        "bits": str(permissions.value),
        "enabled": sorted(name for name, enabled in permissions if enabled),
    }


def _role(role):
    return {
        "id": _id(role),
        "name": role.name,
        "position": role.position,
        "color": f"#{role.color.value:06X}",
        "permissions": _permissions(role.permissions),
        "hoisted": role.hoist,
        "mentionable": role.mentionable,
        "managed": role.managed,
        "bot_id": str(role.tags.bot_id) if role.tags and role.tags.bot_id else None,
    }


def _channel(channel, bot_member):
    role_overwrites = []
    member_overwrite_count = 0
    for target, overwrite in channel.overwrites.items():
        if isinstance(target, discord.Role):
            allow, deny = overwrite.pair()
            role_overwrites.append({
                "role_id": _id(target),
                "allow": _permissions(allow),
                "deny": _permissions(deny),
            })
        else:
            # Do not export human member IDs or member-specific permission values.
            member_overwrite_count += 1
    record = {
        "id": _id(channel),
        "name": channel.name,
        "type": _enum(channel.type),
        "category_id": _id(getattr(channel, "category", None)),
        "position": channel.position,
        "permissions_synced": getattr(channel, "permissions_synced", None),
        "role_overwrites": role_overwrites,
        "member_overwrite_count": member_overwrite_count,
        "bot_effective_permissions": (
            _permissions(channel.permissions_for(bot_member)) if bot_member else None
        ),
    }
    for field in ("nsfw", "slowmode_delay", "bitrate", "user_limit"):
        if hasattr(channel, field):
            record[field] = getattr(channel, field)
    return record


async def _automod(guild):
    try:
        rules = await guild.fetch_automod_rules()
    except discord.HTTPException:
        return {"available": False, "note": "Discord did not allow rule retrieval.", "rules": []}
    result = []
    for rule in rules:
        trigger = rule.trigger
        result.append({
            "id": _id(rule),
            "name": rule.name,
            "enabled": rule.enabled,
            "event_type": _enum(rule.event_type),
            "trigger_type": _enum(trigger.type),
            "trigger_counts": {
                "keywords": len(trigger.keyword_filter or []),
                "regex_patterns": len(trigger.regex_patterns or []),
                "allow_list": len(trigger.allow_list or []),
            },
            "mention_limit": trigger.mention_limit,
            "mention_raid_protection": trigger.mention_raid_protection,
            "exempt_role_ids": sorted(str(value) for value in rule.exempt_role_ids),
            "exempt_channel_ids": sorted(str(value) for value in rule.exempt_channel_ids),
            "actions": [{
                "type": _enum(action.type),
                "channel_id": str(action.channel_id) if action.channel_id else None,
                "timeout_seconds": int(action.duration.total_seconds()) if action.duration else None,
            } for action in rule.actions],
        })
    return {"available": True, "rules": result}


async def build_server_audit(guild):
    """Only inspect the supplied guild; do not read messages or change Discord state."""
    roles = sorted(guild.roles, key=lambda role: (role.position, role.id), reverse=True)
    channels = sorted(guild.channels, key=lambda channel: (channel.position, channel.id))
    me = guild.me
    return {
        "schema": "edith.server-audit/1",
        "exported_at_utc": datetime.now(timezone.utc).isoformat(),
        "server": {
            "id": _id(guild),
            "name": guild.name,
            "member_count": guild.member_count,
            "features": sorted(guild.features),
            "verification_level": _enum(guild.verification_level),
            "explicit_content_filter": _enum(guild.explicit_content_filter),
            "default_notifications": _enum(guild.default_notifications),
            "mfa_level": _enum(guild.mfa_level),
            "preferred_locale": _enum(guild.preferred_locale),
            "system_channel_id": _id(guild.system_channel),
            "rules_channel_id": _id(guild.rules_channel),
            "afk_channel_id": _id(guild.afk_channel),
            "afk_timeout_seconds": guild.afk_timeout,
        },
        "roles": [_role(role) for role in roles],
        "channels": [_channel(channel, me) for channel in channels],
        "bots": [{
            "id": _id(member),
            "name": member.name,
            "role_ids": [_id(role) for role in member.roles],
        } for member in guild.members if member.bot],
        "bot_cache_complete": bool(guild.chunked),
        "edith": {
            "bot_id": _id(me),
            "top_role_id": _id(me.top_role) if me else None,
            "guild_permissions": _permissions(me.guild_permissions) if me else None,
        },
        "automod": await _automod(guild),
        "privacy": {
            "excluded": [
                "message content", "message history", "human member lists",
                "member-specific overwrite identities and values", "channel topics",
                "invite links", "webhooks", "tokens", "AutoMod keyword/regex text",
                "AutoMod custom responses",
            ],
            "notes": "Role and channel names, server IDs, permissions and bot identities may still be sensitive. Review before sharing. Bot list is cache-based."
        },
    }


class ServerAudit(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(
        name="serveraudit",
        description="Privately export this server's roles, channels and security configuration.",
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(1, 30, commands.BucketType.guild)
    @app_commands.default_permissions(administrator=True)
    async def serveraudit(self, ctx: commands.Context):
        # Runtime checks are deliberate: Discord command visibility alone is not authorization.
        if not ctx.guild or not getattr(ctx.author, "guild_permissions", None) or not ctx.author.guild_permissions.administrator:
            if ctx.interaction:
                await ctx.send("Server administrators only.", ephemeral=True)
            else:
                await ctx.send("Server administrators only.")
            return

        if ctx.interaction:
            await ctx.defer(ephemeral=True)

        try:
            report = await build_server_audit(ctx.guild)
            payload = json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8")
        except Exception as exc:
            # Do not send tracebacks or internal details into a server.
            print(f"[SERVER AUDIT] Export failed: {type(exc).__name__}")
            await ctx.send("Could not generate the audit. Please try again.", ephemeral=bool(ctx.interaction))
            return
        if len(payload) > MAX_EXPORT_BYTES:
            await ctx.send("Audit export exceeds the safe attachment size.", ephemeral=bool(ctx.interaction))
            return

        file = discord.File(io.BytesIO(payload), filename=f"edith-server-audit-{ctx.guild.id}.json")
        caption = "Read-only server audit. Review the JSON before sharing it; role/channel names and permissions are included."
        try:
            if ctx.interaction:
                await ctx.send(caption, file=file, ephemeral=True)
            else:
                # Never fall back to uploading configuration in a server channel.
                try:
                    await ctx.author.send(caption, file=file)
                except discord.HTTPException:
                    await ctx.send("I couldn't deliver the private export. Enable DMs or use /serveraudit instead.")
                    return
                await ctx.send("Audit sent privately to your DMs.")
        finally:
            file.close()


async def setup(bot):
    await bot.add_cog(ServerAudit(bot))
