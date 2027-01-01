"""Server-scoped activity aggregates. Existing cumulative progression is never backfilled."""
from datetime import datetime, timedelta, timezone

from core.progression import MAX_LEVEL, advance_level, xp_for_level

RETENTION_DAYS = 35


def utc_day(now=None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()


def init_activity_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS activity_tracking (
        id INTEGER PRIMARY KEY CHECK(id=1), started TEXT NOT NULL)""")
    conn.execute("INSERT OR IGNORE INTO activity_tracking VALUES(1,?)",
                 (datetime.now(timezone.utc).isoformat(timespec="seconds"),))
    conn.execute("""CREATE TABLE IF NOT EXISTS activity_days (
        guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, day TEXT NOT NULL,
        channel_id INTEGER NOT NULL, messages INTEGER NOT NULL DEFAULT 0,
        voice_minutes INTEGER NOT NULL DEFAULT 0, message_xp INTEGER NOT NULL DEFAULT 0,
        voice_xp INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(guild_id,user_id,day,channel_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_activity_week ON activity_days(guild_id,day,user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_activity_retention ON activity_days(day)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_levels_message_rank ON levels(guild_id,messages_count,user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_levels_voice_rank ON levels(guild_id,voice_minutes,user_id)")
    conn.execute("""CREATE TABLE IF NOT EXISTS activity_totals (
        guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        message_xp INTEGER NOT NULL DEFAULT 0, voice_xp INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,user_id))""")
    # A single UPSERT updates all three counters atomically. Pruning daily rows
    # does not affect lifetime counters or existing progression.
    for event in ("INSERT", "UPDATE"):
        def delta(col):
            return f"NEW.{col}" if event == "INSERT" else f"NEW.{col}-OLD.{col}"
        conn.execute(f"""CREATE TRIGGER IF NOT EXISTS activity_{event.lower()}_totals
            AFTER {event} ON activity_days BEGIN
            UPDATE levels SET messages_count=COALESCE(messages_count,0)+({delta('messages')}),
                voice_minutes=COALESCE(voice_minutes,0)+({delta('voice_minutes')})
                WHERE guild_id=NEW.guild_id AND user_id=NEW.user_id;
            INSERT INTO activity_totals(guild_id,user_id,message_xp,voice_xp)
                VALUES(NEW.guild_id,NEW.user_id,{delta('message_xp')},{delta('voice_xp')})
                ON CONFLICT(guild_id,user_id) DO UPDATE SET
                message_xp=message_xp+excluded.message_xp,voice_xp=voice_xp+excluded.voice_xp;
            END""")


async def record_activity(db, guild_id, user_id, username, channel_id, kind, xp, *, day=None):
    if kind not in ("message", "voice") or xp < 0:
        raise ValueError("Invalid activity")
    day = day or utc_day()
    await db.execute("""INSERT INTO levels
        (guild_id,user_id,user_name,xp,level,messages_count,voice_minutes)
        VALUES(?,?,?,0,1,0,0) ON CONFLICT(guild_id,user_id) DO UPDATE SET user_name=excluded.user_name""", (guild_id,user_id,username))
    msg, voice = int(kind == "message"), int(kind == "voice")
    await db.execute("""INSERT INTO activity_days
        (guild_id,user_id,day,channel_id,messages,voice_minutes,message_xp,voice_xp)
        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(guild_id,user_id,day,channel_id) DO UPDATE SET
        messages=messages+excluded.messages,voice_minutes=voice_minutes+excluded.voice_minutes,
        message_xp=message_xp+excluded.message_xp,voice_xp=voice_xp+excluded.voice_xp""",
        (guild_id,user_id,day.isoformat(),channel_id,msg,voice,xp*msg,xp*voice))
    await db.commit()


async def prune_activity(db, *, day=None):
    cutoff = (day or utc_day()) - timedelta(days=RETENTION_DAYS-1)
    await db.execute("DELETE FROM activity_days WHERE day<?", (cutoff.isoformat(),))
    await db.commit()


async def tracking_since(db):
    async with db.execute("SELECT started FROM activity_tracking WHERE id=1") as c:
        return datetime.fromisoformat((await c.fetchone())[0]).date()


def track_level(total_xp):
    level, xp = advance_level(1,0,max(0,total_xp))
    needed = xp_for_level(level)
    return dict(level=level,xp=xp,needed=needed,total_xp=total_xp,
                progress=1.0 if level == MAX_LEVEL else xp/needed)


async def member_activity(db, guild_id, user_id, *, today=None):
    today = today or utc_day()
    start = today-timedelta(days=13)
    tracked = await tracking_since(db)
    async with db.execute("""SELECT day,SUM(messages),SUM(voice_minutes)
        FROM activity_days WHERE guild_id=? AND user_id=? AND day BETWEEN ? AND ?
        GROUP BY day""", (guild_id,user_id,start.isoformat(),today.isoformat())) as c:
        rows = {r[0]:(r[1],r[2]) for r in await c.fetchall()}
    days = [start+timedelta(days=i) for i in range(14)]
    trend = [(d.isoformat(), *(rows.get(d.isoformat(),(0,0)) if d>=tracked else (None,None))) for d in days]
    periods = {}
    for n in (1,7,14):
        window=trend[-n:]
        periods[n]=tuple(sum(r[i] or 0 for r in window) for i in (1,2))
    async with db.execute("""SELECT message_xp,voice_xp FROM activity_totals
        WHERE guild_id=? AND user_id=?""", (guild_id,user_id)) as c:
        totals=await c.fetchone() or (0,0)
    # Lifetime ranks use the existing counters; source XP levels are independent
    # new activity tracks, not the combined milestone level.
    async with db.execute("""SELECT
        1+(SELECT COUNT(*) FROM levels a WHERE a.guild_id=t.guild_id AND
          (COALESCE(a.messages_count,0)>COALESCE(t.messages_count,0) OR
          (COALESCE(a.messages_count,0)=COALESCE(t.messages_count,0) AND a.user_id<t.user_id))),
        1+(SELECT COUNT(*) FROM levels a WHERE a.guild_id=t.guild_id AND
          (COALESCE(a.voice_minutes,0)>COALESCE(t.voice_minutes,0) OR
          (COALESCE(a.voice_minutes,0)=COALESCE(t.voice_minutes,0) AND a.user_id<t.user_id)))
        FROM levels t WHERE t.guild_id=? AND t.user_id=?""", (guild_id,user_id)) as c:
        ranks=await c.fetchone() or (1,1)
    async with db.execute("""SELECT channel_id,SUM(messages),SUM(voice_minutes) FROM activity_days
        WHERE guild_id=? AND user_id=? AND day BETWEEN ? AND ?
        GROUP BY channel_id""", (guild_id,user_id,start.isoformat(),today.isoformat())) as c:
        channels=await c.fetchall()
    return dict(tracked_since=tracked.isoformat(),trend=trend,periods=periods,
                message_track=track_level(totals[0]),voice_track=track_level(totals[1]),
                message_rank=ranks[0],voice_rank=ranks[1],channels=channels)


async def weekly_activity(db, guild_id, *, end=None):
    end=end or utc_day()
    start=end-timedelta(days=6)
    tracked=await tracking_since(db)
    async with db.execute("""SELECT a.user_id,COALESCE(l.user_name,''),SUM(a.messages),SUM(a.voice_minutes)
        FROM activity_days a LEFT JOIN levels l ON l.guild_id=a.guild_id AND l.user_id=a.user_id
        WHERE a.guild_id=? AND a.day BETWEEN ? AND ?
        GROUP BY a.user_id,l.user_name""", (guild_id,start.isoformat(),end.isoformat())) as c:
        rows=await c.fetchall()
    async with db.execute("""SELECT day,SUM(messages),SUM(voice_minutes) FROM activity_days
        WHERE guild_id=? AND day BETWEEN ? AND ? GROUP BY day""",
        (guild_id,start.isoformat(),end.isoformat())) as c:
        days={r[0]:(r[1],r[2]) for r in await c.fetchall()}
    async with db.execute("""SELECT channel_id,SUM(messages),SUM(voice_minutes) FROM activity_days
        WHERE guild_id=? AND day BETWEEN ? AND ? GROUP BY channel_id""",
        (guild_id,start.isoformat(),end.isoformat())) as c:
        channels=await c.fetchall()
    return dict(start=start.isoformat(),end=end.isoformat(),tracked_since=tracked.isoformat(),channels=channels,
                active=len(rows),messages=sum(r[2] for r in rows),voice_minutes=sum(r[3] for r in rows),
                chat_top=sorted((r for r in rows if r[2]),key=lambda r:(-r[2],r[0]))[:5],
                voice_top=sorted((r for r in rows if r[3]),key=lambda r:(-r[3],r[0]))[:5],
                trend=[(d.isoformat(),*(days.get(d.isoformat(),(0,0)) if d>=tracked else (None,None)))
                       for d in (start+timedelta(days=i) for i in range(7))])
