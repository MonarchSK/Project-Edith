"""Fail-closed guild-local authorization and safe role assignment."""
import discord

STAFF_TIERS = {"Trial Mod": 1, "Moderator": 2, "Head Moderator": 3,
               "Authority": 4, "Admin": 5, "Director": 5}
ACTION_TIERS = {"warn": 1, "purge": 1, "warnings": 1, "timeout": 2,
                "kick": 3, "ban": 4, "ticket_claim": 1, "ticket_close": 2,
                "broadcast": 4, "revive": 3, "private_vc_staff": 4,
                "giveaway_manage": 3, "giveaway_reroll": 4, "competition_manage": 3, "configure": 5}
NATIVE_PERMISSIONS = {
    "warn": ("manage_messages","moderate_members"), "warnings": ("manage_messages","moderate_members"),
    "purge": ("manage_messages",), "timeout": ("moderate_members",),
    "kick": ("kick_members",), "ban": ("ban_members",),
    "ticket_claim": ("manage_messages","manage_channels"),
    "ticket_close": ("manage_channels",), "broadcast": ("manage_guild","manage_messages"),
    "revive": ("manage_messages","moderate_members"), "private_vc_staff": ("manage_channels",),
    "giveaway_manage": ("manage_messages",), "giveaway_reroll": ("manage_messages",),
    "competition_manage": ("manage_messages",), "configure": ("administrator",)
}


async def staff_map(bot,guild):
    return await bot.guild_settings.get(guild.id,"staff_roles",None)


async def allowed(bot,member,action,channel=None):
    if not isinstance(member,discord.Member) or member.bot or action not in ACTION_TIERS:
        return False
    guild=member.guild
    if channel is not None and channel.guild.id!=guild.id:
        return False
    if member.guild_permissions.administrator:
        return True
    if action=="configure":
        return False
    mapping=await staff_map(bot,guild)
    if mapping is None and action in ("giveaway_manage", "giveaway_reroll", "competition_manage"):
        return False
    if mapping is not None:
        rank=max((mapping.get(str(role.id),0) for role in member.roles),default=0)
        if rank<ACTION_TIERS[action]:
            return False
    # Role IDs narrow authority; they never grant missing native Discord permissions.
    perms=channel.permissions_for(member) if channel is not None and action=="purge" else member.guild_permissions
    return any(getattr(perms,p,False) for p in NATIVE_PERMISSIONS[action])


def can_target(actor,target):
    if not isinstance(actor,discord.Member) or not isinstance(target,discord.Member):
        return False,"A current server member is required."
    if actor.guild.id!=target.guild.id:
        return False,"Target is not in this server."
    guild=actor.guild
    if target.id in (actor.id,guild.owner_id) or target.bot:
        return False,"Cannot target yourself, the server owner or a bot."
    if target.guild_permissions.administrator:
        return False,"Administrators are protected from bot moderation."
    if actor.id!=guild.owner_id and target.top_role>=actor.top_role:
        return False,"Target has an equal or higher staff role."
    if not guild.me or target.top_role>=guild.me.top_role:
        return False,"Target is above EDITH's role."
    return True,"OK"


def manageable_role(role,guild):
    return bool(role and role.guild.id==guild.id and not role.is_default() and not role.managed
                and guild.me and guild.me.guild_permissions.manage_roles and role<guild.me.top_role)


NOTIFICATION_PERMS={"read_messages","read_message_history","send_messages","add_reactions"}


def safe_self_role(role,guild,notification=False,allowed_channel_ids=()):
    if not manageable_role(role,guild):
        return False
    permitted=NOTIFICATION_PERMS if notification else set()
    # Compare bitmasks, not only known names: unknown permission bits also fail closed.
    mask=discord.Permissions(**{name: True for name in permitted}).value
    if role.permissions.value & ~mask:
        return False
    for channel in guild.channels:
        allow,_=channel.overwrites_for(role).pair()
        allowed_mask=mask if notification and channel.id in allowed_channel_ids else 0
        if allow.value & ~allowed_mask:
            return False
    return True


def unique_named_role(guild,name):
    matches=[role for role in guild.roles if role.name.casefold()==name.casefold()]
    return matches[0] if len(matches)==1 else None


async def selected_role(bot,guild,key,default_name):
    """Explicit IDs win. No ambiguous-name resolution or recreation of a deleted configured role."""
    role_id=await bot.guild_settings.get(guild.id,key)
    if role_id is not None:
        return guild.get_role(role_id)
    return unique_named_role(guild,default_name)


async def private_security_log(bot,guild,action,detail=""):
    from core.routing import configured_channel, private_log_channel
    channel=await configured_channel(bot,guild,"audit")
    if not channel:
        channel=next((c for c in guild.text_channels if c.name in ("audit-logs","mod-logs")
                      and private_log_channel(c,guild)),None)
    if channel:
        try:
            await channel.send(embed=discord.Embed(title=action,description=detail[:3000],
                color=discord.Color.orange()),allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass
