"""Role hub catalog and fail-closed permission policy shared by self-service panels."""
import discord
import asyncio
from collections import defaultdict
import config
from core.routing import dedicated_backup_guild, configured_channel
from core.progression import MILESTONE_ROLES
from core.security import STAFF_TIERS, manageable_role

NEON = 0x22CFE8
HOBBIES = ("Gaming", "Music", "Poetry", "Singing", "Travel", "Movies", "Art", "Technology")
ALERTS = ("Gaming", "Movies", "Music", "Poetry", "Events", "Voice")
PRONOUNS = ("He/Him", "She/Her", "They/Them")
GROUPS = {"color": "Colors", "hobbies": "Interests", "alerts": "Alerts", "profile": "Pronouns"}

def extra_role_specs():
    return {name: 0 for name in (
        *(f"Interest · {label}" for label in HOBBIES),
        *(f"Alerts · {label}" for label in ALERTS),
        *(f"Pronouns · {label}" for label in PRONOUNS),
    )}

def catalog(group,guild):
    if group=="color":
        return {name:(name,data[0]) for name,data in config.COLOR_PALETTE.items()}
    if group=="hobbies":
        return {name:(f"Interest · {name}",0) for name in HOBBIES}
    if group=="alerts":
        values={name:(f"Alerts · {name}",0) for name in ALERTS}
        values["Chat Revive"]=("Chat Revive" if guild.id==config.LEGACY_GUILD_ID else config.REVIVE_ROLE_NAME,0)
        values["Level Alerts"]=(config.LEVEL_UP_PING_ROLE_NAME,0)
        return values
    if group=="profile":
        return {name:(f"Pronouns · {name}",0) for name in PRONOUNS}
    return {}

def protected_role_names():
    return {name.casefold() for name in (*STAFF_TIERS, config.MEMBER_ROLE_NAME,
        config.DIRECTOR_ROLE_NAME, config.BUMP_PING_ROLE_NAME, "Bump Pings", "Administrator",
        "Moderator", "Staff", "Owner", "Server Booster")}

async def safe_public_role(bot,guild,role,*,allow_revive=False,allowed_view_channel_id=None):
    if dedicated_backup_guild(guild.id) or not manageable_role(role,guild):
        return False
    if role.name.casefold() in protected_role_names() or role.tags is not None or role.permissions.value:
        return False
    staff=await bot.guild_settings.get(guild.id,"staff_roles",{})
    if str(role.id) in (staff or {}) or role.id==await bot.guild_settings.get(guild.id,"bump_role"):
        return False
    if role.id in (await bot.guild_settings.get(guild.id,"automod_exempt_roles",[]) or []):
        return False
    revive=await bot.guild_settings.get(guild.id,"revive_role")
    if not allow_revive and (role.id==revive or role.name.casefold() in ("chat revive",config.REVIVE_ROLE_NAME.casefold())):
        return False
    # A high cosmetic role would prevent lower staff from moderating the holder.
    staff_names={name.casefold() for name in (*STAFF_TIERS,config.DIRECTOR_ROLE_NAME)}
    for other in guild.roles:
        if other.id==role.id:
            continue
        if not other.is_default() and (not other.managed or str(other.id) in (staff or {}) or other.name.casefold() in staff_names):
            if any(getattr(other.permissions,p,False) for p in ("administrator","manage_roles","manage_guild","manage_messages","moderate_members","kick_members","ban_members")) and not role<other:
                return False
    # Both allows AND denies matter: removing a deny may unexpectedly grant access.
    for channel in guild.channels:
        allow,deny=channel.overwrites_for(role).pair()
        allowed = (discord.Permissions(view_channel=True).value
                   if allowed_view_channel_id and channel.id==allowed_view_channel_id else 0)
        if deny.value or allow.value & ~allowed:
            return False
    return True

async def safe_milestone_role(bot,guild,role):
    """Only the owner-approved Cadet giveaway view is exempt from the cosmetic-only rule."""
    allowed_channel_id=None
    if config.LEGACY_GUILD_ID and guild.id==config.LEGACY_GUILD_ID and role.name==MILESTONE_ROLES[5][0]:
        grant=await bot.guild_settings.get(guild.id,"cadet_giveaway_view",{})
        if isinstance(grant,dict) and grant.get("role_id")==role.id:
            channel=await configured_channel(bot,guild,"giveaways")
            if channel and channel.id==grant.get("channel_id"):
                allowed_channel_id=channel.id
    return await safe_public_role(bot,guild,role,allowed_view_channel_id=allowed_channel_id)

def role_locks(bot):
    if not hasattr(bot,"edith_role_locks"):
        bot.edith_role_locks=defaultdict(asyncio.Lock)
    return bot.edith_role_locks
