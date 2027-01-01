"""Offline startup integration: never connects to Discord or plays audio."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from types import SimpleNamespace
import asyncio
import discord

import config
from main import bot, UtilityBot, generate_command_directory_embed


class StartupTests(unittest.IsolatedAsyncioTestCase):
    async def test_reboot_schedules_single_graceful_close(self):
        instance=UtilityBot()
        with patch.object(instance,"close",new=AsyncMock()), patch("main.asyncio.sleep",new=AsyncMock()):
            self.assertTrue(instance.schedule_reboot())
            self.assertFalse(instance.schedule_reboot())
            await instance.reboot_task
            instance.close.assert_awaited_once()

    async def test_existing_cogs_and_commands_load(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(config, "BACKUP_CHANNEL_ID", 0):
            bot.db_path = str(Path(directory) / "startup.db")
            async with bot:
                with patch.object(bot.tree, "sync", new=AsyncMock(return_value=[])):
                    await bot.setup_hook()
                    self.assertEqual(len(bot.cogs), 28)
                    self.assertTrue(all(v == "OK" for v in bot.cog_load_status.values()))
                    self.assertIsNotNone(bot.guild_settings)
                    for name in ("help", "sync", "rank", "afk", "play", "backup", "serverconfig", "serveraudit", "securitysetup", "bumpstatus", "bumpaccess", "ai", "aiclear", "aiusage", "aiprivacy", "aiconfig", "dashboard", "giveawaypanel", "giveawaystart", "giveawayend", "giveawayreroll", "giveawaycancel", "giveawaylist", "giveawayinfo", "competitionstart", "competitioncancel", "competitionlist", "onboard", "onboardconfig", "onboardpanel", "onboardinginfo", "rolesetup", "roleclean", "rolemanage", "panel", "updatepanel", "roles", "rolespanel", "autopanels", "panelchannel"):
                        self.assertIsNotNone(bot.get_command(name), name)
                    names = {command.name for command in bot.tree.get_commands()}
                    self.assertIsNotNone(bot.get_command("musicsearch"))
                    self.assertIn("musicsearch", names)
                    self.assertIn("reboot", names)
                    self.assertIsNotNone(bot.get_command("reboot"))
                    self.assertTrue({"rank", "afk", "play", "backup", "serverconfig", "serveraudit", "securitysetup", "bumpstatus", "bumpaccess", "ai", "aiclear", "aiusage", "aiprivacy", "aiconfig", "dashboard", "giveawaypanel", "giveawaystart", "giveawayend", "giveawayreroll", "giveawaycancel", "giveawaylist", "giveawayinfo", "competitionstart", "competitioncancel", "competitionlist", "onboard", "onboardconfig", "onboardpanel", "onboardinginfo", "rolesetup", "roleclean", "rolemanage", "panel", "updatepanel", "roles", "rolespanel"}.issubset(names))
                    self.assertTrue({"help", "version", "terms", "privacy"}.issubset(names))
                    self.assertIsNotNone(bot.get_command("version"))
                    directory_embed = await generate_command_directory_embed(
                        bot, SimpleNamespace(id=1001, name="Chill-Verse"))
                    self.assertLessEqual(len(directory_embed), 6000)
                    self.assertLessEqual(len(directory_embed.fields), 25)
                    self.assertTrue(all(len(f.value) <= 1024 for f in directory_embed.fields))
                    contents = "\n".join(f.value for f in directory_embed.fields)
                    for name in names:
                        self.assertIn(f"`/{name}`", contents)
                    for cmd in bot.commands:
                        if not cmd.hidden:
                            self.assertIn(f"`.{cmd.name}`", contents)
                    from core.command_panel import panel_pages, page_embed, panel_home, detail_embed, CommandPanel
                    pages = panel_pages(bot)
                    self.assertEqual(set(name for _,_,items in pages for name in items),
                                     names | {c.name for c in bot.commands if not c.hidden})
                    self.assertLessEqual(len(pages),25)
                    self.assertTrue(CommandPanel(bot).is_persistent())
                    home=await panel_home(bot, SimpleNamespace(id=1001,name="Chill-Verse"))
                    self.assertIn("community control center",home.description)
                    self.assertEqual(len(home.fields),0)
                    self.assertLess(len(home),250)
                    self.assertTrue(home.image.url)
                    for key,_,items in pages:
                        page=await page_embed(bot, SimpleNamespace(id=1001,name="Chill-Verse"),key)
                        self.assertLessEqual(len(page),6000)
                        self.assertEqual(len(page.fields),0)
                        for name in items:
                            self.assertIn(name,page.description)
                            detail=await detail_embed(bot,SimpleNamespace(id=1001,name="Chill-Verse"),name)
                            self.assertEqual(detail.title,name)
                            self.assertIn(name,detail.description)
                    self.assertNotIn("bump", names)
                    self.assertIsNotNone(bot.get_command("bump"))
                    # Exercise real cog database paths for the same member in two guilds.
                    guild_a = SimpleNamespace(id=1001)
                    guild_b = SimpleNamespace(id=1002)
                    def member(guild):
                        m = MagicMock(spec=discord.Member)
                        m.guild=guild
                        m.id=7
                        m.bot=False
                        m.premium_since=None
                        m.nick=None
                        m.display_name="member"
                        m.mention="<@7>"
                        m.display_avatar=SimpleNamespace(url="https://example.com/avatar.png")
                        m.edit=AsyncMock()
                        return m
                    member_a,member_b=member(guild_a),member(guild_b)
                    level=bot.get_cog("Leveling")
                    await asyncio.gather(*(level.add_xp(member_a, 1) for _ in range(5)))
                    await level.add_xp(member_b, 2)
                    self.assertEqual((await level.get_or_create_user(1001,7,"member"))["xp"],5)
                    self.assertEqual((await level.get_or_create_user(1002,7,"member"))["xp"],2)
                    birthdays=bot.get_cog("Birthdays")
                    await birthdays.save_birthday(1001,7,"member",1,2)
                    await birthdays.save_birthday(1002,7,"member",3,4)
                    afk=bot.get_cog("AFK")
                    await afk.set_user_afk(guild_a,member_a,"away A")
                    await afk.set_user_afk(guild_b,member_b,"away B")
                    async with bot.db.execute("SELECT guild_id,day FROM birthdays ORDER BY guild_id") as c:
                        self.assertEqual(await c.fetchall(),[(1001,1),(1002,3)])
                    async with bot.db.execute("SELECT guild_id,reason FROM afk_users ORDER BY guild_id") as c:
                        self.assertEqual(await c.fetchall(),[(1001,"away A"),(1002,"away B")])
                    print(f"[TEST] {len(bot.cogs)} cogs, {len(bot.commands)} prefix commands, {len(names)} slash commands")
