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


async def hud_message(embed, member, channel, *, module, headline, metrics=(), progress=None, rank_details=None, alt=None, image_only=False):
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
            if rank_details is not None:
                buf = await asyncio.to_thread(render_rank_hud, avatar, name=member.display_name,
                                              **rank_details)
            else:
                buf = await asyncio.to_thread(render_hud, avatar, module=module,
                                              name=member.display_name, headline=headline,
                                              metrics=metrics, progress=progress)
        result["file"] = discord.File(buf, filename="edith-hud.png",
                                      description=(alt or f"EDITH {module.lower()} status for {member.display_name}")[:1024])
        embed.set_image(url="attachment://edith-hud.png")
        embed.set_thumbnail(url=None)
        if image_only:
            # Complete accessible equivalent is provided in the attachment description.
            embed.clear_fields()
            embed.description = None
            embed.title = None
            embed.remove_author()
    except Exception:
        # A cosmetic feature must never stop a reward or notification.
        return {"embed": embed}
    return result


RANK_SIZE = (960, 328)


def render_rank_hud(avatar_bytes, *, name, rank, total, level, maximum, xp, needed,
                    messages, voice_minutes, multiplier, next_role, progress):
    """A complete landscape profile: no essential stats are relegated to the embed."""
    im = Image.new("RGB", RANK_SIZE, "#080D19")
    d = ImageDraw.Draw(im)
    cyan, pink, muted, white = "#22E6FF", "#FF43D0", "#A5BBD1", "#F4F9FF"
    d.polygon([(1,1),(931,1),(958,28),(958,326),(28,326),(1,299)],
              fill="#101A2A", outline="#36536D", width=2)
    # Subtle pattern and angular accents, away from the data.
    for y in range(22, 305, 22):
        d.line((17,y,943,y), fill="#142335", width=1)
    d.line((2,1,365,1), fill=cyan, width=5)
    d.line((730,326,958,326), fill=pink, width=5)
    d.line((938,30,938,101), fill=pink, width=3)
    d.polygon([(44,43),(189,43),(216,70),(216,215),(189,242),(44,242),(17,215),(17,70)],
              fill="#203448", outline=cyan, width=3)
    with Image.open(io.BytesIO(avatar_bytes)) as source:
        if source.width > 1024 or source.height > 1024:
            raise ValueError("Unexpected avatar dimensions")
        portrait = ImageOps.fit(source.convert("RGB"), (174,174))
    mask = Image.new("L", (174,174), 0)
    ImageDraw.Draw(mask).polygon([(16,0),(157,0),(173,16),(173,157),(157,173),(16,173),(0,157),(0,16)], fill=255)
    im.paste(portrait, (30,56), mask)
    d.line((46,247,188,247), fill=pink, width=3)
    d.text((117,268), "SERVER RANK", font=font(17), fill=muted, anchor="ma")
    rank_text, f = fit(d, f"#{rank:,} / {total:,}", 23, 190)
    d.text((117,290), rank_text, font=f, fill=white, anchor="ma")
    x = 244
    d.text((x,19), "EDITH // PROGRESSION", font=font(19), fill=cyan)
    member_name, f = fit(d, name, 27, 675)
    d.text((x,46), member_name, font=f, fill=white)
    d.text((x,79), f"LEVEL {level:02d} / {maximum}", font=font(43), fill=cyan)
    ratio = min(1.0, max(0.0, float(progress)))
    d.text((x,135), f"XP  {xp:,} / {needed:,}" if level < maximum else f"XP  {xp:,} · MAX LEVEL", font=font(22), fill=white)
    d.text((917,135), f"{int(ratio*100)}%", font=font(22), fill=cyan, anchor="ra")
    for i in range(24):
        sx = x + 28*i
        d.polygon([(sx,169),(sx+23,169),(sx+18,188),(sx-5,188)],
                  fill=cyan if i < int(ratio*24) else "#293D54")
    for i,(label,value) in enumerate((("MESSAGES",f"{messages:,}"),("VOICE TIME",f"{voice_minutes:,} min"),("XP BOOST",multiplier))):
        sx = x + i*230
        d.rectangle((sx,206,sx+212,263), fill="#18283B", outline="#304A63")
        d.text((sx+10,212), label, font=font(16), fill=muted)
        v,f=fit(d,value,25,193)
        d.text((sx+10,231), v, font=f, fill=white)
    d.text((x,282), "NEXT MILESTONE", font=font(16), fill=pink)
    perk, f=fit(d,next_role,23,470)
    d.text((x+196,277), perk, font=f, fill=white)
    buf=io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    buf.seek(0)
    return buf
