"""Atomic, guild-local bookkeeping for authenticated DISBOARD confirmations."""
from contextlib import closing
from dataclasses import dataclass
import sqlite3


BUMP_REWARD_XP = 200
BUMP_COOLDOWN_SECONDS = 7200
MAX_LEVEL = 50


@dataclass(frozen=True)
class BumpResult:
    streak: int
    total: int
    best: int
    xp: int
    old_level: int
    level: int


def init_bump_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS disboard_bump_events (
        guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
        interaction_id INTEGER, bumper_id INTEGER NOT NULL, timestamp INTEGER NOT NULL,
        xp_awarded INTEGER NOT NULL, streak INTEGER NOT NULL,
        PRIMARY KEY(guild_id,message_id), UNIQUE(guild_id,interaction_id))""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_disboard_bump_guild_time
        ON disboard_bump_events(guild_id,timestamp DESC)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS disboard_bumper_stats (
        guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, total INTEGER NOT NULL,
        best_streak INTEGER NOT NULL, PRIMARY KEY(guild_id,user_id))""")


def xp_for_level(level):
    return 5 * level ** 2 + 50 * level + 100


def record_verified_bump(path, *, guild_id, message_id, interaction_id, timestamp,
                         channel_id, bumper_id, display_name, reward=BUMP_REWARD_XP):
    """Commit event, cooldown, streak, and actual XP together, or none of them."""
    with closing(sqlite3.connect(path, timeout=30)) as conn:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            duplicate = conn.execute("""SELECT 1 FROM disboard_bump_events
                WHERE guild_id=? AND (message_id=? OR interaction_id=?)""",
                (guild_id,message_id,interaction_id)).fetchone()
            if duplicate:
                return None
            previous = conn.execute("""SELECT bumper_id,timestamp,streak
                FROM disboard_bump_events WHERE guild_id=? ORDER BY timestamp DESC LIMIT 1""",
                (guild_id,)).fetchone()
            # A second confirmation of the same bump may have a different message ID.
            # Real successful DISBOARD bumps cannot occur seconds apart.
            if previous and timestamp < previous[1]+60:
                return None
            streak = 0
            total = best = awarded = old_level = level = 0
            if bumper_id:
                streak = previous[2]+1 if previous and previous[0]==bumper_id else 1
                conn.execute("""INSERT INTO disboard_bumper_stats VALUES(?,?,1,?)
                    ON CONFLICT(guild_id,user_id) DO UPDATE SET
                    total=total+1,best_streak=max(best_streak,excluded.best_streak)""",
                    (guild_id,bumper_id,streak))
                total,best=conn.execute("""SELECT total,best_streak FROM disboard_bumper_stats
                    WHERE guild_id=? AND user_id=?""",(guild_id,bumper_id)).fetchone()
                conn.execute("""INSERT OR IGNORE INTO levels
                    (guild_id,user_id,user_name,xp,level,messages_count,voice_minutes)
                    VALUES(?,?,?,0,1,0,0)""",(guild_id,bumper_id,display_name))
                xp,level=conn.execute("SELECT xp,level FROM levels WHERE guild_id=? AND user_id=?",
                    (guild_id,bumper_id)).fetchone()
                old_level=level
                if level<MAX_LEVEL:
                    awarded=reward
                    xp+=awarded
                    while level<MAX_LEVEL and xp>=xp_for_level(level):
                        xp-=xp_for_level(level)
                        level+=1
                    if level==MAX_LEVEL:
                        xp=xp_for_level(MAX_LEVEL)
                    conn.execute("""UPDATE levels SET xp=?,level=?,user_name=?
                        WHERE guild_id=? AND user_id=?""",(xp,level,display_name,guild_id,bumper_id))
            conn.execute("INSERT INTO disboard_bump_events VALUES(?,?,?,?,?,?,?)",
                (guild_id,message_id,interaction_id,bumper_id,timestamp,awarded,streak))
            conn.execute("""INSERT INTO bump_status
                (guild_id,last_bump_timestamp,last_bumper_id,reminder_sent,last_channel_id,pre_reminder_sent)
                VALUES(?,?,?,0,?,0) ON CONFLICT(guild_id) DO UPDATE SET
                last_bump_timestamp=excluded.last_bump_timestamp,last_bumper_id=excluded.last_bumper_id,
                last_channel_id=excluded.last_channel_id,reminder_sent=0,pre_reminder_sent=0""",
                (guild_id,timestamp,bumper_id,channel_id))
            return BumpResult(streak,total,best,awarded,old_level,level)
