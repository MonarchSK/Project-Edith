"""Guild-scoped onboarding records and safe membership-role validation."""
from contextlib import closing
from datetime import datetime
import re
import sqlite3
import time

import discord
from core.security import manageable_role
from core.routing import is_backup_channel

RULES_VERSION = "1"
RULES = (
    "1. Respect other members. No harassment, discrimination or threats.\n"
    "2. Keep conversations appropriate and use the relevant channels.\n"
    "3. No unsolicited advertising, spam, scams or malicious links.\n"
    "4. Follow Discord's Terms and Community Guidelines and the server staff's rules.\n"
    "5. Do not share passwords, private information or someone else's personal data."
)

# Ordinary community access only; elevated, financial, moderation and management
# permissions are deliberately not permitted, including unknown future flags.
MEMBER_PERMISSIONS = {
    "view_channel", "send_messages", "read_message_history", "add_reactions",
    "embed_links", "attach_files", "use_external_emojis", "use_external_stickers",
    "use_application_commands", "change_nickname", "connect", "speak", "stream",
    "use_voice_activation", "request_to_speak", "send_messages_in_threads",
    "create_public_threads", "create_private_threads", "use_embedded_activities",
    "use_soundboard", "use_external_sounds", "send_voice_messages", "send_polls",
    "use_external_apps",
}


def init_onboarding_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS onboarding_profiles (
        guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        joined_at TEXT NOT NULL, rules_version TEXT NOT NULL,
        accepted_at INTEGER NOT NULL, preferred_name TEXT NOT NULL,
        join_reason TEXT NOT NULL,
        PRIMARY KEY(guild_id,user_id)
    )""")


def parse_registration(name, birthday, reason):
    name, birthday, reason = name.strip(), birthday.strip(), reason.strip()
    if not 1 <= len(name) <= 32 or any(ord(c) < 32 for c in name):
        raise ValueError("Enter a preferred name of 1–32 characters.")
    if not 1 <= len(reason) <= 300:
        raise ValueError("Enter a short joining reason of 1–300 characters.")
    if not birthday:
        raise ValueError("Birthday is required. Enter your birthday as DD/MM.")
    if not re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}", birthday):
        raise ValueError("Birthday must use DD/MM (no birth year).")
    day, month = map(int, birthday.split("/"))
    validate_birthday((day, month))
    return name, (day, month), reason


def validate_birthday(birthday):
    if not birthday:
        raise ValueError("Birthday is required. Enter your birthday as DD/MM.")
    try:
        day, month = birthday
        datetime(2000, month, day)  # leap year, accepts 29 February
    except (TypeError, ValueError, OverflowError):
        raise ValueError("That birthday is not a valid calendar date.") from None


def membership_key(member):
    return member.joined_at.isoformat() if member.joined_at else None


def profile_for(path, guild_id, user_id):
    with closing(sqlite3.connect(path, timeout=30)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM onboarding_profiles WHERE guild_id=? AND user_id=?",
                           (guild_id,user_id)).fetchone()
        return dict(row) if row else None


def register(path, guild_id, user_id, joined_at, name, birthday, reason):
    """Atomically record consent and required birthday without replacing an existing birthday."""
    if not joined_at:
        raise ValueError("Could not verify your current server membership.")
    validate_birthday(birthday)
    with closing(sqlite3.connect(path, timeout=30)) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute("SELECT joined_at,rules_version FROM onboarding_profiles WHERE guild_id=? AND user_id=?",
                               (guild_id,user_id)).fetchone()
            if old == (joined_at,RULES_VERSION):
                return False, False
            conn.execute("""INSERT INTO onboarding_profiles
                (guild_id,user_id,joined_at,rules_version,accepted_at,preferred_name,join_reason)
                VALUES (?,?,?,?,?,?,?)
                ON CONFLICT(guild_id,user_id) DO UPDATE SET
                joined_at=excluded.joined_at,rules_version=excluded.rules_version,
                accepted_at=excluded.accepted_at,preferred_name=excluded.preferred_name,
                join_reason=excluded.join_reason""",
                (guild_id,user_id,joined_at,RULES_VERSION,int(time.time()),name,reason))
            day, month = birthday
            result = conn.execute("""INSERT INTO birthdays(guild_id,user_id,user_name,day,month)
                VALUES(?,?,?,?,?) ON CONFLICT(guild_id,user_id) DO NOTHING""",
                (guild_id,user_id,name,day,month))
            return True, result.rowcount == 1


def accepted_for(profile, member):
    return bool(profile and membership_key(member)
                and profile["joined_at"] == membership_key(member)
                and profile["rules_version"] == RULES_VERSION)


def safe_member_role(role, guild, staff_roles=None):
    if not manageable_role(role, guild):
        return False
    if str(role.id) in (staff_roles or {}):
        return False
    mask = discord.Permissions(**{
        key: True for key in MEMBER_PERMISSIONS if key in discord.Permissions.VALID_FLAGS
    }).value
    if role.permissions.value & ~mask:
        return False
    for channel in guild.channels:
        allow, _ = channel.overwrites_for(role).pair()
        if allow.value & ~mask or (is_backup_channel(channel) and allow.value):
            return False
    return True
