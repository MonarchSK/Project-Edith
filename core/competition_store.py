"""Transactional, guild-isolated competitions with equal-weight community and staff scores."""
from contextlib import contextmanager
from fractions import Fraction
import json
import sqlite3
import time

from core.progression import MAX_LEVEL, advance_level

MAX_ENTRIES = 25
MAX_ACTIVE = 5
MAX_VOTERS = 10000
MAX_JUDGES = 25
MAX_REWARD = 1000
CATEGORIES = ("Gaming", "Art", "Photography", "Poetry", "Music", "Other")


def init_competition_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS competitions (
        guild_id INTEGER NOT NULL, message_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
        host_id INTEGER NOT NULL, title TEXT NOT NULL, category TEXT NOT NULL,
        entry_end INTEGER NOT NULL, vote_end INTEGER NOT NULL, reward INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'open', results TEXT NOT NULL DEFAULT '[]',
        revision INTEGER NOT NULL DEFAULT 0, published_key TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(guild_id,message_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS competition_entries (
        guild_id INTEGER NOT NULL, competition_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
        source_id INTEGER NOT NULL, PRIMARY KEY(guild_id,competition_id,user_id),
        UNIQUE(guild_id,competition_id,source_id),
        FOREIGN KEY(guild_id,competition_id) REFERENCES competitions(guild_id,message_id) ON DELETE CASCADE)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS competition_votes (
        guild_id INTEGER NOT NULL, competition_id INTEGER NOT NULL, voter_id INTEGER NOT NULL,
        entrant_id INTEGER NOT NULL, PRIMARY KEY(guild_id,competition_id,voter_id),
        FOREIGN KEY(guild_id,competition_id,entrant_id) REFERENCES competition_entries(guild_id,competition_id,user_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS competition_scores (
        guild_id INTEGER NOT NULL, competition_id INTEGER NOT NULL, judge_id INTEGER NOT NULL,
        entrant_id INTEGER NOT NULL, score INTEGER NOT NULL CHECK(score BETWEEN 0 AND 100),
        PRIMARY KEY(guild_id,competition_id,judge_id,entrant_id),
        FOREIGN KEY(guild_id,competition_id,entrant_id) REFERENCES competition_entries(guild_id,competition_id,user_id))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS competition_notices (
        guild_id INTEGER NOT NULL, competition_id INTEGER NOT NULL, kind TEXT NOT NULL,
        PRIMARY KEY(guild_id,competition_id,kind),
        FOREIGN KEY(guild_id,competition_id) REFERENCES competitions(guild_id,message_id) ON DELETE CASCADE)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_competition_state ON competitions(state,vote_end)")


def phase(record, now=None):
    now = int(time.time()) if now is None else now
    if record["state"] != "open":
        return record["state"]
    if now < record["entry_end"]:
        return "entries"
    if now < record["vote_end"]:
        return "voting"
    return "judging"


def publication_key(record, now=None):
    now = int(time.time()) if now is None else now
    stage = phase(record, now)
    deadline = record["entry_end"] if stage == "entries" else record["vote_end"]
    reminder = stage in ("entries", "voting") and 0 < deadline-now <= 3600
    return f"{stage}:{record['revision']}:{int(reminder)}"


class CompetitionStore:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connection(self, write=False):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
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
    def _get(conn, guild, mid):
        row = conn.execute("SELECT * FROM competitions WHERE guild_id=? AND message_id=?", (guild,mid)).fetchone()
        return dict(row) if row else None

    def get(self, guild, mid):
        with self.connection() as conn:
            return self._get(conn,guild,mid)

    def create(self, guild, mid, channel, host, title, category, entry_end, vote_end, reward, now=None):
        now = int(time.time()) if now is None else now
        if (not title.strip() or len(title)>100 or category not in CATEGORIES
                or not 60 <= entry_end-now <= 30*86400 or not 60 <= vote_end-entry_end <= 30*86400
                or not 0 <= reward <= MAX_REWARD):
            raise ValueError("Invalid title, category, deadline or XP reward.")
        with self.connection(True) as conn:
            if conn.execute("SELECT count(*) FROM competitions WHERE guild_id=? AND state='open'",(guild,)).fetchone()[0] >= MAX_ACTIVE:
                raise ValueError("This server already has five open competitions.")
            conn.execute("""INSERT INTO competitions
                (guild_id,message_id,channel_id,host_id,title,category,entry_end,vote_end,reward)
                VALUES(?,?,?,?,?,?,?,?,?)""",(guild,mid,channel,host,title.strip(),category,entry_end,vote_end,reward))

    def entries(self, guild, mid):
        with self.connection() as conn:
            return [dict(r) for r in conn.execute("""SELECT user_id,source_id FROM competition_entries
                WHERE guild_id=? AND competition_id=? ORDER BY source_id""",(guild,mid))]

    def submit(self, guild, mid, user, source, now=None):
        with self.connection(True) as conn:
            g=self._get(conn,guild,mid)
            if not g or phase(g,now)!="entries": return "closed"
            if user==g["host_id"]: return "host"
            existing=conn.execute("SELECT 1 FROM competition_entries WHERE guild_id=? AND competition_id=? AND user_id=?",(guild,mid,user)).fetchone()
            if not existing and conn.execute("SELECT count(*) FROM competition_entries WHERE guild_id=? AND competition_id=?",(guild,mid)).fetchone()[0]>=MAX_ENTRIES:
                return "full"
            if conn.execute("SELECT 1 FROM competition_entries WHERE guild_id=? AND competition_id=? AND source_id=? AND user_id<>?",(guild,mid,source,user)).fetchone():
                return "duplicate"
            conn.execute("""INSERT INTO competition_entries VALUES(?,?,?,?)
                ON CONFLICT(guild_id,competition_id,user_id) DO UPDATE SET source_id=excluded.source_id""",(guild,mid,user,source))
            conn.execute("UPDATE competitions SET revision=revision+1 WHERE guild_id=? AND message_id=?",(guild,mid))
            return "submitted"

    def vote(self,guild,mid,voter,entrant,now=None):
        with self.connection(True) as conn:
            g=self._get(conn,guild,mid)
            if not g or phase(g,now)!="voting": return "closed"
            if voter==entrant: return "self"
            if not conn.execute("SELECT 1 FROM competition_entries WHERE guild_id=? AND competition_id=? AND user_id=?",(guild,mid,entrant)).fetchone(): return "missing"
            existing=conn.execute("SELECT 1 FROM competition_votes WHERE guild_id=? AND competition_id=? AND voter_id=?",(guild,mid,voter)).fetchone()
            if not existing and conn.execute("SELECT count(*) FROM competition_votes WHERE guild_id=? AND competition_id=?",(guild,mid)).fetchone()[0]>=MAX_VOTERS: return "full"
            conn.execute("""INSERT INTO competition_votes VALUES(?,?,?,?)
                ON CONFLICT(guild_id,competition_id,voter_id) DO UPDATE SET entrant_id=excluded.entrant_id""",(guild,mid,voter,entrant))
            return "voted"

    def score(self,guild,mid,judge,entrant,score,now=None):
        if not 0<=score<=100: return "invalid"
        with self.connection(True) as conn:
            g=self._get(conn,guild,mid)
            if not g or phase(g,now) not in ("voting","judging"): return "closed"
            if conn.execute("SELECT 1 FROM competition_entries WHERE guild_id=? AND competition_id=? AND user_id=?",(guild,mid,judge)).fetchone(): return "conflict"
            if not conn.execute("SELECT 1 FROM competition_entries WHERE guild_id=? AND competition_id=? AND user_id=?",(guild,mid,entrant)).fetchone(): return "missing"
            existing=conn.execute("SELECT 1 FROM competition_scores WHERE guild_id=? AND competition_id=? AND judge_id=?",(guild,mid,judge)).fetchone()
            if not existing and conn.execute("SELECT count(DISTINCT judge_id) FROM competition_scores WHERE guild_id=? AND competition_id=?",(guild,mid)).fetchone()[0]>=MAX_JUDGES: return "full"
            conn.execute("""INSERT INTO competition_scores VALUES(?,?,?,?,?)
                ON CONFLICT(guild_id,competition_id,judge_id,entrant_id) DO UPDATE SET score=excluded.score""",(guild,mid,judge,entrant,score))
            return "scored"

    def judge_progress(self,guild,mid,judge):
        with self.connection() as conn:
            return {r[0]:r[1] for r in conn.execute("SELECT entrant_id,score FROM competition_scores WHERE guild_id=? AND competition_id=? AND judge_id=?",(guild,mid,judge))}

    def judge_ids(self,guild,mid):
        with self.connection() as conn:
            return [r[0] for r in conn.execute("SELECT DISTINCT judge_id FROM competition_scores WHERE guild_id=? AND competition_id=?",(guild,mid))]

    def finalize(self,guild,mid,eligible,authorized_judges,now=None):
        """Award fixed XP in the same transaction as immutable final results."""
        with self.connection(True) as conn:
            g=self._get(conn,guild,mid)
            if not g or phase(g,now)!="judging": return None
            ids={r[0] for r in conn.execute("SELECT user_id FROM competition_entries WHERE guild_id=? AND competition_id=?",(guild,mid))} & set(eligible)
            ballots={}
            for judge,entrant,score in conn.execute("SELECT judge_id,entrant_id,score FROM competition_scores WHERE guild_id=? AND competition_id=?",(guild,mid)):
                if judge in authorized_judges and entrant in ids:
                    ballots.setdefault(judge,{})[entrant]=score
            complete=[b for b in ballots.values() if set(b)==ids]
            if ids and not complete: return None
            votes={uid:0 for uid in ids}
            for uid,n in conn.execute("SELECT entrant_id,count(*) FROM competition_votes WHERE guild_id=? AND competition_id=? GROUP BY entrant_id",(guild,mid)):
                if uid in votes: votes[uid]=n
            top=max(votes.values(),default=0)
            rankings=[]
            for uid in ids:
                staff=Fraction(sum(b[uid] for b in complete),len(complete))
                public=Fraction(100*votes[uid],top) if top else Fraction(0)
                rankings.append(((staff+public)/2,staff,votes[uid],uid))
            rankings.sort(key=lambda r:(-r[0],-r[1],-r[2],r[3]))
            results=[]
            for total,staff,votes_count,uid in rankings:
                winner=(total,staff,votes_count)==rankings[0][:3]
                awarded=old=level=0
                if winner and g["reward"]:
                    conn.execute("""INSERT OR IGNORE INTO levels
                        (guild_id,user_id,user_name,xp,level,messages_count,voice_minutes)
                        VALUES(?,?,?,0,1,0,0)""",(guild,uid,eligible[uid]))
                    xp,old=conn.execute("SELECT xp,level FROM levels WHERE guild_id=? AND user_id=?",(guild,uid)).fetchone()
                    level=old
                    if old<MAX_LEVEL:
                        awarded=g["reward"]
                        level,xp=advance_level(old,xp,awarded)
                        conn.execute("UPDATE levels SET xp=?,level=?,user_name=? WHERE guild_id=? AND user_id=?",(xp,level,eligible[uid],guild,uid))
                results.append(dict(user_id=uid,score=round(float(total),2),staff=round(float(staff),2),
                                    votes=votes_count,winner=winner,xp=awarded,old_level=old,level=level))
            conn.execute("UPDATE competitions SET state='ended',results=?,revision=revision+1 WHERE guild_id=? AND message_id=?",(json.dumps(results),guild,mid))
            return results

    def cancel(self,guild,mid):
        with self.connection(True) as conn:
            return bool(conn.execute("UPDATE competitions SET state='cancelled',revision=revision+1 WHERE guild_id=? AND message_id=? AND state='open'",(guild,mid)).rowcount)

    def pending(self):
        with self.connection() as conn:
            return [dict(r) for r in conn.execute("""SELECT * FROM competitions WHERE state='open'
                OR published_key NOT LIKE state||':'||revision||':%'
                OR (state='ended' AND NOT EXISTS(SELECT 1 FROM competition_notices n
                    WHERE n.guild_id=competitions.guild_id AND n.competition_id=competitions.message_id AND n.kind='results'))
                ORDER BY guild_id,message_id""")]

    def history(self,guild):
        with self.connection() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM competitions WHERE guild_id=? ORDER BY message_id DESC LIMIT 25",(guild,))]

    def published(self,guild,mid,key):
        with self.connection(True) as conn:
            conn.execute("UPDATE competitions SET published_key=? WHERE guild_id=? AND message_id=?",(key,guild,mid))

    def notified(self,guild,mid,kind):
        with self.connection() as conn:
            return bool(conn.execute("SELECT 1 FROM competition_notices WHERE guild_id=? AND competition_id=? AND kind=?",(guild,mid,kind)).fetchone())

    def mark_notified(self,guild,mid,kind):
        with self.connection(True) as conn:
            conn.execute("INSERT OR IGNORE INTO competition_notices VALUES(?,?,?)",(guild,mid,kind))
