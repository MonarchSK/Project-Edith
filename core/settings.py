"""Guild-local settings storage."""
import json


class GuildSettings:
    def __init__(self, db):
        self.db = db

    async def get(self, guild_id: int, key: str, default=None):
        async with self.db.execute(
            "SELECT setting_value FROM guild_settings WHERE guild_id=? AND setting_key=?",
            (guild_id, key),
        ) as cursor:
            row = await cursor.fetchone()
        return json.loads(row[0]) if row else default

    async def set(self, guild_id: int, key: str, value):
        encoded = json.dumps(value, allow_nan=False)
        await self.db.execute(
            """INSERT INTO guild_settings (guild_id, setting_key, setting_value)
               VALUES (?, ?, ?) ON CONFLICT(guild_id, setting_key)
               DO UPDATE SET setting_value=excluded.setting_value""",
            (guild_id, key, encoded),
        )
        await self.db.commit()

    async def set_many(self,guild_id,values):
        # A single multi-row statement keeps the profile update atomic.
        if not values:
            return
        params=[]
        for key,value in values.items():
            params.extend((guild_id,key,json.dumps(value,allow_nan=False)))
        placeholders=",".join("(?,?,?)" for _ in values)
        await self.db.execute(f"""INSERT INTO guild_settings(guild_id,setting_key,setting_value)
            VALUES {placeholders} ON CONFLICT(guild_id,setting_key)
            DO UPDATE SET setting_value=excluded.setting_value""",params)
        await self.db.commit()

    async def delete(self, guild_id: int, key: str):
        await self.db.execute(
            "DELETE FROM guild_settings WHERE guild_id=? AND setting_key=?", (guild_id, key)
        )
        await self.db.commit()
