"""Optional web dashboard lifecycle and an administrator-only link command."""
from discord import app_commands,AllowedMentions
from discord.ext import commands
from dashboard.auth import DashboardConfig
from dashboard.webapp import Dashboard


class WebDashboard(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.service=None

    async def cog_load(self):
        config=DashboardConfig.from_env()
        if not config.enabled:
            return
        if self.bot.application_id and str(self.bot.application_id)!=config.client_id:
            print("[DASHBOARD] Application ID mismatch; dashboard disabled.")
            return
        service=Dashboard(self.bot,config)
        try:
            await service.start()
            self.service=service
            print("[DASHBOARD] Listening; OAuth is required.")
        except Exception as exc:
            print(f"[DASHBOARD] Startup failed: {type(exc).__name__}")

    async def cog_unload(self):
        if self.service:
            await self.service.close()

    @commands.hybrid_command(name="dashboard",description="Get the EDITH administrator web dashboard link.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.default_permissions(administrator=True)
    async def dashboard(self,ctx):
        if not ctx.guild or not ctx.author.guild_permissions.administrator:
            return
        if not self.service:
            return await ctx.send("The web dashboard is not enabled on this bot's hosting service.",
                ephemeral=True,allowed_mentions=AllowedMentions.none())
        await ctx.send(f"EDITH Dashboard: {self.service.config.public_url}/servers",
            ephemeral=True,allowed_mentions=AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(WebDashboard(bot))
