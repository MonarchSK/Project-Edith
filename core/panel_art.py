"""Public, static-by-module landscape art. Never includes guild or member data."""
from functools import lru_cache
from io import BytesIO
from PIL import Image, ImageDraw
from core.member_hud import font, fit
from core.presentation import PANEL_COLORS, PANEL_LABELS
from core.progression import MILESTONE_ROLES


@lru_cache(maxsize=len(PANEL_LABELS))
def panel_art(module):
    if module not in PANEL_LABELS:
        raise KeyError(module)
    accent = f"#{PANEL_COLORS[module]:06X}"
    wide, height = 960, 290 if module == "levels" else 180
    im = Image.new("RGB", (wide,height), "#090F1D")
    d = ImageDraw.Draw(im)
    d.polygon([(1,1),(934,1),(958,25),(958,height-2),(25,height-2),(1,height-26)],
              fill="#101B2B", outline="#355168", width=2)
    for x in range(20, 950, 26):
        d.line((x,15,x,height-16), fill="#142337")
    for y in range(20,height-15,26):
        d.line((15,y,945,y), fill="#142337")
    d.line((1,1,310,1), fill=accent, width=5)
    d.line((690,height-2,958,height-2), fill="#FF43D0", width=5)
    if module == "levels":
        d.text((30,18), "EDITH // RANK MILESTONES", font=font(29), fill=accent)
        for i,(level,(name,col)) in enumerate(MILESTONE_ROLES.items()):
            c,r=i%4,i//4
            x,y=30+c*229,63+r*70
            d.rectangle((x,y,x+212,y+61), fill="#17273A", outline=f"#{col:06X}", width=2)
            d.text((x+11,y+5),f"LVL {level:02d}", font=font(17), fill=accent)
            v,f=fit(d,name.split(" · ",1)[-1],25,194)
            d.text((x+11,y+29),v,font=f,fill="#F4F9FF")
    else:
        # Original angular signature symbol, matching the member HUD's geometry.
        d.polygon([(46,26),(138,26),(165,53),(165,127),(138,154),(46,154),(19,127),(19,53)],
                  fill="#182C41", outline=accent, width=3)
        d.line((48,52,130,52), fill=accent, width=10)
        d.line((48,88,111,88), fill=accent, width=10)
        d.line((48,124,130,124), fill=accent, width=10)
        d.line((147,43,147,68), fill="#FF43D0", width=3)
        d.text((200,31), "EDITH 2.0 //", font=font(24), fill=accent)
        label,f=fit(d,PANEL_LABELS[module].upper(),51,720)
        d.text((198,69),label,font=f,fill="#E9F8FF")
        d.line((200,140,650,140), fill=accent, width=3)
        d.line((658,140,915,140), fill="#FF43D0", width=2)
        for x in range(828,913,17):
            d.polygon([(x,31),(x+12,31),(x+6,46),(x-6,46)], fill=accent)
    buf=BytesIO()
    im.save(buf,format="PNG",optimize=True)
    return buf.getvalue()
