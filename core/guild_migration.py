"""Schema 2 migration; never guess the guild for pre-v2 global records."""
SCOPED = {
    "levels": ("user_id,user_name,xp,level,messages_count,voice_minutes", """
        CREATE TABLE levels (guild_id INTEGER NOT NULL CHECK(guild_id>0),
          user_id INTEGER NOT NULL, user_name TEXT, xp INTEGER DEFAULT 0,
          level INTEGER DEFAULT 1, messages_count INTEGER DEFAULT 0,
          voice_minutes INTEGER DEFAULT 0, PRIMARY KEY(guild_id,user_id))"""),
    "birthdays": ("user_id,user_name,day,month", """
        CREATE TABLE birthdays (guild_id INTEGER NOT NULL CHECK(guild_id>0),
          user_id INTEGER NOT NULL, user_name TEXT, day INTEGER NOT NULL,
          month INTEGER NOT NULL, PRIMARY KEY(guild_id,user_id))"""),
    "confessions": ("id,content,timestamp", """
        CREATE TABLE confessions (guild_id INTEGER NOT NULL CHECK(guild_id>0),
          id INTEGER NOT NULL, content TEXT NOT NULL, timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(guild_id,id))"""),
}


def migrate_guild_schema(conn, version, legacy_guild_id=0):
    if version < 2:
        for table, (_, schema) in SCOPED.items():
            conn.execute(f"ALTER TABLE {table} RENAME TO legacy_unassigned_{table}")
            conn.execute(schema)
        conn.execute("ALTER TABLE afk_users RENAME TO legacy_afk_users")
        conn.execute("""CREATE TABLE afk_users (
            guild_id INTEGER NOT NULL CHECK(guild_id>0), user_id INTEGER NOT NULL,
            reason TEXT DEFAULT 'AFK', timestamp INTEGER NOT NULL, original_nickname TEXT,
            PRIMARY KEY(guild_id,user_id))""")
        conn.execute("""INSERT INTO afk_users(guild_id,user_id,reason,timestamp,original_nickname)
            SELECT guild_id,user_id,reason,timestamp,original_nickname
            FROM legacy_afk_users WHERE guild_id>0""")
        # Keep even anomalous legacy AFK rows for manual recovery.
    conn.execute("""CREATE TABLE IF NOT EXISTS guild_migration_state
        (key TEXT PRIMARY KEY, value INTEGER NOT NULL)""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_levels_guild_rank ON levels(guild_id,level DESC,xp DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_birthdays_guild_date ON birthdays(guild_id,month,day)")
    if not legacy_guild_id:
        return
    previous = conn.execute("SELECT value FROM guild_migration_state WHERE key='legacy_guild_id'").fetchone()
    if previous:
        if previous[0] != legacy_guild_id:
            raise ValueError("Legacy data was already assigned to a different server")
        return
    # Plain INSERT intentionally fails on conflicts instead of destroying old or new records.
    for table, (columns, _) in SCOPED.items():
        conn.execute(f"""INSERT INTO {table}(guild_id,{columns})
            SELECT ?,{columns} FROM legacy_unassigned_{table}""", (legacy_guild_id,))
    conn.execute("INSERT INTO guild_migration_state VALUES('legacy_guild_id',?)", (legacy_guild_id,))
