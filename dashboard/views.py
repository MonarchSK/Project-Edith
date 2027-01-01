"""Small server-rendered UI. All account, guild, channel and database strings are escaped."""
from datetime import datetime,timezone
from html import escape
import discord
import config
from core.routing import CHANNEL_FIELDS, private_log_channel
from . import legal

TABS={"overview":"Overview","general":"General","channels":"Channels","staff":"Staff & roles",
      "automod":"AutoMod","ai":"AI assistant","giveaways":"Giveaways","activity":"Activity"}
CHANNEL_LABELS={"commands":"Bot commands","errors":"Bot errors","audit":"Audit log",
    "announcements":"Announcements","confessions":"Confessions","ticket_logs":"Ticket archive",
    "welcome":"Welcome","ticket_category":"Ticket category","bump":"Bump reminders",
    "ai":"AI chat","giveaways":"Giveaways"}
STAFF_LABELS={0:"No tier",1:"Trial Moderator",2:"Moderator",3:"Head Moderator",4:"Authority",5:"Director / Admin"}


def e(value):
    return escape(str(value),quote=True)


def timestamp(value):
    return datetime.fromtimestamp(value,timezone.utc).strftime("%d %b %Y · %H:%M UTC") if value else "Not recorded"


def page(title,body,session=None,sidebar=""):
    account=""
    if session:
        account=f'<div class="account"><span>{e(session.name)}</span><form method="post" action="/logout"><input type="hidden" name="csrf" value="{e(session.csrf)}"><button class="secondary small" type="submit">Sign out</button></form></div>'
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#070d18"><title>{e(title)} · EDITH Dashboard</title><link rel="stylesheet" href="/assets/dashboard.css"></head>
<body><a href="#main" class="skip">Skip to content</a><header class="topbar"><a class="brand" href="/servers">EDITH<span> // Control Center</span></a>{account}</header>
<div class="layout{' with-sidebar' if sidebar else ''}">{sidebar}<main id="main">{body}</main></div>
<footer class="legal-footer"><a href="/terms">Terms of Service</a><a href="/privacy">Privacy Policy</a></footer>
</body></html>'''


def legal_page(kind):
    if kind == "terms":
        title, body = "Terms of Service", legal.terms_body()
    elif kind == "privacy":
        title, body = "Privacy Policy", legal.privacy_body()
    else:
        raise ValueError("Unknown legal page")
    return page(title, f'<article class="panel legal-page"><h1>{e(title)}</h1>'
                f'<p>EDITH 2.0 · Last updated {e(legal.LAST_UPDATED)}</p>{body}</article>')


def login(error=""):
    notice=f'<p class="notice error">{e(error)}</p>' if error else ""
    return page("Sign in",f'''<section class="login"><div class="login-card"><img class="login-art" src="/assets/edith-banner.jpg" alt="EDITH 2.0"><div class="login-content"><h1>Server control center</h1><p>Configure EDITH, manage settings and review activity. Discord administrators only.</p>
{notice}<a class="primary" href="/login">Continue with Discord</a></div></div></section>''')


def chooser(session,guilds):
    if guilds:
        cards="".join(f'''<a class="server-card panel" href="/servers/{g.id}">
<div class="server-initial">{e((g.name or "?")[:2].upper())}</div><div><h2>{e(g.name)}</h2>
<p>{e(g.member_count if g.member_count is not None else "Unknown")} members</p></div><span class="card-action">Open dashboard →</span></a>''' for g in guilds)
    else:
        cards='<section class="panel empty"><h2>No accessible servers</h2><p>EDITH must be installed and you must hold Discord Administrator permission on the server.</p></section>'
    return page("Your servers",f'<div class="page-heading"><h1>Your servers</h1><p>Choose a server you administer.</p></div><div class="servers">{cards}</div>',session)


def nav(guild,tab):
    links="".join(f'<a href="/servers/{guild.id}?tab={key}"'+(' class="active" aria-current="page"' if key==tab else "")+f'>{e(label)}</a>' for key,label in TABS.items())
    return f'<aside><a class="back" href="/servers">← All servers</a><div class="guild"><div class="server-initial">{e((guild.name or "?")[:2].upper())}</div><span>{e(guild.name)}</span></div><nav aria-label="Server settings">{links}</nav></aside>'


def select(name,options,current):
    return f'<select name="{e(name)}" id="{e(name)}">'+ "".join(f'<option value="{e(v)}"'+(" selected" if str(v)==str(current) else "")+f'>{e(label)}</option>' for v,label in options)+'</select>'


def field(label,name,control,hint=""):
    detail=f'<p class="hint">{e(hint)}</p>' if hint else ""
    return f'<div class="field"><div><label for="{e(name)}">{e(label)}</label>{detail}</div>{control}</div>'


def form(guild,session,tab,fields):
    return f'''<form class="panel settings" action="/servers/{guild.id}/settings/{tab}" method="post">
<input type="hidden" name="csrf" value="{e(session.csrf)}">{fields}
<div class="form-footer"><button class="primary" type="submit">Save changes</button></div></form>'''


def channel_options(guild,key,current):
    expected=discord.CategoryChannel if key=="ticket_category" else discord.TextChannel
    opts=[("auto","Automatic / default"),("off","Not configured")]
    for c in guild.channels:
        if not isinstance(c,expected) or c.guild.id!=guild.id or c.id==config.BACKUP_CHANNEL_ID:
            continue
        if key in ("audit","errors","ticket_logs") and not private_log_channel(c,guild):
            continue
        opts.append((str(c.id),("#" if key!="ticket_category" else "")+c.name))
    if str(current) not in {v for v,_ in opts}:
        opts.append((str(current),"Unavailable selection — choose another"))
    return opts


def role_options(guild,current):
    opts=[("auto","Automatic / existing name")]
    opts.extend((str(r.id),r.name) for r in reversed(guild.roles) if not r.managed and not r.is_default())
    if str(current) not in {v for v,_ in opts}:
        opts.append((str(current),"Unavailable selection — choose another"))
    return opts


def overview(guild,settings,stats):
    members=guild.member_count if guild.member_count is not None else "—"
    cards=[("Members",members),("Ranked members",stats["ranked"]),("Verified bumps",stats["bumps"]),("Active giveaways",stats["giveaways"]),
        ("Warnings recorded",stats["warnings"]),("Open tickets",stats["tickets"]),("AI requests today",stats["ai_today"]),("Channels",len(guild.channels))]
    metric="".join(f'<div class="panel metric"><span>{e(label)}</span><strong>{e(f"{value:,}" if isinstance(value,int) else value)}</strong></div>' for label,value in cards)
    status=[("AutoMod",settings.get("automod_mode","off")),("Raid alerts","Enabled" if settings.get("anti_raid") else "Disabled"),
        ("AI assistant","Enabled" if settings.get("ai_enabled") else "Disabled")]
    statuses="".join(f'<div class="status-row"><span>{e(label)}</span><span class="status" data-state="{e(str(value).lower())}">{e(value)}</span></div>' for label,value in status)
    return f'''<div class="metrics">{metric}</div><div class="split"><section class="panel status-panel"><h2>Feature status</h2>{statuses}
    <a class="text-link" href="/servers/{guild.id}?tab=automod">Configure moderation →</a></section>
    <section class="panel status-panel"><h2>DISBOARD</h2><p class="muted">Next estimated bump</p><h3>{e(timestamp(stats["next_bump"]))}</h3>
    <p>Confirmed bumps are tracked by EDITH. Access remains administrator-controlled in Discord.</p>
    <a class="text-link" href="/servers/{guild.id}?tab=channels">Reminder channels →</a></section></div>'''


def general(guild,session,s):
    value='<input type="text" name="prefix" id="prefix" maxlength="8" placeholder="Default" value="'+e(s.get("prefix",""))+'">'
    return form(guild,session,"general",field("Custom prefix","prefix",value,"Leave empty to restore the default prefix. Slash commands are unaffected."))


def channels(guild,session,s):
    fields=""
    for key in CHANNEL_FIELDS:
        current="auto" if key not in s else "off" if s[key]==0 else str(s[key])
        hint="Must be private to ordinary members." if key in ("audit","errors","ticket_logs") else ""
        fields+=field(CHANNEL_LABELS[key],key,select(key,channel_options(guild,key,current),current),hint)
    return form(guild,session,"channels",fields)


def staff(guild,session,s):
    policy=s.get("staff_roles")
    fields=field("Staff policy","policy",select("policy",[("native","Native Discord permissions"),("mapped","Use assigned staff tiers")],"mapped" if policy is not None else "native"),
        "Tier mappings narrow EDITH command access; native permissions and Administrator override still apply.")
    for key,label in (("bump_role","Bump access role"),("revive_role","Revive notification role")):
        value=str(s[key]) if key in s else "auto"
        fields+=field(label,key,select(key,role_options(guild,value),value),"Choose an existing dedicated role. No Discord roles are created or assigned.")
    opts=[(str(k),v) for k,v in STAFF_LABELS.items()]
    rows=""
    mapping=policy or {}
    for role in reversed(guild.roles):
        if role.managed or role.is_default():
            continue
        key=f"role_{role.id}"
        rows+=field(role.name,key,select(key,opts,mapping.get(str(role.id),0)))
    return form(guild,session,"staff",fields+'<div class="subheading"><h2>Role tiers</h2><p>Only used when the mapped policy is selected.</p></div>'+rows)


def toggle(name,value):
    return select(name,[("off","Disabled"),("on","Enabled")],"on" if value else "off")


def automod(guild,session,s):
    fields=field("Message filtering","automod_mode",select("automod_mode",[("off","Off"),("monitor","Monitor only"),("enforce","Enforce")],s.get("automod_mode","off")),
        "Monitor logs detections without punishment. Enforce removes violations and records warnings.")
    for key,label,hint in [("anti_raid","Join raid alerts","Alert staff without automated mass punishment."),
        ("automod_invites","Discord invites","Detect invite links."),("automod_links","External links","Detect ordinary external links.")]:
        fields+=field(label,key,toggle(key,s.get(key,False)),hint)
    fields+='<div class="notice">Discord native AutoMod rules are unchanged. Configure custom terms and exemptions with /automod in Discord.</div>'
    return form(guild,session,"automod",fields)


def ai(guild,session,s,ai_state):
    ready,cap=ai_state
    fields=field("Server AI","ai_enabled",toggle("ai_enabled",s.get("ai_enabled",False)),"The operator must configure the API key and enable AI first.")
    modes=[("commands","Commands only"),("mentions","Commands and direct @EDITH mentions")]
    if s.get("ai_mode")=="chat":
        modes.append(("chat","Dedicated AI channel chat"))
    fields+=field("Interaction mode","ai_mode",select("ai_mode",modes,s.get("ai_mode","commands")),
        "Enable ordinary chat in Discord with /aiconfig mode chat; a privacy notice is required.")
    fields+=field("Temporary conversation memory","ai_memory",toggle("ai_memory",s.get("ai_memory",True)),"RAM only; expires after inactivity.")
    value=s.get("ai_daily_limit",cap)
    fields+=field("Server daily request limit","ai_daily_limit",f'<input type="number" id="ai_daily_limit" name="ai_daily_limit" min="1" max="{cap}" value="{e(value)}" required>',f"Operator maximum: {cap} requests per day.")
    status='Operator AI service ready.' if ready else 'Operator AI service disabled or not configured.'
    return '<div class="notice">'+e(status)+'</div>'+form(guild,session,"ai",fields)


def giveaways(guild,records):
    rows=""
    for g in records:
        if g["channel_id"] == config.BACKUP_CHANNEL_ID:
            continue
        channel=guild.get_channel(g["channel_id"])
        link=f'<a href="https://discord.com/channels/{guild.id}/{g["channel_id"]}/{g["message_id"]}" rel="noreferrer">Open in Discord ↗</a>' if channel else "Channel unavailable"
        rows+=f'<tr><td>{e(g["prize"])}</td><td><span class="status">{e(g["state"])}</span></td><td>{e(g["entries"])}</td><td>{e(g["winner_count"])}</td><td>{e(timestamp(g["ends_at"]))}</td><td>{link}</td></tr>'
    if not rows:
        rows='<tr><td colspan="6">No tracked giveaways.</td></tr>'
    return f'<section class="panel"><div class="section-head"><h2>Recent giveaways</h2><p>Host, end or reroll using EDITH in Discord.</p></div><div class="table-scroll"><table><thead><tr><th>Prize</th><th>Status</th><th>Entries</th><th>Winners</th><th>Deadline</th><th>Message</th></tr></thead><tbody>{rows}</tbody></table></div></section>'


def activity(guild,records):
    rows=""
    for r in records:
        member=guild.get_member(r["actor_id"])
        name=member.display_name if member else "Former or unavailable admin"
        rows+=f'<tr><td>{e(timestamp(r["changed_at"]))}</td><td>{e(name)}</td><td>{e(r["fields"].replace(",",", "))}</td></tr>'
    if not rows:
        rows='<tr><td colspan="3">No dashboard changes yet.</td></tr>'
    return f'<section class="panel"><div class="section-head"><h2>Recent dashboard changes</h2><p>Settings changes only; no message or ticket contents are shown.</p></div><div class="table-scroll"><table><thead><tr><th>Time</th><th>Administrator</th><th>Fields changed</th></tr></thead><tbody>{rows}</tbody></table></div></section>'


def server_page(session,guild,tab,s,stats,records,changes,ai_state,notice="",error=False):
    render={"overview":lambda:overview(guild,s,stats),"general":lambda:general(guild,session,s),
        "channels":lambda:channels(guild,session,s),"staff":lambda:staff(guild,session,s),
        "automod":lambda:automod(guild,session,s),"ai":lambda:ai(guild,session,s,ai_state),
        "giveaways":lambda:giveaways(guild,records),"activity":lambda:activity(guild,changes)}
    banner=f'<div class="notice{" error" if error else ""}" role="status">{e(notice)}</div>' if notice else ""
    body=f'<div class="page-heading"><h1>{e(TABS[tab])}</h1><p>{e(guild.name)}</p></div>{banner}{render[tab]()}'
    return page(TABS[tab],body,session,nav(guild,tab))
