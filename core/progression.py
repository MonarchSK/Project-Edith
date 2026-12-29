"""Shared leveling rules used by chat, voice, bumps, giveaways and role setup."""
MAX_LEVEL = 100
LEGACY_MILESTONE_NAMES = frozenset({"Bronze Operative", "Silver Operative", "Gold Operative", "Mythic Pinnacle"})
MILESTONE_ROLES = {
    5: ("LVL 05 · Cadet", 0x7794A6),
    10: ("LVL 10 · Scout", 0x43A7C7),
    20: ("LVL 20 · Pathfinder", 0x22CFE8),
    30: ("LVL 30 · Sentinel", 0x3D85FF),
    40: ("LVL 40 · Vanguard", 0x5968EB),
    50: ("LVL 50 · Orion", 0x8662ED),
    60: ("LVL 60 · Nova", 0xB16CFF),
    70: ("LVL 70 · Eclipse", 0xDD65CE),
    80: ("LVL 80 · Nebula", 0xF083AC),
    90: ("LVL 90 · Apex", 0xF6B75D),
    100: ("LVL 100 · Ascendant", 0xFFD76B),
}

def xp_for_level(level: int) -> int:
    if level <= 0:
        return 0
    level = min(level, MAX_LEVEL)
    return 5 * level ** 2 + 50 * level + 100

def advance_level(level: int, xp: int, reward: int) -> tuple[int, int]:
    """Keep the existing XP curve and stored progress; cap only at level 100."""
    if level >= MAX_LEVEL:
        return level, xp
    xp += reward
    while level < MAX_LEVEL and xp >= xp_for_level(level):
        xp -= xp_for_level(level)
        level += 1
    if level == MAX_LEVEL:
        xp = xp_for_level(MAX_LEVEL)
    return level, xp
