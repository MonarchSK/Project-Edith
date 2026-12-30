"""Owner-approved additive role provisioning and conservative, explicit role cleanup."""
import json
import secrets
import sqlite3
import time
from collections import defaultdict

import discord
from discord.ext import commands
import config
from core.onboarding import safe_member_role
from core.routing import dedicated_backup_guild, is_backup_channel, configured_channel
from core.security import STAFF_TIERS, manageable_role, safe_self_role, private_security_log
from core.progression import MILESTONE_ROLES, LEGACY_MILESTONE_NAMES
from core.role_hub import extra_role_specs, role_locks, safe_milestone_role

PROTECTED_NAMES = {"administrator", "mod", "head mod", "owner", "co-owner", "management",
                   "staff", "server booster", "nitro booster", "booster", "bots", "bot"}

def role_specs(guild):
    revive = "Chat Revive" if guild.id == config.LEGACY_GUILD_ID else config.REVIVE_ROLE_NAME
    specs = {config.MEMBER_ROLE_NAME: 0, config.BUMP_PING_ROLE_NAME: 0, revive: 0,
             config.LEVEL_UP_PING_ROLE_NAME: 0}
    specs.update({name: color for name,color in MILESTONE_ROLES.values()})
    specs.update({name: color for name,(color,_) in config.COLOR_PALETTE.items()})
    specs.update(extra_role_specs())
    specs.update({name: 0 for name in STAFF_TIERS})
    return {name: color for name,color in specs.items() if name}

def protected_names(guild):
    return {n.casefold() for n in (*role_specs(guild), *PROTECTED_NAMES, *LEGACY_MILESTONE_NAMES,
        "Chat Revive", config.REVIVE_ROLE_NAME, config.DIRECTOR_ROLE_NAME)}

def owner_request(ctx):
    return bool(ctx.guild and ctx.author.id == ctx.guild.owner_id
                and not dedicated_backup_guild(ctx.guild.id) and not is_backup_channel(ctx.channel))

def cleanup_eligible(role, guild, member_count, referenced, *, allow_assigned=False, retirement=False):
    name = role.name.casefold()
    return (manageable_role(role, guild) and role.tags is None
            and not role.permissions.value and not role.hoist and not role.mentionable
            and (member_count == 0 or (allow_assigned and isinstance(member_count,int) and member_count > 0)) and role.id not in referenced
            and (name not in protected_names(guild) or (retirement and name in {n.casefold() for n in LEGACY_MILESTONE_NAMES}))
            and (not retirement or name in {n.casefold() for n in LEGACY_MILESTONE_NAMES}) and not name.startswith("custom #")
            and not any(x in name for x in ("boost", "staff", "admin", "moderator", "director", "bot", "management")))

def fingerprint(role):
    return (role.id,role.name,role.position,role.color.value,role.permissions.value,role.hoist,role.mentionable)

def collect_ids(value, out):
    if isinstance(value, dict):
        for k,v in value.items():
            collect_ids(k,out); collect_ids(v,out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            collect_ids(item,out)
    elif not isinstance(value,bool) and (isinstance(value,int) or isinstance(value,str) and value.isdecimal()):
        out.add(int(value))

def raw_overwrite_ids(data):
    """Read raw permission references even for new channel types discord.py cannot construct."""
    if not isinstance(data,list):
        raise RuntimeError("Unrecognized guild channel response.")
    referenced=set()
    for channel in data:
        if not isinstance(channel,dict) or not isinstance(channel.get("permission_overwrites"),list):
            raise RuntimeError("Cannot verify channel permission overwrites.")
        for overwrite in channel["permission_overwrites"]:
            if not isinstance(overwrite,dict) or "id" not in overwrite:
                raise RuntimeError("Cannot verify channel overwrite target.")
            referenced.add(int(overwrite["id"]))
    return referenced

VIEW_CHANNEL=discord.Permissions(view_channel=True).value

def raw_role_overwrites(data,role_id):
    raw_overwrite_ids(data)  # reject incomplete or unrecognized channel permission data
    matches=[]
    for channel in data:
        for overwrite in channel["permission_overwrites"]:
            if int(overwrite["id"])==role_id:
                if int(overwrite.get("type",-1))!=0:
                    raise RuntimeError("Invalid role overwrite target.")
                matches.append((int(channel["id"]),int(overwrite["allow"]),int(overwrite["deny"])))
    return matches

async def channel_overwrite_refs(guild):
    try:
        channels=await guild.fetch_channels()
    except discord.InvalidData:
        # The same authenticated Discord endpoint used by fetch_channels, without
        # converting newly introduced channel types to unsupported SDK classes.
        # Missing/invalid overwrite data stops deletion; never rely on stale cache.
        return raw_overwrite_ids(await guild._state.http.get_all_guild_channels(guild.id))
    return {target.id for channel in channels for target in channel.overwrites}

def role_order_key(role):
    """Discord role hierarchy: position first, older ID higher on tied positions."""
    return (role.position,-role.id)

def rank_role_positions(roles):
    """Permute only existing milestone slots, preserving other roles' relative ordering."""
    ranked=[]
    for level,(name,_) in sorted(MILESTONE_ROLES.items()):
        matches=[r for r in roles if r.name==name]
        if len(matches)!=1:
            raise ValueError(f"Missing or ambiguous milestone: {name}")
        ranked.append(matches[0])
    slots=sorted(r.position for r in ranked)
    if len(set(slots))!=len(ranked) or not slots or slots[0]<=0:
        raise ValueError("Milestone positions are ambiguous.")
    return ranked,slots

def staff_ceiling(roles,guild,staff):
    protected={str(key) for key in (staff or {})}
    staff_names={n.casefold() for n in (*STAFF_TIERS,config.DIRECTOR_ROLE_NAME)}
    boundaries=[r.position for r in roles if r.id==guild.me.top_role.id
                or (not r.is_default() and (str(r.id) in protected or r.name.casefold() in staff_names
                    or (not r.managed and any(getattr(r.permissions,p,False)
                        for p in ("administrator","manage_roles","manage_guild","manage_messages","moderate_members","kick_members","ban_members")))))]
    return min(boundaries) if boundaries else 0

class RoleManager(commands.Cog):
    def __init__(self,bot):
        self.bot=bot
        self.locks=role_locks(bot)
        self.previews={}

    def mark_dirty(self):
        backup=self.bot.get_cog("DiscordMemoryBackup")
        if backup:
            backup.mark_dirty(reason="Role management")

    async def provision(self,guild):
        """Create missing roles; never delete, reorder, grant or change native privileges."""
        if dedicated_backup_guild(guild.id) or not guild.me or not guild.me.guild_permissions.manage_roles:
            return "Skipped: EDITH needs Manage Roles."
        async with self.locks[guild.id]:
            roles=await guild.fetch_roles()
            existing=defaultdict(list)
            for role in roles:
                existing[role.name.casefold()].append(role)
            mapping=await self.bot.guild_settings.get(guild.id,"staff_roles",{})
            mapping=dict(mapping or {})
            managed=await self.bot.guild_settings.get(guild.id,"edith_role_ids",[])
            managed=set(managed or [])
            created=[]; issues=[]
            updates={}
            # New staff placeholders first, then community roles below them.
            for name,color in sorted(role_specs(guild).items(),key=lambda item: item[0] not in STAFF_TIERS):
                key=name.casefold()
                if len(existing[key])>1:
                    issues.append(f"{name}: duplicate names")
                    continue
                # Respect an explicitly selected ping role even if its name differs.
                setting = "bump_role" if name==config.BUMP_PING_ROLE_NAME else "revive_role" if name in ("Chat Revive",config.REVIVE_ROLE_NAME) else None
                selected=await self.bot.guild_settings.get(guild.id,setting) if setting else None
                if selected is not None:
                    role=next((r for r in roles if r.id==selected),None)
                    if not role:
                        issues.append(f"{name}: selected role missing, use /securitypingrole")
                        continue
                elif existing[key]:
                    role=existing[key][0]
                else:
                    try:
                        role=await guild.create_role(name=name,permissions=discord.Permissions.none(),
                            color=discord.Color(color),mentionable=False,hoist=False,reason="EDITH owner-enabled role setup")
                    except discord.HTTPException:
                        issues.append(f"{name}: creation failed")
                        continue
                    roles.append(role); existing[key].append(role); created.append(name)
                if name in STAFF_TIERS:
                    if not role.managed and not role.is_default():
                        # Preserve explicit mappings; new staff roles have zero native permissions.
                        mapping.setdefault(str(role.id),STAFF_TIERS[name])
                    else:
                        issues.append(f"{name}: integration role preserved")
                    continue
                if str(role.id) in mapping:
                    issues.append(f"{name}: mapped staff role preserved")
                    continue
                if name==config.MEMBER_ROLE_NAME:
                    safe=safe_member_role(role,guild,mapping)
                elif name in {reward_name for reward_name,_ in MILESTONE_ROLES.values()}:
                    safe=await safe_milestone_role(self.bot,guild,role)
                else:
                    safe=safe_self_role(role,guild)
                    if setting=="bump_role" and not safe:
                        # Existing bump channel permissions are preserved, not auto-adopted.
                        issues.append(f"{name}: existing permissions preserved")
                if not safe:
                    issues.append(f"{name}: not safe/manageable; kept unchanged")
                    continue
                managed.add(role.id)
                if setting and selected is None:
                    updates[setting]=role.id
            # Keep assigned roles and existing mappings even when there is a conflict.
            updates.update(staff_roles=mapping,edith_role_ids=sorted(managed))
            await self.bot.guild_settings.set_many(guild.id,updates)
            self.mark_dirty()
            return f"Created {len(created)} · Preserved existing roles. " + ("Review: "+ "; ".join(dict.fromkeys(issues)) if issues else "Role setup complete.")

    async def startup(self,guild):
        if await self.bot.guild_settings.get(guild.id,"role_autosetup",False):
            result = await self.provision(guild)
            if config.LEGACY_GUILD_ID and guild.id == config.LEGACY_GUILD_ID:
                try:
                    await self.retire_legacy_levels(guild)
                except Exception as exc:
                    print(f"[LEVEL MIGRATION {guild.id}] stopped safely: {type(exc).__name__}")
                try:
                    await self.align_rank_roles(guild)
                except Exception as exc:
                    print(f"[RANK ALIGN {guild.id}] stopped safely: {type(exc).__name__} ({exc})")
            return result
        return "Disabled"

    async def align_rank_roles(self,guild):
        """Order earned rank roles in Chill-Verse without moving staff or changing channel grants."""
        if not config.LEGACY_GUILD_ID or guild.id!=config.LEGACY_GUILD_ID or dedicated_backup_guild(guild.id):
            return
        if not guild.me or not guild.me.guild_permissions.manage_roles:
            print(f"[RANK ALIGN {guild.id}] skipped: Manage Roles is required")
            return
        async with self.locks[guild.id]:
            roles=await guild.fetch_roles()
            ranked,slots=rank_role_positions(roles)
            staff=await self.bot.guild_settings.get(guild.id,"staff_roles",{})
            ceiling=staff_ceiling(roles,guild,staff)
            if not ceiling or max(slots)>=ceiling:
                print(f"[RANK ALIGN {guild.id}] skipped: rank slots must be below all staff and EDITH")
                return
            exemptions={rid for rule in await guild.fetch_automod_rules() for rid in rule.exempt_role_ids}
            for role in ranked:
                if role.id in exemptions or not await safe_milestone_role(self.bot,guild,role):
                    print(f"[RANK ALIGN {guild.id}] skipped: {role.name} is protected or unsafe")
                    return
            rank_ids={r.id for r in ranked}
            before_other=[r.id for r in sorted(roles,key=role_order_key) if r.id not in rank_ids]
            wanted=[r.id for r in ranked]
            current=[r.id for r in sorted(ranked,key=role_order_key)]
            if current!=wanted:
                # Existing rank slots only: no staff, integrations, Member, or custom role
                # receives a position edit. All permissions and memberships stay intact.
                updated=await guild.edit_role_positions({role:slot for role,slot in zip(ranked,slots)},
                    reason="Owner-requested EDITH milestone hierarchy: Ascendant to Cadet")
                ranked_after,after_slots=rank_role_positions(updated)
                other_after=[r.id for r in sorted(updated,key=role_order_key) if r.id not in rank_ids]
                if ([r.id for r in sorted(ranked_after,key=role_order_key)]!=wanted
                    or other_after!=before_other or max(after_slots)>=staff_ceiling(updated,guild,staff)):
                    print(f"[RANK ALIGN {guild.id}] Discord returned an unexpected hierarchy; review needed")
                    return
                ranked=ranked_after
                action="reordered"
            else:
                action="already aligned"
            # Restore earned milestone roles from SQLite, including eligible members who
            # missed a prior award. Do not assign an unearned role or remove existing roles.
            async with self.bot.db.execute("SELECT user_id,level FROM levels WHERE guild_id=? AND level>=5",(guild.id,)) as cur:
                earned=await cur.fetchall()
            members_updated=0; failures=0
            thresholds=sorted(MILESTONE_ROLES)
            for user_id,level in earned:
                try:
                    member=guild.get_member(user_id) or await guild.fetch_member(user_id)
                    if member.bot:
                        continue
                    missing=[r for threshold,r in zip(thresholds,ranked) if level>=threshold and r not in member.roles]
                    if missing:
                        await member.add_roles(*missing,reason="Restore earned EDITH milestones from saved level")
                        members_updated+=1
                except discord.NotFound:
                    continue
                except discord.HTTPException:
                    failures+=1
            self.mark_dirty()
            print(f"[RANK ALIGN {guild.id}] {action}; verified {len(ranked)} milestones highest to lowest: "
                  f"{', '.join(r.name for r in reversed(ranked))}; members updated {members_updated}; failures {failures}")
            if current!=wanted or members_updated:
                await private_security_log(self.bot,guild,"Milestone hierarchy aligned",
                    f"Rank roles: {len(ranked)}; members restored: {members_updated}; failed member updates: {failures}")

    @commands.hybrid_command(name="rolesetup",description="Owner: enable safe automatic role setup or run it now.")
    @commands.guild_only()
    async def rolesetup(self,ctx,mode:str="status"):
        if not owner_request(ctx):
            return await ctx.send("Server owner only, outside the backup vault.",ephemeral=True)
        mode=mode.lower()
        if mode=="status":
            enabled=await self.bot.guild_settings.get(ctx.guild.id,"role_autosetup",False)
            return await ctx.send(f"Automatic role provisioning: {'on' if enabled else 'off'}. Modes: enable, disable, run, status.",ephemeral=True)
        if mode=="disable":
            async with self.locks[ctx.guild.id]:
                await self.bot.guild_settings.set(ctx.guild.id,"role_autosetup",False)
                self.mark_dirty()
            return await ctx.send("Automatic provisioning disabled. Existing roles kept.",ephemeral=True)
        if mode not in ("enable","run"):
            return await ctx.send("Choose enable, disable, run or status.",ephemeral=True)
        await ctx.defer(ephemeral=True)
        if mode=="enable":
            await self.bot.guild_settings.set(ctx.guild.id,"role_autosetup",True)
            self.mark_dirty()
        try:
            result=await self.provision(ctx.guild)
        except discord.HTTPException:
            result="Discord refused role setup. Check EDITH's permissions."
        await ctx.send(result[:1900],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())

    async def snapshot(self,guild,target_id=None,*,retirement=False,approved_bronze_channel=None):
        """Fetch current Discord state; never assume missing role counts mean zero."""
        roles=await guild.fetch_roles()
        if approved_bronze_channel is not None:
            if not retirement or guild.id!=config.LEGACY_GUILD_ID or not any(
                r.id==target_id and r.name=="Bronze Operative" for r in roles):
                return []
            raw=await guild._state.http.get_all_guild_channels(guild.id)
            channel_refs=raw_overwrite_ids(raw)
            if raw_role_overwrites(raw,target_id)!=[(approved_bronze_channel,VIEW_CHANNEL,0)]:
                return []
            channel_refs.discard(target_id)
        else:
            channel_refs=await channel_overwrite_refs(guild)
        if not hasattr(guild,"role_member_counts"):
            raise RuntimeError("Role cleanup requires discord.py 2.7 or later.")
        counts={role.id: count for role,count in (await guild.role_member_counts()).items()}
        referenced=set()
        # A role missing from the gateway cache may have unknown emoji/overwrite references.
        referenced.update(role.id for role in roles if guild.get_role(role.id) is None)
        referenced.update(channel_refs)
        for rule in await guild.fetch_automod_rules():
            referenced.update(rule.exempt_role_ids)
        if "COMMUNITY" in guild.features:
            if not hasattr(guild,"onboarding"):
                raise RuntimeError("Cannot inspect Discord onboarding.")
            onboarding=await guild.onboarding()
            for prompt in onboarding.prompts:
                for option in prompt.options:
                    referenced.update(option.role_ids)
        for emoji in await guild.fetch_emojis():
            referenced.update(role.id for role in emoji.roles)
        async with self.bot.db.execute("SELECT setting_key,setting_value FROM guild_settings WHERE guild_id=?",(guild.id,)) as cur:
            for key,raw in await cur.fetchall():
                # The managed-ID registry is bookkeeping, not an access reference.
                # All other settings remain protected even in the explicit level migration.
                if retirement and key=="edith_role_ids":
                    continue
                collect_ids(json.loads(raw),referenced)
        async with self.bot.db.execute("SELECT role_id FROM giveaways WHERE guild_id=?",(guild.id,)) as cur:
            referenced.update(role_id for (role_id,) in await cur.fetchall())
        return [(r,counts[r.id]) for r in roles
                if (target_id is None or r.id==target_id)
                and cleanup_eligible(r,guild,counts.get(r.id),referenced,allow_assigned=target_id is not None or retirement,retirement=retirement)]

    async def transfer_bronze_giveaway(self,guild,bronze,cadet):
        """Transfer only the confirmed old view-channel overwrite, keeping old access until deletion."""
        channel=await configured_channel(self.bot,guild,"giveaways")
        if not channel or is_backup_channel(channel) or not channel.name.casefold().endswith("giveaways"):
            print(f"[BRONZE TRANSFER {guild.id}] skipped: configured giveaway channel not verified")
            return False
        candidate=next((r for r,count in await self.snapshot(guild,bronze.id,retirement=True,
                            approved_bronze_channel=channel.id) if r.id==bronze.id and r.name==bronze.name),None)
        if candidate is None:
            print(f"[BRONZE TRANSFER {guild.id}] skipped: old role has another dependency or changed permissions")
            return False
        raw=await guild._state.http.get_all_guild_channels(guild.id)
        expected=[(channel.id,VIEW_CHANNEL,0)]
        current=raw_role_overwrites(raw,cadet.id)
        if raw_role_overwrites(raw,bronze.id)!=expected or current not in ([],expected):
            print(f"[BRONZE TRANSFER {guild.id}] skipped: overwrite mismatch")
            return False
        # Record the precise exception before writing so a restarted migration
        # can safely resume if Discord accepted the overwrite but the process stopped.
        await self.bot.guild_settings.set(guild.id,"cadet_giveaway_view",{"role_id":cadet.id,"channel_id":channel.id})
        self.mark_dirty()
        if not current:
            await channel.set_permissions(cadet,overwrite=discord.PermissionOverwrite(view_channel=True),
                reason="Owner-approved transfer of Bronze Operative giveaway access to Level 5 Cadet")
        latest=await guild._state.http.get_all_guild_channels(guild.id)
        if raw_role_overwrites(latest,cadet.id)!=expected or raw_role_overwrites(latest,bronze.id)!=expected:
            print(f"[BRONZE TRANSFER {guild.id}] stopped: transfer not verified")
            return False
        # The old role's overwrite stays intact until Discord deletes the role;
        # re-read all references rather than removing a live access rule blindly.
        candidate=next((r for r,count in await self.snapshot(guild,bronze.id,retirement=True,
                            approved_bronze_channel=channel.id) if r.id==bronze.id and r.name==bronze.name),None)
        if candidate is None:
            print(f"[BRONZE TRANSFER {guild.id}] retained: role state changed after transfer")
            return False
        await candidate.delete(reason="Owner-approved retirement after verified Cadet giveaway access transfer")
        print(f"[BRONZE TRANSFER {guild.id}] Cadet giveaway view verified; Bronze Operative deleted")
        return True

    async def retire_legacy_levels(self, guild):
        """Owner-requested migration only in Chill-Verse. Never touch unrelated roles or XP."""
        if not config.LEGACY_GUILD_ID or guild.id != config.LEGACY_GUILD_ID or dedicated_backup_guild(guild.id):
            return
        settings = self.bot.guild_settings
        async with self.locks[guild.id]:
            if await settings.get(guild.id, "level_roles_v3_complete", False):
                return
            roles = await guild.fetch_roles()
            old_names = {name.casefold() for name in LEGACY_MILESTONE_NAMES}
            old = [r for r in roles if r.name.casefold() in old_names]
            # A duplicate role name is ambiguous and must not be automatically deleted.
            duplicates = {r.name.casefold() for r in old
                          if sum(x.name.casefold()==r.name.casefold() for x in old)>1}
            reward_roles = {}
            exemptions = {rid for rule in await guild.fetch_automod_rules() for rid in rule.exempt_role_ids}
            for level,(name,_) in MILESTONE_ROLES.items():
                matches = [r for r in roles if r.name.casefold()==name.casefold()]
                if len(matches)!=1 or matches[0].id in exemptions or not await safe_milestone_role(self.bot,guild,matches[0]):
                    print(f"[LEVEL MIGRATION {guild.id}] protected: replacement {name} not safely available; no old roles deleted")
                    return
                reward_roles[level]=matches[0]
            # Backfill earned milestone rewards for current members before retiring the old roles.
            async with self.bot.db.execute("SELECT user_id,level FROM levels WHERE guild_id=? AND level>=5",(guild.id,)) as cur:
                rows=await cur.fetchall()
            members_updated=0
            for member_id,level in rows:
                member=guild.get_member(member_id)
                if member is None:
                    try:
                        member=await guild.fetch_member(member_id)
                    except discord.NotFound:
                        continue
                if member.bot:
                    continue
                missing=[r for threshold,r in reward_roles.items() if level>=threshold and r not in member.roles]
                if missing:
                    await member.add_roles(*missing,reason="EDITH 100-level milestone migration")
                    members_updated+=1
            removed=[]; retained=[]
            for role in old:
                if role.name.casefold() in duplicates:
                    retained.append(role.name)
                    continue
                if role.name=="Bronze Operative":
                    try:
                        if await self.transfer_bronze_giveaway(guild,role,reward_roles[5]):
                            removed.append(role.id)
                        else:
                            retained.append(role.name)
                    except discord.HTTPException:
                        retained.append(role.name)
                    continue
                # Re-fetch full reference/permission state immediately before each delete.
                candidate=next((r for r,count in await self.snapshot(guild,role.id,retirement=True)
                                if r.id==role.id and r.name==role.name),None)
                if candidate is None:
                    retained.append(role.name)
                    continue
                try:
                    await candidate.delete(reason="Owner-requested retirement of old EDITH level roles")
                    removed.append(candidate.id)
                except discord.HTTPException:
                    retained.append(role.name)
            managed=set(await settings.get(guild.id,"edith_role_ids",[]) or [])
            managed.difference_update(removed)
            await settings.set_many(guild.id,{"edith_role_ids":sorted(managed),
                "level_roles_v3_complete":not retained})
            self.mark_dirty()
            print(f"[LEVEL MIGRATION {guild.id}] replacement rewards synced for {members_updated} members; deleted {len(removed)} old roles; retained {', '.join(retained) or 'none'}")
            await private_security_log(self.bot,guild,"Level role migration",
                f"Updated members: {members_updated}\nDeleted legacy roles: {len(removed)}\nProtected legacy roles retained: {', '.join(retained) or 'none'}")

    @commands.hybrid_command(name="roleclean",description="Owner: preview unused roles or explicitly select one legacy cosmetic role for deletion.")
    @commands.guild_only()
    async def roleclean(self,ctx,confirmation:str="preview",role:discord.Role|None=None):
        if not owner_request(ctx):
            return await ctx.send("Server owner only, outside the backup vault.",ephemeral=True)
        await ctx.defer(ephemeral=True)
        guild=ctx.guild
        if role and role.guild.id!=guild.id:
            return await ctx.send("Choose a role in this server.",ephemeral=True)
        async with self.locks[guild.id]:
            try:
                if confirmation=="preview":
                    self.previews.pop(guild.id,None)
                    target_id=role.id if role else None
                    candidates=(await self.snapshot(guild,target_id))[:15]
                    if not candidates:
                        return await ctx.send("No extra roles qualify. Privileged, referenced and system roles are preserved; select an individual unused or purely cosmetic legacy role to review it.",ephemeral=True)
                    token=secrets.token_hex(4)
                    self.previews[guild.id]=(ctx.author.id,time.monotonic()+300,token,target_id,[(fingerprint(r),count) for r,count in candidates])
                    # Limit names and disable mentions. Exact role IDs make the deletion set reviewable.
                    listing="\n".join(f"{discord.utils.escape_markdown(r.name)[:42]} — `{r.id}` · {count} members" for r,count in candidates)
                    msg=f"**Proposed irreversible deletion ({len(candidates)} roles):**\n{listing}\n\nSystem, referenced and privileged roles are excluded. Deletion removes the role from every listed member permanently. Review other bot configurations. To confirm within five minutes: `/roleclean confirmation:{token}`. Repeat preview for additional roles."
                    return await ctx.send(msg[:1950],ephemeral=True,allowed_mentions=discord.AllowedMentions.none())
                pending=self.previews.get(guild.id)
                if not pending or pending[0]!=ctx.author.id or time.monotonic()>pending[1] or not secrets.compare_digest(confirmation,pending[2]):
                    return await ctx.send("No matching unexpired preview. Run /roleclean preview first.",ephemeral=True)
                self.previews.pop(guild.id,None)
                removed=[]; skipped=[]
                for expected,expected_count in pending[4]:
                    # Re-fetch before EACH deletion; stop if Discord cannot verify safety.
                    fresh=next((r for r,count in await self.snapshot(guild,pending[3]) if fingerprint(r)==expected and count==expected_count),None)
                    if fresh is None:
                        skipped.append(expected[0]); continue
                    try:
                        await fresh.delete(reason=f"Owner-approved EDITH cleanup {ctx.author.id}")
                        removed.append(fresh.id)
                    except discord.HTTPException:
                        skipped.append(expected[0])
                await private_security_log(self.bot,guild,"Role cleanup",f"Owner: {ctx.author.id}\nDeleted: {removed}\nSkipped: {skipped}")
                await ctx.send(f"Deleted {len(removed)} roles; skipped {len(skipped)} changed or inaccessible roles. No other roles were deleted.",ephemeral=True)
            except (discord.HTTPException, discord.InvalidData, RuntimeError, AttributeError, sqlite3.Error, ValueError) as e:
                print(f"[ROLE CLEAN] verification failed: {type(e).__name__}")
                await ctx.send("Cleanup stopped because Discord state could not be verified. Review roles before retrying; a confirmed batch may be partially complete.",ephemeral=True)

    @commands.hybrid_command(name="rolemanage",description="Owner: grant or revoke an EDITH-managed role, preserving protected access.")
    @commands.guild_only()
    async def rolemanage(self,ctx,member:discord.Member,role:discord.Role,action:str):
        if not owner_request(ctx) or member.guild.id!=ctx.guild.id or role.guild.id!=ctx.guild.id:
            return await ctx.send("Server owner only.",ephemeral=True)
        guild=ctx.guild
        if action not in ("grant","revoke") or member.bot or member.id==guild.owner_id:
            return await ctx.send("Choose grant or revoke for a non-bot member other than the owner.",ephemeral=True)
        await ctx.defer(ephemeral=True)
        async with self.locks[guild.id]:
            try:
                role=await guild.fetch_role(role.id)
                member=await guild.fetch_member(member.id)
                staff=await self.bot.guild_settings.get(guild.id,"staff_roles",{})
                managed=await self.bot.guild_settings.get(guild.id,"edith_role_ids",[])
                bump=await self.bot.guild_settings.get(guild.id,"bump_role")
                if role.name.casefold()==config.MEMBER_ROLE_NAME.casefold() or role.id==bump or role.name.casefold()==config.BUMP_PING_ROLE_NAME.casefold():
                    return await ctx.send("Member is controlled by onboarding; Bump Pings uses /bumpaccess.",ephemeral=True)
                is_staff=str(role.id) in (staff or {})
                in_vault=bool(config.OPERATOR_BACKUP_GUILD_ID==guild.id or guild.get_channel(config.BACKUP_CHANNEL_ID))
                if not manageable_role(role,guild) or (is_staff and in_vault) or (not is_staff and (role.id not in managed or not safe_self_role(role,guild))):
                    return await ctx.send("Role is protected, unmanaged or unsafe. Staff access in the backup server must be managed directly by the owner in Discord.",ephemeral=True)
                if action=="grant":
                    await member.add_roles(role,reason=f"EDITH owner-approved grant {ctx.author.id}")
                else:
                    await member.remove_roles(role,reason=f"EDITH owner-approved revoke {ctx.author.id}")
                await private_security_log(self.bot,guild,"Role management",f"Owner: {ctx.author.id}\nMember: {member.id}\nRole: {role.id}\nAction: {action}")
                await ctx.send("Role updated.",ephemeral=True)
            except discord.HTTPException:
                await ctx.send("Discord refused the role update. Check hierarchy and permissions.",ephemeral=True)

async def setup(bot):
    await bot.add_cog(RoleManager(bot))
