"""Discord UI for onboarding. Persistent custom IDs work after gateway restarts."""
import discord
from core.onboarding import RULES_VERSION


class RegistrationModal(discord.ui.Modal, title="Member registration"):
    preferred_name = discord.ui.TextInput(label="Preferred name (not legal name)", max_length=32)
    birthday = discord.ui.TextInput(label="Birthday (optional, DD/MM only)", placeholder="25/12 or leave blank", required=False,max_length=5)
    reason = discord.ui.TextInput(label="Why did you join?", placeholder="Keep it brief; no sensitive information.", style=discord.TextStyle.paragraph,max_length=300)

    def __init__(self,cog,guild_id,user_id):
        super().__init__(timeout=300)
        self.cog=cog
        self.guild_id=guild_id
        self.user_id=user_id

    async def on_submit(self,interaction):
        if interaction.user.id!=self.user_id or (interaction.guild_id is not None and interaction.guild_id!=self.guild_id):
            return await interaction.response.send_message("This form is not yours.",ephemeral=True)
        await interaction.response.defer(ephemeral=True,thinking=True)
        await self.cog.submit_onboarding(interaction,self.guild_id,self.preferred_name.value,
                                         self.birthday.value,self.reason.value)


class OnboardingButton(discord.ui.DynamicItem[discord.ui.Button],
                       template=rf"edith:onboard:{RULES_VERSION}:(?P<guild>[0-9]+):(?P<user>[0-9]+)"):
    def __init__(self,guild_id,user_id=0):
        super().__init__(discord.ui.Button(label="Accept rules & register",
            style=discord.ButtonStyle.primary,
            custom_id=f"edith:onboard:{RULES_VERSION}:{guild_id}:{user_id}"))
        self.guild_id=guild_id
        self.user_id=user_id

    @classmethod
    async def from_custom_id(cls,interaction,item,match):
        return cls(int(match["guild"]),int(match["user"]))

    async def callback(self,interaction):
        if (self.user_id and self.user_id!=interaction.user.id
                or (interaction.guild_id is not None and interaction.guild_id!=self.guild_id)
                or (not self.user_id and interaction.guild_id!=self.guild_id)):
            return await interaction.response.send_message("This registration is not yours.",ephemeral=True)
        cog=interaction.client.get_cog("Welcome")
        guild=interaction.client.get_guild(self.guild_id)
        if not cog or not guild or await cog.onboarding_mode(guild.id)=="off":
            return await interaction.response.send_message("Registration is unavailable in this server.",ephemeral=True)
        await interaction.response.send_modal(RegistrationModal(cog,self.guild_id,interaction.user.id))


def onboarding_view(guild_id,user_id=0):
    view=discord.ui.View(timeout=None)
    view.add_item(OnboardingButton(guild_id,user_id))
    return view
