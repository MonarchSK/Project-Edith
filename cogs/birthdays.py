import random
from datetime import datetime, date, time, timezone
import discord
from discord import app_commands
from discord.ext import commands, tasks
import config
from core.routing import configured_channel

RANDOM_BIRTHDAY_WISHES = [
    "Wishing you a year filled with happiness, health, and endless success! Have an amazing birthday! 🎂🎉",
    "May your day be as bright, joyful, and wonderful as you are! Happy Birthday! ✨🎈",
    "Another year older, wiser, and more incredible! Enjoy every moment of your special day! 🥳🍰",
    "Sending you warm smiles and the best vibes on your birthday! Have a blast! 🎊🎁",
    "May all your dreams and wishes come true this year. Happy Birthday to a valued member! 🌟🎂",
    "Cheers to another full trip around the sun! Hope your day is filled with cake and celebration! 🎈🥂",
    "Wishing you joy, great company, and lots of memorable moments today. Happy Birthday! 🎉💖",
    "May your upcoming year bring new opportunities, great memories, and lots of laughter! 🍰🎁",
    "Happy Birthday! Thank you for being such an awesome part of our server community! 🥳✨",
    "Here’s to celebrating you today! Eat plenty of cake and enjoy your special day to the fullest! 🎂🎊"
]


def get_days_until(day: int, month: int) -> int:
    today = datetime.now(timezone.utc).date()
    try:
        target_this_year = date(today.year, month, day)
    except ValueError:
        target_this_year = date(today.year, month, 28)

    if target_this_year >= today:
        return (target_this_year - today).days
    else:
        try:
            target_next_year = date(today.year + 1, month, day)
        except ValueError:
            target_next_year = date(today.year + 1, month, 28)
        return (target_next_year - today).days


class CleanBirthdayModal(discord.ui.Modal, title="Register Your Birthday"):
    day = discord.ui.TextInput(
        label="Day of Birth (1-31)",
        placeholder="e.g. 15",
        min_length=1,
        max_length=2,
        required=True
    )
    month = discord.ui.TextInput(
        label="Month of Birth (1-12)",
        placeholder="e.g. 8 for August",
        min_length=1,
        max_length=2,
        required=True
    )

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        try:
            d = int(self.day.value.strip())
            m = int(self.month.value.strip())
        except ValueError:
            await interaction.followup.send("❌ Day and month must be numbers.", ephemeral=True)
            return

        if not (1 <= d <= 31 and 1 <= m <= 12):
            await interaction.followup.send("❌ Please enter a valid day (1-31) and month (1-12).", ephemeral=True)
            return

        try:
            date(2024, m, d)
        except ValueError:
            await interaction.followup.send("❌ That day does not exist in the selected month.", ephemeral=True)
            return

        user_name = interaction.user.display_name
        try:
            await self.cog.save_birthday(interaction.guild_id, interaction.user.id, user_name, d, m)
            days_left = get_days_until(d, m)
            countdown_text = "🎉 **Your birthday is TODAY!**" if days_left == 0 else f"**{days_left}** days remaining"

            await interaction.followup.send(
                f"✅ **Birthday Registered!**\n"
                f"• **Member:** {interaction.user.mention}\n"
                f"• **Date:** `{d:02d}/{m:02d}`\n"
                f"• **Countdown:** {countdown_text}",
                ephemeral=True
            )
        except Exception as e:
            print(f"[SAVE BDAY ERROR] {e}")
            await interaction.followup.send(f"⚠️ Failed to save birthday: `{e}`", ephemeral=True)


class MasterSetModal(discord.ui.Modal):
    def __init__(self, cog, target_member: discord.Member):
        super().__init__(title=f"Set Birthday: {target_member.name[:16]}")
        self.cog = cog
        self.target_member = target_member

        self.day = discord.ui.TextInput(
            label="Day (1-31)",
            placeholder="e.g. 24",
            min_length=1,
            max_length=2,
            required=True
        )
        self.month = discord.ui.TextInput(
            label="Month (1-12)",
            placeholder="e.g. 10",
            min_length=1,
            max_length=2,
            required=True
        )
        self.add_item(self.day)
        self.add_item(self.month)

    async def on_submit(self, interaction: discord.Interaction):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Administrators only.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        try:
            d = int(self.day.value.strip())
            m = int(self.month.value.strip())
        except ValueError:
            await interaction.followup.send("❌ Values must be numbers.", ephemeral=True)
            return

        if not (1 <= d <= 31 and 1 <= m <= 12):
            await interaction.followup.send("❌ Invalid date values.", ephemeral=True)
            return

        try:
            date(2024, m, d)
        except ValueError:
            await interaction.followup.send("❌ That day does not exist in the selected month.", ephemeral=True)
            return

        try:
            await self.cog.save_birthday(interaction.guild_id, self.target_member.id, self.target_member.display_name, d, m)
            days_left = get_days_until(d, m)

            await interaction.followup.send(
                f"✅ **Birthday Added for {self.target_member.mention}!**\n"
                f"• **Date:** `{d:02d}/{m:02d}`\n"
                f"• **Days Left:** **{days_left}** days",
                ephemeral=True
            )
        except Exception as e:
            print(f"[MASTER SAVE ERROR] {e}")
            await interaction.followup.send(f"⚠️ Failed to save birthday: `{e}`", ephemeral=True)


class DirectorMemberSelect(discord.ui.UserSelect):
    def __init__(self, cog):
        super().__init__(
            placeholder="Choose a member to set/update their birthday...",
            min_values=1,
            max_values=1,
            custom_id="bday_director_select"
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Administrators only.",ephemeral=True)
            return
        try:
            selected_user = self.values[0]
            member = interaction.guild.get_member(selected_user.id) or selected_user
            await interaction.response.send_modal(MasterSetModal(self.cog, member))
        except Exception as e:
            print(f"[MEMBER SELECT ERROR] {e}")
            if not interaction.response.is_done():
                await interaction.response.send_message(f"⚠️ Error: `{e}`", ephemeral=True)


class DirectorTriggerSelect(discord.ui.UserSelect):
    def __init__(self, cog):
        super().__init__(
            placeholder="Choose a member to immediately trigger their birthday wish...",
            min_values=1,
            max_values=1,
            custom_id="bday_trigger_select"
        )
        self.cog = cog

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Administrators only.",ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            selected_user = self.values[0]
            member = interaction.guild.get_member(selected_user.id) or selected_user
            success, err_msg = await self.cog.dispatch_birthday_announcement(member.guild, member.id, member.display_name)
            if success:
                await interaction.followup.send(f"🎉 Successfully triggered birthday announcement for {member.mention}!", ephemeral=True)
            else:
                await interaction.followup.send(f"⚠️ Failed to send announcement: {err_msg}", ephemeral=True)
        except Exception as e:
            print(f"[TRIGGER SELECT ERROR] {e}")
            await interaction.followup.send(f"⚠️ Error: `{e}`", ephemeral=True)


class MasterActionView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=120)
        self.cog = cog

    @discord.ui.button(label="Set / Update Member Birthday", style=discord.ButtonStyle.primary, emoji="✍️")
    async def btn_set_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Administrators only.",ephemeral=True)
            return
        view = discord.ui.View(timeout=120)
        view.add_item(DirectorMemberSelect(self.cog))
        await interaction.response.edit_message(content="Select a server member to set their birthday:", view=view)

    @discord.ui.button(label="Force Announce Wish", style=discord.ButtonStyle.success, emoji="📢")
    async def btn_trigger_wish(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Administrators only.",ephemeral=True)
            return
        view = discord.ui.View(timeout=120)
        view.add_item(DirectorTriggerSelect(self.cog))
        await interaction.response.edit_message(content="Select a member to immediately post their birthday celebration:", view=view)


class CleanBirthdayView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Set My Birthday",
        style=discord.ButtonStyle.primary,
        emoji="🎂",
        custom_id="bday_set_clean"
    )
    async def set_bday(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            await interaction.response.send_modal(CleanBirthdayModal(self.cog))
        except Exception as e:
            print(f"[MODAL LAUNCH ERROR] {e}")
            if not interaction.response.is_done():
                await interaction.response.send_message(f"⚠️ Failed to open modal: `{e}`", ephemeral=True)

    @discord.ui.button(
        label="Check Birthday",
        style=discord.ButtonStyle.secondary,
        emoji="📋",
        custom_id="bday_check_clean"
    )
    async def check_bday(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)

        try:
            if not self.cog.bot.db:
                await interaction.followup.send("⚠️ Database connection is still initializing. Please try again.", ephemeral=True)
                return

            await self.cog.bot.db.commit()

            async with self.cog.bot.db.execute("SELECT user_id, user_name, day, month FROM birthdays WHERE guild_id=?", (interaction.guild_id,)) as cursor:
                records = await cursor.fetchall()

            if not records:
                await interaction.followup.send("📅 No birthdays have been registered yet! Click **Set My Birthday** to be the first.", ephemeral=True)
                return

            enriched_list = []
            for uid, name, d, m in records:
                days = get_days_until(d, m)
                enriched_list.append((days, uid, name, d, m))

            enriched_list.sort(key=lambda x: x[0])

            embed = discord.Embed(
                title="📅 Server Birthday Directory",
                description="List of all registered birthdays sorted by upcoming dates:\n",
                color=discord.Color.blue()
            )

            lines = []
            for days, uid, name, d, m in enriched_list:
                if days == 0:
                    badge = "🎉 **TODAY!**"
                elif days == 1:
                    badge = "⏳ **Tomorrow!**"
                else:
                    badge = f"in **{days}** days"

                display_title = name or f"User {uid}"
                lines.append(f"• **{display_title}** (<@{uid}>) — `{d:02d}/{m:02d}` ({badge})")

            field_text = "\n".join(lines)
            if len(field_text) > 1024:
                parts = []
                current_part = ""
                for line in lines:
                    if len(current_part) + len(line) + 1 > 1000:
                        parts.append(current_part)
                        current_part = line + "\n"
                    else:
                        current_part += line + "\n"
                if current_part:
                    parts.append(current_part)

                for idx, part in enumerate(parts):
                    embed.add_field(name=f"Birthdays ({idx + 1}/{len(parts)})", value=part, inline=False)
            else:
                embed.add_field(name=f"Registered Members ({len(records)})", value=field_text, inline=False)

            embed.set_footer(text=f"Requested by {interaction.user.display_name} • Live Countdown")
            await interaction.followup.send(embed=embed, ephemeral=True)

        except Exception as e:
            print(f"[CHECK BDAY LIST ERROR] {e}")
            await interaction.followup.send(f"⚠️ Error retrieving birthdays: `{e}`", ephemeral=True)

    @discord.ui.button(
        label="Master Register",
        style=discord.ButtonStyle.danger,
        emoji="👑",
        custom_id="bday_master_clean"
    )
    async def master_override(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("⛔ Only Directors and Admins can use Master Register.", ephemeral=True)
            return

        try:
            await interaction.response.send_message(
                "👑 **Master Director Controls**\nChoose an action below to update a member or force an unannounced birthday celebration:",
                view=MasterActionView(self.cog),
                ephemeral=True
            )
        except Exception as e:
            print(f"[MASTER BUTTON ERROR] {e}")
            if not interaction.response.is_done():
                await interaction.response.send_message(f"⚠️ Error: `{e}`", ephemeral=True)


class Birthdays(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_view = CleanBirthdayView(self)
        self.last_announced_day = None
        self.check_birthdays.start()

    async def cog_load(self):
        self.bot.add_view(self.active_view)

    def cog_unload(self):
        self.check_birthdays.cancel()

    def trigger_auto_backup(self, trigger_user: str):
        backup_cog = self.bot.get_cog("DiscordMemoryBackup")
        if backup_cog and hasattr(backup_cog, "mark_dirty"):
            backup_cog.mark_dirty(reason=f"Birthday saved for {trigger_user}")

    async def save_birthday(self, guild_id: int, user_id: int, user_name: str, day: int, month: int):

        await self.bot.db.execute("""
            INSERT INTO birthdays (guild_id,user_id, user_name, day, month)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id,user_id) DO UPDATE SET
                user_name = excluded.user_name,
                day = excluded.day,
                month = excluded.month
        """, (guild_id,user_id, user_name, day, month))
        await self.bot.db.commit()

        self.trigger_auto_backup(user_name)

    async def dispatch_birthday_announcement(self, guild, user_id: int, user_name: str) -> tuple[bool, str]:
        channel = await configured_channel(self.bot, guild, "announcements")
        if not channel:
            return False, "Configure an announcement channel for this server first."

        random_wish = random.choice(RANDOM_BIRTHDAY_WISHES)
        embed = discord.Embed(
            title="🎉 Happy Birthday!",
            description=f"Happy Birthday to **{user_name}** (<@{user_id}>)!",
            color=discord.Color.gold()
        )
        embed.add_field(
            name="A Special Birthday Wish For You",
            value=f"> *\"{random_wish}\"*",
            inline=False
        )
        try:
            await channel.send(content=f"🎂 <@{user_id}>", embed=embed)
            return True, ""
        except Exception as e:
            return False, f"Failed to send message: {e}"

    async def create_panel_embed(self, guild) -> discord.Embed:
        embed = discord.Embed(
            title="🎂 Register your birthday",
            description="Select an option below to register your birthday or view the full list with countdowns.",
            color=discord.Color.from_rgb(235, 69, 158)
        )
        if getattr(config, "BDAY_BANNER", None):
            embed.set_image(url=config.BDAY_BANNER)

        roster_lines = []
        try:
            async with self.bot.db.execute("SELECT user_id, user_name, day, month FROM birthdays WHERE guild_id=?", (guild.id,)) as cursor:
                records = await cursor.fetchall()
                if records:
                    enriched = []
                    for r in records:
                        days = get_days_until(r[2], r[3])
                        enriched.append((days, r[0], r[1], r[2], r[3]))
                    enriched.sort(key=lambda x: x[0])

                    for days, uid, name, d, m in enriched[:5]:
                        badge = "🎉 Today!" if days == 0 else f"in {days} days"
                        roster_lines.append(f"• **{name or 'Member'}** (<@{uid}>) — `{d:02d}/{m:02d}` ({badge})")
        except Exception:
            pass

        if roster_lines:
            embed.add_field(name="Upcoming Birthdays", value="\n".join(roster_lines), inline=False)

        embed.set_footer(text="Click 'Check Birthday' to see all member countdowns")
        return embed

    @tasks.loop(time=time(hour=0, minute=0, tzinfo=timezone.utc))
    async def check_birthdays(self):
        now = datetime.now(timezone.utc)
        today_key = (now.year, now.month, now.day)

        if self.last_announced_day == today_key:
            return

        if not hasattr(self.bot, "db") or not self.bot.db:
            return

        async with self.bot.db.execute(
            "SELECT guild_id,user_id, user_name FROM birthdays WHERE day = ? AND month = ?",
            (now.day, now.month)
        ) as cursor:
            celebrants = await cursor.fetchall()

        if celebrants:
            for guild_id,uid,name in celebrants:
                guild = self.bot.get_guild(guild_id)
                if guild and guild.get_member(uid):
                    await self.dispatch_birthday_announcement(guild,uid,name)
            self.last_announced_day = today_key

    @check_birthdays.before_loop
    async def before_check(self):
        await self.bot.wait_until_ready()

    @commands.command(name="trigger_birthday")
    @commands.has_permissions(administrator=True)
    async def prefix_manual_trigger(self, ctx: commands.Context, member: discord.Member):
        """Manually trigger a birthday announcement: .trigger_birthday @User"""
        success, err = await self.dispatch_birthday_announcement(member.guild, member.id, member.display_name)
        if success:
            await ctx.send(f"✅ Successfully triggered birthday announcement for {member.mention}.")
        else:
            await ctx.send(f"❌ Failed to trigger announcement: `{err}`")

    @app_commands.command(name="trigger_birthday", description="Manually trigger a birthday announcement for a member.")
    @app_commands.describe(member="The member whose birthday announcement should be posted.")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_manual_trigger(self, interaction: discord.Interaction, member: discord.Member):
        await interaction.response.defer(ephemeral=True)
        success, err = await self.dispatch_birthday_announcement(member.guild, member.id, member.display_name)
        if success:
            await interaction.followup.send(f"✅ Successfully triggered birthday announcement for {member.mention}!", ephemeral=True)
        else:
            await interaction.followup.send(f"❌ Failed to trigger announcement: `{err}`", ephemeral=True)

    @commands.command(name="birthday_panel")
    @commands.has_permissions(administrator=True)
    async def prefix_panel(self, ctx: commands.Context):
        embed = await self.create_panel_embed(ctx.guild)
        try:
            await ctx.message.delete()
        except Exception:
            pass
        await ctx.channel.send(embed=embed, view=self.active_view)

    @app_commands.command(name="birthday_panel", description="Deploy the clean Birthday Panel.")
    @app_commands.checks.has_permissions(administrator=True)
    async def slash_panel(self, interaction: discord.Interaction):
        embed = await self.create_panel_embed(interaction.guild)
        await interaction.channel.send(embed=embed, view=self.active_view)
        await interaction.response.send_message("Birthday panel deployed.", ephemeral=True)


async def setup(bot):
    await bot.add_cog(Birthdays(bot))

