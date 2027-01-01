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


RANK_SIZE = (1200, 760)
WEEKLY_SIZE = (1200, 750)
INK, PANEL, BORDER = "#EAF5FF", "#121F31", "#284460"
CYAN, VIOLET, MUTED, GOLD = "#42E8FF", "#C69AFF", "#A6BDD3", "#FFD481"


def canvas(size):
    im=Image.new("RGB",size,"#080E19")
    d=ImageDraw.Draw(im)
    w,h=size
    for x in range(0,w,32):
        d.line((x,0,x,h),fill="#0E192A")
    for y in range(0,h,32):
        d.line((0,y,w,y),fill="#0E192A")
    d.line((0,2,350,2),fill=CYAN,width=5)
    d.line((w-240,h-3,w-1,h-3),fill=VIOLET,width=5)
    return im,d


def cell(d,xy,accent=BORDER):
    x,y,r,b=xy
    d.polygon([(x+10,y),(r,y),(r,b-10),(r-10,b),(x,b),(x,y+10)],
              fill=PANEL,outline=BORDER,width=1)
    d.line((x+12,y,r-12,y),fill=accent,width=2)


def line(d,xy,txt,size,maxwidth,fill=INK,anchor=None):
    t,f=fit(d,txt,size,maxwidth)
    d.text(xy,t,font=f,fill=fill,anchor=anchor)


def progress_bar(d,x,y,w,ratio,color):
    d.rounded_rectangle((x,y,x+w,y+9),radius=4,fill="#2A4058")
    fill=int(w*min(1,max(0,ratio)))
    if fill:
        d.rounded_rectangle((x,y,x+fill,y+9),radius=min(4,fill//2),fill=color)


def voice_text(minutes):
    return f"{minutes//60:,}h {minutes%60:02d}m" if minutes>=60 else f"{minutes:,} min"


def trend_chart(d,rect,trend):
    """Two independent labeled scales; gaps explicitly denote unavailable dates."""
    x,y,r,b=rect
    cell(d,rect)
    d.text((x+16,y+13),"ACTIVITY SIGNAL",font=font(20),fill=INK)
    d.text((r-16,y+13),"UTC · gaps = not tracked",font=font(17),fill=MUTED,anchor="ra")
    if not trend:
        d.text(((x+r)//2,(y+b)//2),"No activity history",font=font(25),fill=MUTED,anchor="mm")
        return
    # Two small multiples avoid implying message and minute scales are equal.
    chart_x=x+134; chart_r=r-22
    step=(chart_r-chart_x)/max(1,len(trend)-1)
    strip=(b-y-62)//2
    for ix,label,color,unit in ((1,"CHAT",CYAN,"msgs"),(2,"VOICE",VIOLET,"min")):
        top=y+39+(ix-1)*strip
        bottom=top+strip-7
        peak=max(1,max((row[ix] or 0) for row in trend))
        d.text((x+16,top+3),label,font=font(18),fill=color)
        line(d,(x+16,top+24),f"{peak:,} {unit}",16,108,MUTED)
        d.line((chart_x,bottom,chart_r,bottom),fill=BORDER,width=1)
        d.line((chart_x,top+3,chart_r,top+3),fill="#263A50")
        last=None
        for i,row in enumerate(trend):
            xx=round(chart_x+i*step)
            if row[ix] is None:
                d.line((xx,bottom-2,xx,bottom+2),fill=MUTED,width=2)
                last=None
                continue
            yy=round(bottom-(bottom-top-5)*row[ix]/peak)
            if last is not None:
                d.line((*last,xx,yy),fill=color,width=3)
            d.ellipse((xx-3,yy-3,xx+3,yy+3),fill=color)
            last=(xx,yy)
    for i in sorted({0,len(trend)//2,len(trend)-1}):
        d.text((round(chart_x+i*step),b-18),trend[i][0][5:],font=font(14),fill=MUTED,anchor="mt")


def render_rank_hud(avatar_bytes, *, name, rank, total, level, maximum, xp, needed,
                    messages, voice_minutes, multiplier, next_role, progress, activity=None):
    """Original landscape EDITH dashboard; combined rank remains the reward track."""
    im,d=canvas(RANK_SIZE)
    a=activity or {}
    # Identity header: deliberately separate from the progression and metrics.
    with Image.open(io.BytesIO(avatar_bytes)) as source:
        if source.width>1024 or source.height>1024:
            raise ValueError("Unexpected avatar dimensions")
        avatar=ImageOps.fit(source.convert("RGB"),(84,84))
    mask=Image.new("L",(84,84),0)
    ImageDraw.Draw(mask).polygon([(12,0),(72,0),(83,12),(83,72),(72,83),(12,83),(0,72),(0,12)],fill=255)
    d.polygon([(39,18),(103,18),(119,34),(119,98),(103,114),(39,114),(23,98),(23,34)],
              fill="#1B3448",outline=CYAN,width=2)
    im.paste(avatar,(29,24),mask)
    d.text((134,18),"EDITH / MEMBER TELEMETRY",font=font(19),fill=CYAN)
    line(d,(134,43),name,35,720)
    line(d,(134,85),f"@{a.get('username','')}  ·  {a.get('guild','')}",20,720,MUTED)
    d.text((1170,23),"ACCOUNT CREATED",font=font(16),fill=MUTED,anchor="ra")
    d.text((1170,43),a.get("created","Unknown"),font=font(22),fill=INK,anchor="ra")
    d.text((1170,74),"SERVER JOINED",font=font(16),fill=MUTED,anchor="ra")
    d.text((1170,94),a.get("joined","Unknown"),font=font(22),fill=INK,anchor="ra")

    cell(d,(24,130,1176,254),CYAN)
    d.text((42,142),"COMBINED LEVEL",font=font(18),fill=MUTED)
    d.text((42,165),f"{level:02d} / {maximum}",font=font(46),fill=CYAN)
    d.text((42,224),f"#{rank:,} / {total:,}  ·  {multiplier} XP",font=font(19),fill=INK)
    line(d,(334,148),f"XP  {xp:,} / {needed:,}" if level<maximum else "MAX LEVEL",26,630)
    d.text((1153,148),f"{int(progress*100)}%",font=font(25),fill=CYAN,anchor="ra")
    progress_bar(d,334,188,817,progress,CYAN)
    line(d,(334,208),f"NEXT: {next_role}",22,805,GOLD)

    # Source-specific ranks, activity, and new source XP tracks.
    for i,(title,color,key,lifetime,ix) in enumerate((
        ("MESSAGE",CYAN,"message",f"{messages:,} msgs",0),
        ("VOICE",VIOLET,"voice",voice_text(voice_minutes),1))):
        x=24+i*584; r=x+568
        cell(d,(x,268,r,482),color)
        d.text((x+16,281),title,font=font(23),fill=color)
        d.text((r-16,281),f"#{a.get(key+'_rank','—')}",font=font(30),fill=INK,anchor="ra")
        d.text((x+16,316),"TODAY",font=font(16),fill=MUTED)
        d.text((x+151,316),"7 DAYS",font=font(16),fill=MUTED)
        d.text((x+286,316),"14 DAYS",font=font(16),fill=MUTED)
        d.text((x+421,316),"LIFETIME",font=font(16),fill=MUTED)
        for j,n in enumerate((1,7,14)):
            v=a.get("periods",{}).get(n,(0,0))[ix]
            line(d,(x+16+j*135,339),f"{v:,}" if ix==0 else voice_text(v),24,126)
        line(d,(x+421,339),lifetime,24,130)
        d.line((x+16,374,r-16,374),fill=BORDER)
        t=a.get(key+"_track",dict(level=1,xp=0,needed=155,total_xp=0,progress=0))
        d.text((x+16,386),f"TRACK LVL {t['level']:02d}",font=font(21),fill=color)
        line(d,(r-16,387),f"{t['total_xp']:,} track XP",19,286,INK,anchor="ra")
        line(d,(x+16,415),f"{t['xp']:,} / {t['needed']:,} XP",19,530,MUTED)
        progress_bar(d,x+16,447,r-x-32,t["progress"],color)

    # Bottom strip: two top channels and a compact 14-day history plot.
    cell(d,(24,496,410,716),GOLD)
    d.text((40,510),"TOP CHANNELS",font=font(21),fill=INK)
    d.text((40,536),"14 days · visible channels only",font=font(17),fill=MUTED)
    tops=a.get("top_channels",[("No visible activity",0),("No visible activity",0)])
    for i,(name_,val) in enumerate(tops):
        y=573+i*62; color=(CYAN,VIOLET)[i]
        d.text((40,y),("CHAT" if i==0 else "VOICE"),font=font(16),fill=color)
        line(d,(40,y+20),name_,21,244)
        line(d,(393,y+20),f"{val:,} msgs" if i==0 else voice_text(val),20,130,INK,anchor="ra")
    trend_chart(d,(426,496,1176,716),a.get("trend",[]))
    line(d,(24,732),f"History since {a.get('tracked_since','activation')} UTC · eligible chat & voice · track XP is separate from milestone XP.",19,1150,MUTED)
    buf=io.BytesIO(); im.save(buf,format="PNG",optimize=True); buf.seek(0)
    return buf


def render_weekly_hud(name,stats):
    im,d=canvas(WEEKLY_SIZE)
    d.text((24,20),"EDITH / WEEKLY SIGNAL",font=font(20),fill=CYAN)
    line(d,(24,44),name,36,760)
    d.text((1174,25),f"{stats['start']} - {stats['end']} UTC",font=font(21),fill=INK,anchor="ra")
    for i,(label,value,color) in enumerate((
        ("ACTIVE MEMBERS",f"{stats['active']:,}",GOLD),("MESSAGES",f"{stats['messages']:,}",CYAN),
        ("VOICE TIME",voice_text(stats["voice_minutes"]),VIOLET))):
        x=24+i*389
        cell(d,(x,102,x+374,181),color)
        d.text((x+15,113),label,font=font(17),fill=MUTED)
        line(d,(x+15,137),value,31,342,color)
    for i,(key,label,idx,color) in enumerate((
        ("chat_top","MESSAGE LEADERS",2,CYAN),("voice_top","VOICE LEADERS",3,VIOLET))):
        x=24+i*584; r=x+568
        cell(d,(x,195,r,421),color)
        d.text((x+16,207),label,font=font(21),fill=color)
        if not stats[key]:
            d.text((x+16,247),"No recorded activity",font=font(24),fill=MUTED)
        for j,row in enumerate(stats[key]):
            y=240+j*34
            d.text((x+16,y),f"{j+1:02d}",font=font(22),fill=color)
            line(d,(x+61,y),row[1] or f"Member {row[0]}",23,330)
            line(d,(r-16,y),f"{row[idx]:,}" if idx==2 else voice_text(row[idx]),23,145,INK,anchor="ra")
    cell(d,(24,435,1176,491),GOLD)
    d.text((40,447),"TOP CHANNELS",font=font(19),fill=GOLD)
    for i,(name_,value) in enumerate(stats.get("top_channels",[("No visible activity",0),("No visible activity",0)])):
        x=244+i*460
        label=f"CHAT  {name_} · {value:,} msgs" if i==0 else f"VOICE  {name_} · {voice_text(value)}"
        line(d,(x,449),label,22,436,(CYAN,VIOLET)[i])
    trend_chart(d,(24,505,1176,710),stats["trend"])
    line(d,(24,725),f"History since {stats['tracked_since']} UTC · weekly totals, not lifetime · eligible activity only.",18,1150,MUTED)
    buf=io.BytesIO();im.save(buf,format="PNG",optimize=True);buf.seek(0)
    return buf


async def weekly_hud_message(embed,guild,channel,stats):
    result={"embed":embed}
    try:
        if not guild.me or not channel.permissions_for(guild.me).attach_files or _SLOTS.locked():
            return result
        async with _SLOTS:
            buf=await asyncio.to_thread(render_weekly_hud,guild.name,stats)
        alt=f"Weekly activity {stats['start']} to {stats['end']} UTC. {stats['active']} active members, {stats['messages']} messages, {stats['voice_minutes']} voice minutes. History since {stats['tracked_since']}."
        for key,idx,unit in (("chat_top",2,"messages"),("voice_top",3,"minutes")):
            alt+=" "+key.replace("_"," ")+": "+", ".join(f"{r[1][:40]} {r[idx]} {unit}" for r in stats[key])
        if "top_channels" in stats:
            alt+=". Top visible channels: "+", ".join(f"{n[:60]} ({v})" for n,v in stats["top_channels"])
        result["file"]=discord.File(buf,filename="edith-weekly.png",description=alt[:1024])
        embed.set_image(url="attachment://edith-weekly.png")
        embed.clear_fields()
        embed.description=None
        embed.title=None
    except Exception:
        return {"embed":embed}
    return result
