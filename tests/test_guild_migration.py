import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from core.schema import BASE_SCHEMA
from core.database import initialize_database

GUILD_A = 1001
GUILD_B = 1002


class MigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"legacy.db"
        with closing(sqlite3.connect(self.path)) as db:
            for sql in BASE_SCHEMA:
                db.execute(sql)
            db.execute("INSERT INTO levels VALUES(7,'member',84,3,25,10)")
            db.execute("INSERT INTO birthdays VALUES(7,'member',15,4)")
            db.execute("INSERT INTO confessions(id,content) VALUES(9,'private')")
            db.execute("INSERT INTO afk_users VALUES(7,1002,'away',123,'old nick')")
            db.execute("INSERT INTO warnings(guild_id,user_id,moderator_id,reason) VALUES(1002,7,8,'reason')")
            db.execute("INSERT INTO tickets(channel_id,guild_id,user_id,ticket_type) VALUES(77,1002,7,'support')")
            db.execute("INSERT INTO private_vcs VALUES(88,1002,7,123)")
            db.execute("INSERT INTO bump_status(guild_id,last_bump_timestamp) VALUES(1002,99)")
            db.execute("PRAGMA user_version=1")
            db.commit()

    def rows(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def test_explicit_migration_preserves_old_data_and_server_ids(self):
        initialize_database(self.path,GUILD_A)
        self.assertEqual(self.rows("SELECT * FROM levels"),[(GUILD_A,7,'member',84,3,25,10)])
        self.assertEqual(self.rows("SELECT guild_id,user_id,day,month FROM birthdays"),[(GUILD_A,7,15,4)])
        self.assertEqual(self.rows("SELECT guild_id,id,content FROM confessions"),[(GUILD_A,9,'private')])
        self.assertEqual(self.rows("SELECT guild_id,user_id,original_nickname FROM afk_users"),[(GUILD_B,7,'old nick')])
        for table in ("warnings","tickets","private_vcs","bump_status"):
            self.assertEqual(self.rows(f"SELECT guild_id FROM {table}"),[(GUILD_B,)])
        initialize_database(self.path,GUILD_A)
        self.assertEqual(len(self.rows("SELECT * FROM levels")),1)
        with self.assertRaises(ValueError):
            initialize_database(self.path,GUILD_B)
        self.assertEqual(self.rows("SELECT guild_id FROM levels"),[(GUILD_A,)])

    def test_unassigned_data_stays_private_then_can_be_imported(self):
        initialize_database(self.path)
        self.assertEqual(self.rows("SELECT * FROM levels"),[])
        self.assertEqual(self.rows("SELECT xp FROM legacy_unassigned_levels"),[(84,)])
        initialize_database(self.path,GUILD_A)
        self.assertEqual(self.rows("SELECT guild_id,xp FROM levels"),[(GUILD_A,84)])

    def test_conflicting_import_rolls_back(self):
        initialize_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO levels(guild_id,user_id,xp) VALUES(1001,7,999)")
            db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            initialize_database(self.path,GUILD_A)
        self.assertEqual(self.rows("SELECT xp FROM levels"),[(999,)])
        self.assertEqual(self.rows("SELECT xp FROM legacy_unassigned_levels"),[(84,)])
        self.assertEqual(self.rows("SELECT * FROM birthdays"),[])

    def test_same_member_and_confession_id_isolated(self):
        initialize_database(self.path,GUILD_A)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO levels(guild_id,user_id,xp) VALUES(1002,7,4)")
            db.execute("INSERT INTO birthdays(guild_id,user_id,day,month) VALUES(1002,7,1,1)")
            db.execute("INSERT INTO confessions(guild_id,id,content) VALUES(1002,9,'other')")
            db.execute("INSERT INTO afk_users(guild_id,user_id,timestamp) VALUES(1001,7,456)")
            db.execute("DELETE FROM afk_users WHERE guild_id=1001 AND user_id=7")
            db.commit()
        self.assertEqual(self.rows("SELECT guild_id,xp FROM levels ORDER BY guild_id"),[(1001,84),(1002,4)])
        self.assertEqual(self.rows("SELECT guild_id,day FROM birthdays ORDER BY guild_id"),[(1001,15),(1002,1)])
        self.assertEqual(self.rows("SELECT guild_id,content FROM confessions ORDER BY guild_id"),[(1001,'private'),(1002,'other')])
        self.assertEqual(self.rows("SELECT guild_id FROM afk_users"),[(1002,)])
