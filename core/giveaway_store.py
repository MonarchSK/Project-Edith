"""SQLite giveaway lifecycle, isolated by guild and safe across restarts."""
from contextlib import contextmanager
import re
import secrets
import sqlite3
import time
from core.progression import MAX_LEVEL

MAX_ACTIVE = 10
MAX_ENTRIES = 10000
MAX_WINNERS = 20
MAX_DURATION = 30 * 86400
DURATION_PART = re.compile(r"(\d+)([dhms])", re.I)


def parse_duration(value):
    value = value.strip().lower()
    parts = list(DURATION_PART.finditer(value))
    if not parts or "".join(m.group(0) for m in parts) != value:
        raise ValueError("Use a duration such as 30m, 2h, 1d or 1h30m.")
    if len({m[2] for m in parts}) != len(parts):
        raise ValueError("Each duration unit can appear only once.")
    seconds = sum(int(m[1]) * {"d":86400,"h":3600,"m":60,"s":1}[m[2]] for m in parts)
    if not 60 <= seconds <= MAX_DURATION:
        raise ValueError("Giveaways must last between 1 minute and 30 days.")
    return seconds


def init_giveaway_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaways (
        guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
        host_id INTEGER NOT NULL, prize TEXT NOT NULL, ends_at INTEGER NOT NULL,
        winner_count INTEGER NOT NULL CHECK(winner_count BETWEEN 1 AND 20),
        role_id INTEGER NOT NULL DEFAULT 0, min_level INTEGER NOT NULL DEFAULT 0,
        min_days INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','closing','ended','cancelled')),
        closed_at INTEGER, closed_by INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1,
        published_revision INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,message_id))""")
    conn.execute("""CREATE INDEX IF NOT EXISTS idx_giveaway_due ON giveaways(state,ends_at)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_entries (
        guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        entered_at INTEGER NOT NULL, PRIMARY KEY(guild_id,message_id,user_id),
        FOREIGN KEY(guild_id,message_id) REFERENCES giveaways(guild_id,message_id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_rounds (
        guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, round_no INTEGER NOT NULL,
        actor_id INTEGER NOT NULL, drawn_at INTEGER NOT NULL, announced INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(guild_id,message_id,round_no),
        FOREIGN KEY(guild_id,message_id) REFERENCES giveaways(guild_id,message_id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS giveaway_winners (
        guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, round_no INTEGER NOT NULL, user_id INTEGER NOT NULL,
        PRIMARY KEY(guild_id,message_id,user_id),
        FOREIGN KEY(guild_id,message_id,round_no) REFERENCES giveaway_rounds(guild_id,message_id,round_no)
        ON DELETE CASCADE)""")


class GiveawayStore:
    def __init__(self,path):
        self.path=path

    @contextmanager
    def connect(self,write=False):
        conn=sqlite3.connect(self.path,timeout=30)
        conn.row_factory=sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write:
                conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _get(conn,guild,message):
        row=conn.execute("SELECT * FROM giveaways WHERE guild_id=? AND message_id=?",(guild,message)).fetchone()
        return dict(row) if row else None

    def get(self,guild,message):
        with self.connect() as conn:
            return self._get(conn,guild,message)

    def create(self,guild,message,channel,host,prize,ends,winners,role=0,min_level=0,min_days=0):
        if not 1<=winners<=MAX_WINNERS or not 0<=min_level<=MAX_LEVEL or not 0<=min_days<=3650:
            raise ValueError("Invalid giveaway requirements.")
        if not prize.strip() or len(prize)>150:
            raise ValueError("Prize must contain 1–150 characters.")
        with self.connect(True) as conn:
            count=conn.execute("SELECT count(*) FROM giveaways WHERE guild_id=? AND state IN ('active','closing')",(guild,)).fetchone()[0]
            if count>=MAX_ACTIVE:
                raise ValueError("This server already has 10 active giveaways.")
            conn.execute("""INSERT INTO giveaways(guild_id,message_id,channel_id,host_id,prize,ends_at,
                winner_count,role_id,min_level,min_days) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (guild,message,channel,host,prize,ends,winners,role,min_level,min_days))
            return self._get(conn,guild,message)

    def level(self,guild,user):
        with self.connect() as conn:
            row=conn.execute("SELECT level FROM levels WHERE guild_id=? AND user_id=?",(guild,user)).fetchone()
            return row[0] if row else 1

    def enter(self,guild,message,user,now=None):
        now=int(time.time()) if now is None else now
        with self.connect(True) as conn:
            g=self._get(conn,guild,message)
            if not g or g["state"]!="active" or now>=g["ends_at"]:
                return "closed"
            if user==g["host_id"]:
                return "host"
            level=conn.execute("SELECT level FROM levels WHERE guild_id=? AND user_id=?",(guild,user)).fetchone()
            if (level[0] if level else 1)<g["min_level"]:
                return "level"
            if conn.execute("SELECT 1 FROM giveaway_entries WHERE guild_id=? AND message_id=? AND user_id=?",(guild,message,user)).fetchone():
                return "duplicate"
            if conn.execute("SELECT count(*) FROM giveaway_entries WHERE guild_id=? AND message_id=?",(guild,message)).fetchone()[0]>=MAX_ENTRIES:
                return "full"
            conn.execute("INSERT INTO giveaway_entries VALUES(?,?,?,?)",(guild,message,user,now))
            conn.execute("UPDATE giveaways SET revision=revision+1 WHERE guild_id=? AND message_id=?",(guild,message))
            return "joined"

    def leave(self,guild,message,user,now=None):
        now=int(time.time()) if now is None else now
        with self.connect(True) as conn:
            g=self._get(conn,guild,message)
            if not g or g["state"]!="active" or now>=g["ends_at"]:
                return "closed"
            result=conn.execute("DELETE FROM giveaway_entries WHERE guild_id=? AND message_id=? AND user_id=?",(guild,message,user))
            if not result.rowcount:
                return "missing"
            conn.execute("UPDATE giveaways SET revision=revision+1 WHERE guild_id=? AND message_id=?",(guild,message))
            return "left"

    def claim_close(self,guild,message,now=None,force=False,actor=0):
        now=int(time.time()) if now is None else now
        with self.connect(True) as conn:
            g=self._get(conn,guild,message)
            if not g or g["state"] not in ("active","closing"):
                return None
            if g["state"]=="active":
                if not force and now<g["ends_at"]:
                    return None
                conn.execute("""UPDATE giveaways SET state='closing',closed_at=?,closed_by=?,revision=revision+1
                    WHERE guild_id=? AND message_id=?""",(now,actor,guild,message))
            return self._get(conn,guild,message)

    def entrants(self,guild,message):
        with self.connect() as conn:
            return [(r[0],r[1]) for r in conn.execute("""SELECT e.user_id,COALESCE(l.level,1)
                FROM giveaway_entries e LEFT JOIN levels l ON e.guild_id=l.guild_id AND e.user_id=l.user_id
                WHERE e.guild_id=? AND e.message_id=?""",(guild,message))]

    def draw(self,guild,message,eligible,actor=0,count=None,reroll=False):
        with self.connect(True) as conn:
            g=self._get(conn,guild,message)
            if not g or g["state"]!=("ended" if reroll else "closing"):
                return None
            prior={r[0] for r in conn.execute("SELECT user_id FROM giveaway_winners WHERE guild_id=? AND message_id=?",(guild,message))}
            entrants={r[0] for r in conn.execute("""SELECT e.user_id FROM giveaway_entries e
                LEFT JOIN levels l ON e.guild_id=l.guild_id AND e.user_id=l.user_id
                WHERE e.guild_id=? AND e.message_id=? AND COALESCE(l.level,1)>=?""",(guild,message,g["min_level"]))}
            pool=sorted((set(eligible)&entrants)-prior-{g["host_id"]})
            requested=count if reroll else g["winner_count"]
            if not requested or not 1<=requested<=MAX_WINNERS:
                raise ValueError("Invalid winner count.")
            if reroll and conn.execute("SELECT count(*) FROM giveaway_rounds WHERE guild_id=? AND message_id=?",(guild,message)).fetchone()[0]>=21:
                raise ValueError("This giveaway has reached its 20-reroll limit.")
            if reroll and not pool:
                return []
            winners=secrets.SystemRandom().sample(pool,min(requested,len(pool)))
            round_no=conn.execute("SELECT COALESCE(max(round_no),0)+1 FROM giveaway_rounds WHERE guild_id=? AND message_id=?",(guild,message)).fetchone()[0]
            conn.execute("INSERT INTO giveaway_rounds VALUES(?,?,?,?,?,0)",(guild,message,round_no,actor,int(time.time())))
            conn.executemany("INSERT INTO giveaway_winners VALUES(?,?,?,?)",[(guild,message,round_no,w) for w in winners])
            conn.execute("UPDATE giveaways SET state='ended',revision=revision+1 WHERE guild_id=? AND message_id=?",(guild,message))
            return winners

    def cancel(self,guild,message,actor=0):
        with self.connect(True) as conn:
            result=conn.execute("""UPDATE giveaways SET state='cancelled',closed_at=?,closed_by=?,revision=revision+1
                WHERE guild_id=? AND message_id=? AND state='active' AND ends_at>?""",(int(time.time()),actor,guild,message,int(time.time())))
            return bool(result.rowcount)

    def summary(self,guild,message):
        with self.connect() as conn:
            g=self._get(conn,guild,message)
            if not g:
                return None
            g["entries"]=conn.execute("SELECT count(*) FROM giveaway_entries WHERE guild_id=? AND message_id=?",(guild,message)).fetchone()[0]
            g["rounds"]=[]
            for r in conn.execute("SELECT round_no,announced FROM giveaway_rounds WHERE guild_id=? AND message_id=? ORDER BY round_no",(guild,message)):
                ids=[w[0] for w in conn.execute("SELECT user_id FROM giveaway_winners WHERE guild_id=? AND message_id=? AND round_no=? ORDER BY user_id",(guild,message,r[0]))]
                g["rounds"].append((r[0],bool(r[1]),ids))
            return g

    def pending(self,now,limit=100):
        with self.connect() as conn:
            return [(r[0],r[1]) for r in conn.execute("""SELECT guild_id,message_id FROM giveaways g
                WHERE retry_at<=? AND (state='closing' OR (state='active' AND ends_at<=?)
                    OR revision>published_revision OR EXISTS(SELECT 1 FROM giveaway_rounds r
                        WHERE r.guild_id=g.guild_id AND r.message_id=g.message_id AND r.announced=0))
                ORDER BY CASE WHEN state='closing' OR (state='active' AND ends_at<=?) THEN 0 ELSE 1 END,
                ends_at LIMIT ?""",(now,now,now,limit))]

    def retry(self,guild,message,seconds=120):
        with self.connect(True) as conn:
            conn.execute("UPDATE giveaways SET retry_at=? WHERE guild_id=? AND message_id=?",
                (int(time.time())+seconds,guild,message))

    def publish(self,guild,message,revision):
        with self.connect(True) as conn:
            conn.execute("""UPDATE giveaways SET published_revision=max(published_revision,?)
                WHERE guild_id=? AND message_id=?""",(revision,guild,message))

    def announce(self,guild,message,round_no):
        with self.connect(True) as conn:
            conn.execute("UPDATE giveaway_rounds SET announced=1 WHERE guild_id=? AND message_id=? AND round_no=?",(guild,message,round_no))

    def active(self,guild):
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM giveaways WHERE guild_id=? AND state IN ('active','closing') ORDER BY ends_at",(guild,))]
