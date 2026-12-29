"""Persistent, atomic request quotas. Never stores prompts or answers."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
import sqlite3
import time


def init_ai_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS ai_usage (
        day TEXT NOT NULL, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0, last_request_at INTEGER NOT NULL,
        PRIMARY KEY(day,guild_id,user_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_usage_member ON ai_usage(guild_id,user_id,last_request_at)")


class AIUsage:
    def __init__(self,path):
        self.path=path

    @staticmethod
    def day(now):
        return datetime.fromtimestamp(now,timezone.utc).date().isoformat()

    def reserve(self,guild,user,*,global_limit,guild_limit,user_limit,cooldown=20,now=None):
        """Reserve BEFORE network calls; failures also count to prevent charge/retry loops."""
        now=int(time.time()) if now is None else int(now)
        day=self.day(now)
        with closing(sqlite3.connect(self.path,timeout=30)) as conn:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                cutoff=(datetime.fromtimestamp(now,timezone.utc).date()-timedelta(days=7)).isoformat()
                conn.execute("DELETE FROM ai_usage WHERE day<?",(cutoff,))
                row=conn.execute("SELECT requests,last_request_at FROM ai_usage WHERE day=? AND guild_id=? AND user_id=?",
                    (day,guild,user)).fetchone()
                latest=conn.execute("SELECT max(last_request_at) FROM ai_usage WHERE guild_id=? AND user_id=?",(guild,user)).fetchone()[0]
                if latest is not None and now-latest<cooldown:
                    return "cooldown"
                if row and row[0]>=user_limit:
                    return "user"
                if conn.execute("SELECT COALESCE(sum(requests),0) FROM ai_usage WHERE day=? AND guild_id=?",(day,guild)).fetchone()[0]>=guild_limit:
                    return "guild"
                if conn.execute("SELECT COALESCE(sum(requests),0) FROM ai_usage WHERE day=?",(day,)).fetchone()[0]>=global_limit:
                    return "global"
                conn.execute("""INSERT INTO ai_usage(day,guild_id,user_id,requests,last_request_at)
                    VALUES(?,?,?,1,?) ON CONFLICT(day,guild_id,user_id) DO UPDATE SET
                    requests=requests+1,last_request_at=excluded.last_request_at""",(day,guild,user,now))
                return "ok"

    def usage(self,guild,user,now=None):
        day=self.day(time.time() if now is None else now)
        with closing(sqlite3.connect(self.path,timeout=30)) as conn:
            row=conn.execute("SELECT requests FROM ai_usage WHERE day=? AND guild_id=? AND user_id=?",
                (day,guild,user)).fetchone()
            total=conn.execute("SELECT COALESCE(sum(requests),0) FROM ai_usage WHERE day=? AND guild_id=?",(day,guild)).fetchone()[0]
        return row[0] if row else 0,total
