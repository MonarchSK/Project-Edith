"""Resolve settings exclusively within the initiating guild."""
import config
import discord

CHANNEL_FIELDS = {
    "commands": "COMMANDS_CHANNEL_ID",
    "errors": "BOT_ERRORS_CHANNEL_ID",
    "audit": "AUDIT_LOGS_CHANNEL_ID",
    "announcements": "ANNOUNCEMENT_CHANNEL_ID",
    "confessions": "CONFESSION_CHANNEL_ID",
    "ticket_logs": "TICKET_LOGS_CHANNEL_ID",
    "welcome": "WELCOME_CHANNEL_ID",
    "ticket_category": "TICKET_CATEGORY_ID",
    "bump": "BUMP_CHANNEL_ID",
    "ai": "AI_CHANNEL_ID",
    "giveaways": "GIVEAWAY_CHANNEL_ID",
}


def dedicated_backup_guild(guild_id):
    """A separate operator vault is not a community; the original guild may share it."""
    return bool(config.OPERATOR_BACKUP_GUILD_ID
                and guild_id == config.OPERATOR_BACKUP_GUILD_ID
                and guild_id != config.LEGACY_GUILD_ID)


def is_backup_channel(channel):
    """Protect the configured backup text channel and its threads."""
    return bool(config.BACKUP_CHANNEL_ID and channel is not None
                and (channel.id == config.BACKUP_CHANNEL_ID
                     or getattr(channel, "parent_id", None) == config.BACKUP_CHANNEL_ID))


async def configured_channel(bot, guild, field):
    if guild is None:
        return None
    stored = await bot.guild_settings.get(guild.id, field) if bot.guild_settings else None
    # Legacy environment IDs are accepted only if present in this guild's own cache.
    channel_id = stored if stored is not None else getattr(config, CHANNEL_FIELDS[field], 0)
    channel = guild.get_channel(channel_id) if channel_id and channel_id != config.BACKUP_CHANNEL_ID else None
    expected = discord.CategoryChannel if field == "ticket_category" else discord.TextChannel
    if not isinstance(channel, expected) or channel.guild.id != guild.id:
        return None
    if field in ("errors","audit","ticket_logs") and channel.permissions_for(guild.default_role).view_channel:
        return None
    return channel


async def guild_prefixes(bot, guild):
    custom = await bot.guild_settings.get(guild.id, "prefix") if guild and bot.guild_settings else None
    return tuple(dict.fromkeys((custom, *config.COMMAND_PREFIXES))) if custom else config.COMMAND_PREFIXES


async def is_command_message(bot, message):
    prefixes = await guild_prefixes(bot, message.guild)
    return message.content.startswith((*prefixes, "!", "/")) or bool(
        bot.user and message.content.startswith((f"<@{bot.user.id}>", f"<@!{bot.user.id}>"))
    )


async def resolve_prefix(bot, message):
    from discord.ext import commands
    return commands.when_mentioned_or(*(await guild_prefixes(bot, message.guild)))(bot, message)


def private_log_channel(channel, guild):
    return (isinstance(channel,discord.TextChannel) and channel.guild.id==guild.id
            and channel.id != config.BACKUP_CHANNEL_ID
            and not channel.permissions_for(guild.default_role).view_channel)
