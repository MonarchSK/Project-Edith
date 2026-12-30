"""Optional, compact runtime HUD art. No storage, external image service or user tracking."""
import asyncio
import io
import discord
from PIL import Image, ImageDraw, ImageFont, ImageOps

# A small raster is quick to generate and fits mobile Discord messages.
SIZE = (760, 204)
ACCENTS = {"PROGRESSION": "#22E6FF", "DISBOARD": "#00F5C4", "BIRTHDAY": "#FF43D0"}
BG = "#080D19"
_SLOTS = asyncio.Semaphore(4)


def font(size):
    # Pillow's bundled font works on Render even without system fonts.
    return ImageFont.load_default(size=size)


def fit(draw, text, size, max_width):
    text = " ".join(str(text).split())[:100]
    f = font(size)
    if draw.textlength(text, font=f) <= max_width:
        return text, f
    while text and draw.textlength(text + "…", font=f) > max_width:
        text = text[:-1]
    return text + "…", f


def render_hud(avatar_bytes, *, module, name, headline, metrics=(), progress=None):
    """Render bounded, caller-supplied status data; accessible text lives in the embed."""
    accent = ACCENTS.get(module, "#22E6FF")
    im = Image.new("RGB", SIZE, BG)
    d = ImageDraw.Draw(im)
    # Dark circuit trace texture with sharp, cut-corner panel framing.
    for x in range(0, SIZE[0], 24):
        d.line((x, 0, x, SIZE[1]), fill="#101A2B")
    for y in range(0, SIZE[1], 24):
        d.line((0, y, SIZE[0], y), fill="#101A2B")
    d.polygon([(0,0),(738,0),(759,21),(759,203),(22,203),(0,181)], fill="#111B2C", outline="#314D68", width=2)
    d.line((0, 0, 286, 0), fill=accent, width=4)
    d.line((620, 203, 759, 203), fill="#FF43D0", width=4)
    d.line((739, 27, 739, 76), fill="#FF43D0", width=3)
    d.line((15, 52, 15, 152), fill=accent, width=2)
    with Image.open(io.BytesIO(avatar_bytes)) as source:
        if source.width > 1024 or source.height > 1024:
            raise ValueError("Unexpected avatar dimensions")
        portrait = ImageOps.fit(source.convert("RGB"), (132, 132))
    mask = Image.new("L", (132, 132), 0)
    ImageDraw.Draw(mask).polygon([(17,0),(115,0),(131,17),(131,115),(115,131),(17,131),(0,115),(0,17)], fill=255)
    d.polygon([(39,25),(147,25),(170,48),(170,156),(147,179),(39,179),(16,156),(16,48)], fill="#1B3448", outline=accent, width=3)
    im.paste(portrait, (27,36), mask)
    d.line((38, 182, 148, 182), fill="#FF43D0", width=2)
    d.text((192, 17), f"EDITH // {module}", font=font(18), fill=accent)
    caption, f = fit(d, name, 22, 528)
    d.text((192, 44), caption, font=f, fill="#EAF6FF")
    label, f = fit(d, headline, 38, 530)
    d.text((191, 72), label, font=f, fill=accent)
    if progress is not None:
        ratio = min(1.0, max(0.0, float(progress)))
        for i in range(20):
            x = 193 + 24*i
            d.polygon([(x, 130),(x+19,130),(x+15,145),(x-4,145)],
                      fill=accent if i < int(ratio*20) else "#263A50")
        d.text((725, 129), f"{int(ratio*100)}%", font=font(16), fill="#EAF6FF", anchor="ra")
        y = 153
    else:
        y = 132
    for i, (label, value) in enumerate(tuple(metrics)[:3]):
        x = 192 + i*175
        d.text((x, y), str(label)[:22].upper(), font=font(13), fill="#9AB5CE")
        val, f = fit(d, value, 22, 166)
        d.text((x, y+20), val, font=f, fill="#F0F7FF")
    buffer = io.BytesIO()
    im.save(buffer, format="PNG", optimize=True)
    buffer.seek(0)
    return buffer


async def hud_message(embed, member, channel, *, module, headline, metrics=(), progress=None):
    """Return normal embed kwargs on missing permissions, CDN failure or rendering error."""
    result = {"embed": embed}
    try:
        guild = getattr(channel, "guild", None)
        if not guild or not guild.me or not channel.permissions_for(guild.me).attach_files:
            return result
        asset = getattr(member, "display_avatar", None)
        if not isinstance(asset, discord.Asset):
            return result
        # Skip the cosmetic work under load, rather than queueing and delaying commands.
        if _SLOTS.locked():
            return result
        async with _SLOTS:
            # Only fetch the member's official Discord avatar, not arbitrary external URLs.
            avatar = await asyncio.wait_for(asset.replace(size=128, format="png").read(), timeout=1.5)
            if len(avatar) > 1024 * 1024:
                return result
            buf = await asyncio.to_thread(render_hud, avatar, module=module,
                                          name=member.display_name, headline=headline,
                                          metrics=metrics, progress=progress)
        result["file"] = discord.File(buf, filename="edith-hud.png",
                                      description=f"EDITH {module.lower()} status for {member.display_name}"[:256])
        embed.set_image(url="attachment://edith-hud.png")
        embed.set_thumbnail(url=None)
    except Exception:
        # A cosmetic feature must never stop a reward or notification.
        return {"embed": embed}
    return result
