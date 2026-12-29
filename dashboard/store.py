"""Guild-local dashboard reads and atomic setting updates with an audit record."""
from contextlib import closing
from datetime import datetime,timezone
import json
import sqlite3
import time


def init_dashboard_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS dashboard_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, actor_id INTEGER NOT NULL,
        changed_at INTEGER NOT NULL, fields TEXT NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_dashboard_changes_guild ON dashboard_changes(guild_id,id DESC)")


class DashboardStore:
    def __init__(self,path):
        self.path=path

    def settings(self,guild):
        with closing(sqlite3.connect(self.path,timeout=30)) as conn:
            return {k:json.loads(v) for k,v in conn.execute(
                "SELECT setting_key,setting_value FROM guild_settings WHERE guild_id=?",(guild,))}

    def snapshot(self,guild):
        today=datetime.now(timezone.utc).date().isoformat()
        with closing(sqlite3.connect(self.path,timeout=30)) as conn:
            conn.row_factory=sqlite3.Row
            conn.execute("BEGIN")
            def count(sql,params=(guild,)):
                return conn.execute(sql,params).fetchone()[0]
            stats={
                "ranked":count("SELECT count(*) FROM levels WHERE guild_id=?"),
                "warnings":count("SELECT count(*) FROM warnings WHERE guild_id=?"),
                "bumps":count("SELECT count(*) FROM disboard_bump_events WHERE guild_id=?"),
                "giveaways":count("SELECT count(*) FROM giveaways WHERE guild_id=? AND state IN ('active','closing')"),
                "tickets":count("SELECT count(*) FROM tickets WHERE guild_id=?"),
                "ai_today":count("SELECT COALESCE(sum(requests),0) FROM ai_usage WHERE guild_id=? AND day=?",(guild,today))
            }
            bump=conn.execute("SELECT last_bump_timestamp FROM bump_status WHERE guild_id=?",(guild,)).fetchone()
            stats["next_bump"]=bump[0]+7200 if bump and bump[0] else 0
            giveaways=[dict(r) for r in conn.execute("""SELECT g.message_id,g.channel_id,g.prize,g.state,g.ends_at,
                g.winner_count,(SELECT count(*) FROM giveaway_entries e WHERE e.guild_id=g.guild_id
                AND e.message_id=g.message_id) AS entries FROM giveaways g WHERE g.guild_id=?
                ORDER BY CASE WHEN state IN ('active','closing') THEN 0 ELSE 1 END,ends_at DESC LIMIT 20""",(guild,))]
            changes=[dict(r) for r in conn.execute("""SELECT actor_id,changed_at,fields FROM dashboard_changes
                WHERE guild_id=? ORDER BY id DESC LIMIT 10""",(guild,))]
            conn.rollback()
            return stats,giveaways,changes

    def save(self,guild,actor,updates,deletes=()):
        """Caller authorizes guild and validates the allowed fields before entering here."""
        with closing(sqlite3.connect(self.path,timeout=30)) as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                changed=[]
                for field,value in updates.items():
                    encoded=json.dumps(value,allow_nan=False)
                    previous=conn.execute("SELECT setting_value FROM guild_settings WHERE guild_id=? AND setting_key=?",(guild,field)).fetchone()
                    if previous and json.loads(previous[0])==value:
                        continue
                    conn.execute("""INSERT INTO guild_settings VALUES(?,?,?) ON CONFLICT(guild_id,setting_key)
                        DO UPDATE SET setting_value=excluded.setting_value""",(guild,field,encoded))
                    changed.append(field)
                for field in deletes:
                    result=conn.execute("DELETE FROM guild_settings WHERE guild_id=? AND setting_key=?",(guild,field))
                    if result.rowcount:
                        changed.append(field)
                if changed:
                    conn.execute("INSERT INTO dashboard_changes(guild_id,actor_id,changed_at,fields) VALUES(?,?,?,?)",
                        (guild,actor,int(time.time()),",".join(changed)))
                return changed
