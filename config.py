import os
from urllib.parse import urlsplit
from dotenv import load_dotenv

load_dotenv()


def get_env_int(key: str, default: int = 0) -> int:
    """Safely retrieves integer IDs from environment variables."""
    val = os.getenv(key, "").strip()
    if not val:
        return default
    try:
        result = int(val)
        if result < 0:
            raise ValueError
        return result
    except ValueError:
        raise ValueError(f"{key} must be a non-negative integer Discord ID") from None


# =====================================================================
# Discord Authentication & Database Configuration
# =====================================================================
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
DB_PATH = os.getenv("DB_PATH", "").strip() or "bot_database.db"
DEFAULT_PREFIX = os.getenv("BOT_PREFIX", "").strip() or "."
COMMAND_PREFIXES = tuple(dict.fromkeys((DEFAULT_PREFIX, ".", ";")))

# =====================================================================
# Primary Channel & Category Routing
# =====================================================================
LEGACY_GUILD_ID = get_env_int("LEGACY_GUILD_ID", 0)
# Central vault belongs to the operator; never configurable by a guild admin.
BACKUP_CHANNEL_ID = get_env_int("BACKUP_CHANNEL_ID", 0)
BACKUP_IMPORT_MESSAGE_ID = get_env_int("BACKUP_IMPORT_MESSAGE_ID", 0)
BACKUP_REQUIRE_RESTORE = os.getenv("BACKUP_REQUIRE_RESTORE", "0").strip().lower() in ("1", "true", "yes", "on")
OPERATOR_BACKUP_GUILD_ID = get_env_int("OPERATOR_BACKUP_GUILD_ID", 0)
COMMANDS_CHANNEL_ID = get_env_int("COMMANDS_CHANNEL_ID", 0)
AUDIT_LOGS_CHANNEL_ID = get_env_int("AUDIT_LOGS_CHANNEL_ID", 0)
ANNOUNCEMENT_CHANNEL_ID = get_env_int("ANNOUNCEMENT_CHANNEL_ID", 0)
CONFESSION_CHANNEL_ID = get_env_int("CONFESSION_CHANNEL_ID", 0)
TICKET_LOGS_CHANNEL_ID = get_env_int("TICKET_LOGS_CHANNEL_ID", 0)
BOT_ERRORS_CHANNEL_ID = get_env_int("BOT_ERRORS_CHANNEL_ID", 0)
WELCOME_CHANNEL_ID = get_env_int("WELCOME_CHANNEL_ID", 0)
TICKET_CATEGORY_ID = get_env_int("TICKET_CATEGORY_ID", 0)
AI_CHANNEL_ID = get_env_int("AI_CHANNEL_ID", 0)

# =====================================================================
# Staff Roles & Authority Permissions
# =====================================================================
DIRECTOR_ROLE_NAME = os.getenv("DIRECTOR_ROLE_NAME", "Director").strip()
MEMBER_ROLE_NAME = os.getenv("MEMBER_ROLE_NAME", "Member").strip()
LEVEL_UP_PING_ROLE_NAME = "Level Alerts"
BUMP_PING_ROLE_NAME = "Bump Pings"
REVIVE_ROLE_NAME = "Revive Pings"

# =====================================================================
# Assets, Graphics & Banners
# =====================================================================
def brand_banner_url():
    # Use a valid public deployment origin, otherwise the project's canonical asset host.
    origin = os.getenv("DASHBOARD_PUBLIC_URL", "").strip().rstrip("/")
    try:
        parsed = urlsplit(origin)
        if (parsed.scheme == "https" and parsed.hostname and not parsed.username
                and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment):
            return origin + "/assets/edith-banner.jpg"
    except ValueError:
        pass
    return "https://edith-uema.onrender.com/assets/edith-banner.jpg"

EDITH_BANNER_URL = brand_banner_url()
DEFAULT_ICON = "https://cdn.discordapp.com/emojis/853989392277569566.gif?quality=lossless"
TICKET_BANNER = EDITH_BANNER_URL
BDAY_BANNER = EDITH_BANNER_URL
CONFESSION_BANNER = EDITH_BANNER_URL
COLOR_BANNER = EDITH_BANNER_URL
WELCOME_BANNER = EDITH_BANNER_URL

LEVEL_UP_SOUND_FILE = os.getenv("LEVEL_UP_SOUND_FILE", "assets/levelup.mp3").strip()

# =====================================================================
# Palette Settings for Color Roles Studio
# =====================================================================
COLOR_PALETTE = {
    "Red": (0xFF2A2A, "🔴"),
    "Yellow": (0xFFDF00, "🟡"),
    "Green": (0x2ECC71, "🟢"),
    "Blue": (0x3498DB, "🔵"),
    "Pink": (0xFF69B4, "🌸"),
    "Orange": (0xFF7F00, "🟠"),
    "Violet": (0x8B5CF6, "🟣"),
    "Lavender": (0xB8A0EF, "🟣"),
    "Magenta": (0xD946EF, "🟣"),
    "Crimson": (0xDC143C, "🔴"),
    "Amber": (0xF59E0B, "🟡"),
    "Lime": (0xA3E635, "🟢"),
    "Teal": (0x14B8A6, "🟢"),
    "Cyan": (0x22D3EE, "🔵"),
    "Navy": (0x263C91, "🔵"),
    "Sky": (0x7DD3FC, "🔵"),
    "Silver": (0xBFC8D5, "⚪"),
    "Slate": (0x708090, "⚫"),
    "White": (0xFFFFFF, "⚪"),
    "Black": (0x080808, "⚫")
}

