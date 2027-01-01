# Project EDITH — 2.0 development

Phase 6 adds the optional EDITH administrator web dashboard to Phase 5 AI, Phase 4 giveaways, Phase 3 security, AutoMod and verified DISBOARD bump rewards. **Validate this branch privately before public deployment.**

## Local setup

Python 3.10+ and SQLite 3.35+ (tested on Python 3.12).

1. Install dependencies: `python -m pip install -r requirements.txt`.
2. Copy `.env.example` to `.env` and configure a private test bot token.
3. Run `python -m unittest discover -s tests -v` (offline tests with mocked Discord sync).
4. Run `python main.py` only in a private test environment. Do not run concurrent instances sharing one database.

## Existing data migration — IMPORTANT

Before first startup with schema v2, stop the previous process and make a verified database snapshot, including committed WAL changes. Set `LEGACY_GUILD_ID` to the **original server's** Discord guild ID in your deployment environment. The operator, not a server administrator, sets this value.

The pre-v2 levels, birthdays and confessions have no reliable guild ID; the migration maps all such legacy records to the explicitly configured original guild. It preserves their original XP, level, birthdays, confession IDs and content. If this variable is unset (0), the migration preserves those rows in private database archive tables without exposing them to any guild. Setting it later will import them in one transaction, but a conflicting new row causes rollback rather than silent overwriting. Set it before members accrue new records in the destination server. Once imported, a different ID is rejected. Archive tables are retained for recovery and are never queried by server commands. Existing AFK, warning, ticket, voice-channel, bump and revive records retain their recorded guild IDs. Invalid legacy AFK rows, if any, remain archived.

No legacy record is copied to a newly joined server. Database version 2 is not compatible with the version 1 application; use the preserved pre-upgrade snapshot to roll back.

## Per-server settings

A server administrator can use `.serverconfig` or `/serverconfig` to view settings. Example prefix commands:

* `.serverconfig prefix !` — adds a server-specific prefix; the original global prefixes remain available.
* `.serverconfig announcements #announcements`
* `.serverconfig confessions #confessions`
* `.serverconfig ticket_logs #private-ticket-logs`
* `.serverconfig ticket_category CATEGORY_ID`
* `.serverconfig audit #private-audit-logs`
* `.serverconfig errors #private-bot-errors`
* `.serverconfig welcome #welcome`
* `.serverconfig commands #bot-commands`

Use `off` to clear an explicitly assigned channel (some existing features still use their local automatic fallback); `prefix off` restores original prefixes. Only channels belonging to the current guild are accepted. Log channels must not be visible to the default role. Legacy environment channel IDs only resolve within the guild which actually contains that channel. `setup_layout` configures the local server, never the global backup vault.

## Member onboarding (optional, per-server)

No welcome channel is needed. An administrator creates a unique `Member` role (or the role named by `MEMBER_ROLE_NAME`) below EDITH, with ordinary community permissions only. Set channel permissions so unregistered users cannot enter restricted channels and leave an existing channel available for them to use slash commands. EDITH does not create roles, modify channel permissions, or remove roles from existing members. Disable any other automatic Member assignment in Discord or other bots if registration is mandatory.

* `/onboardconfig required` — enable rules acceptance and registration before EDITH grants Member; refuses a missing, unmanageable or elevated role.
* `/onboardpanel` — optionally place a persistent registration button in an existing accessible channel such as rules, for members who block DMs.
* `/onboard` — private slash-command fallback or retry if a role could not be assigned. The member clicks the rules acceptance button to open the form; Discord does not permit unsolicited modals.
* `/onboardinginfo @member` — administrators only; view answers privately.
* `/onboardconfig optional` — offer the form without requiring it for membership. Use `off` (default) to return to the prior welcome behavior. `/serverconfig welcome off` disables legacy welcome greetings.

The form requests a preferred name (not a legal name), required birthday day/month only, and a brief joining reason. It records the rules version and current membership timestamp; a rejoining member must register again. Native Discord Rules Screening must also be completed before EDITH grants Member. Registration does not change existing nicknames, XP, birthdays or role assignments. Existing birthdays are never overwritten by registration. Previously completed registrations and member roles are not revoked; the required birthday applies to new registrations. Replace old registration panels to display the updated instructions. Data is scoped to each server and stored in SQLite alongside existing records and backups. Joining reasons are not posted publicly. The default rules are defined in `core/onboarding.py`; update both the rules and version if changing the policy. Review the published privacy notice before enabling this feature.

## Owner-controlled role setup and command center

`/rolesetup mode:enable` saves a server-local opt-in and creates missing system roles now and at subsequent startups. `run` performs a one-time setup, `status` reports the setting, and `disable` stops startup provisioning. Existing roles (including existing staff, boosts and other bots), permissions, positions and channel overwrites are preserved. Missing Member, Chat Revive (legacy guild), Bump Pings, Level Alerts, level milestones, palette and staff-tier roles are created with no native permissions; existing uniquely named staff roles are mapped without changing their privileges. Discord's owner should review the role positions and explicitly grant permissions to new staff roles; EDITH never grants Administrator automatically. Configure Member channel permissions and `/onboardconfig required` separately. Existing explicit ping mappings are respected. Duplicate or unsafe roles are reported rather than overwritten.

`/roleclean confirmation:preview` scans the current server for unused, zero-permission, non-hoisted, non-mentionable extra roles below EDITH, excluding protected names, system mappings, bot/boost/integration roles, EDITH settings/giveaways, channel overwrites, native onboarding, emoji restrictions and AutoMod exemptions. Only the Discord server owner can confirm the exact preview batch within five minutes. EDITH rechecks every role before deletion, stops when verification fails, and never deletes roles on startup. Role deletion is irreversible; external bots' own configuration references and concurrent changes cannot be fully inspected. Review the preview. Bulk cleanup never selects assigned roles. To explicitly retire one assigned extra cosmetic role, use `/roleclean confirmation:preview role:@old-role`; the preview shows its member count, and owner confirmation deletes only that role if its count and properties are unchanged. Privileged, referenced, system and integration roles remain ineligible. Permission-bearing roles must be migrated manually. Cleanup requires current Discord role counts and permissions to inspect guild settings.

`/rolemanage member role action` lets the owner grant/revoke safe EDITH-managed community roles and mapped staff roles under EDITH's hierarchy. Member remains controlled by onboarding, Bump Pings is managed by `/bumpaccess`, and staff assignment in a guild holding the operator backup vault must be done directly by the owner in Discord. The bot does not modify role permission flags, role hierarchy or channel permissions. Existing staff role mapping commands continue to work.

`/panel`, `/help` and `.help` show the interactive command center. The permanent panel is a compact title and single category dropdown. A category opens a compact private command list with slash-command links when IDs are synced; select a command to view its description and prefix syntax individually. Commands still enforce their own checks and are never executed by browsing the panel. The configured command-channel post refreshes on startup; `/updatepanel` or `.updatepanel` refresh on demand. No new channel is required.

Render automatic deploy is a hosting setting: select the `development/v2` branch and Auto-Deploy **On Commit** in Render. It is separate from role provisioning, does not require a Render API key in EDITH, and does not delete roles.

## Role Nexus — compact self-service roles

An administrator runs `/rolespanel enable` in an existing text channel (e.g. self-roles). EDITH posts a compact cyan-accented title and one persistent dropdown, and refreshes that message on startup. Members can also use `/roles`. Select Colors (20 presets or custom hex, one at a time), Interests (multiple), Alerts (multiple), or optional public Pronouns. The private selection replaces only safe roles in that category; Clear removes the category choices. `/rolespanel disable` stops new hub selections without removing existing roles. Existing `/color_panel` remains as a smaller standalone color studio.

The role hub creates missing catalog roles with no native permissions on selection, only after an administrator enables the feature. Owner-enabled `/rolesetup` can provision the catalog ahead of time. Bump Pings, Member, staff, bot and integration roles cannot be self-assigned through this feature. Roles with native privileges, channel overwrites, staff mappings, EDITH AutoMod exemptions or unsafe hierarchy are excluded; native AutoMod exemptions are also checked when EDITH can inspect them. EDITH will not move color roles above staff; higher colored Discord roles may take visual precedence. Custom hex roles remain supported and are never automatically deleted. Chat Revive and Level Alerts integrate with the existing notification services; other alert roles are optional targets for staff announcements. No birth years, age labels or inferred gender are added. Pronouns are voluntary and visible on the holder's Discord profile.

## Database and backup safety

A valid existing local database is never overwritten automatically. With missing local storage, the bot searches the configured backup channel for same-bot SQLite snapshots and validates them before atomic recovery; inaccessible or corrupt trusted backups fail closed. Invalid local files and orphaned sidecars require manual recovery.

The shared SQLite database contains multiple servers' private data, including archive tables. Use a separate operator-only backup server whenever possible. New Discord backup uploads require BOTH `BACKUP_CHANNEL_ID` and `OPERATOR_BACKUP_GUILD_ID` to point to an operator-controlled, private vault; the default role must not be able to view the channel. All members/roles that can read the vault, including its administrators, must be trusted operators. If unset, shared uploads are disabled; use persistent local storage plus operator-managed backups. The older configured backup channel can still be used for initial recovery. Only the bot owner can manually run the global backup or global sync commands. A server admin cannot change operator vault configuration. If the operator deliberately uses the original legacy guild as the vault guild, EDITH permits normal command panels and administrator dashboard access there. The backup channel is still excluded from selectable destinations and message edit/delete audit logs. This arrangement is safe only if every administrator and other person who can access the channel is a trusted operator; use a separate server before expanding staff access.

## Phase 3 — staff policy and security

For the existing community layout, an administrator runs `/securitysetup` after deploying to a test instance. This maps unique existing role names and channels to guild-local IDs; it never creates, removes, renames, or edits them. Role names: Director/Admin (tier 5), Authority (4), Head Moderator (3), Moderator (2), Trial Mod (1). The profile resolves the existing Chat Revive role and Bump Pings role, plus matching existing channels (decorative emoji are ignored). Ambiguous/missing staff roles abort setup. Missing/ambiguous channels are skipped; review with `/serverconfig`. The supplied server audit is not committed to source control.

| Feature | Minimum tier |
| --- | --- |
| Warn, inspect others' warnings, purge, claim general support tickets | Trial Mod |
| Timeout/lift timeout, manage tickets | Moderator |
| Kick, chat revival, host/end/cancel giveaways | Head Moderator |
| Ban/unban, announcement studio, staff private VC override, giveaway reroll | Authority |
| Configuration and warning removal | Actual Discord administrator |

Role IDs restrict bot commands; native Discord permissions and target hierarchy also apply. Discord administrators retain administrative access. Other servers without a configured staff policy use native permissions. Use `/securityrole role tier` to configure local roles (0 removes a mapping), and `/securitypingrole kind role` for bump/revive. Assignable cosmetic and notification roles must be below EDITH and pass permission/overwrite checks. Bump Pings is staff-managed only; only Discord administrators can add or remove it with the EDITH access command. No member toggle is available. Review elevated permissions such as Mention Everyone or Create Invite while preserving the intended bump-channel access. Existing role assignments are not removed automatically.

Use `/automod` to inspect or configure these options:

* `mode monitor` (default after security setup): logs detections privately without punishment.
* `mode enforce`: removes detected messages and records rate-limited warnings.
* `mode off`: disables additional message filtering.
* `raid on/off`: flags unusual join bursts for review; never mass-bans.
* `invites on/off`, `links on/off`, `term_add`, `term_remove`, `exempt_role`, `exempt_channel`, `unexempt_role`, `unexempt_channel`.

Native Discord AutoMod rules remain untouched. Message filtering is off for newly joined, unconfigured servers. Review the private log destination and its actual role/member access before enabling, and tune exemptions in monitor mode. No automatic bans or kicks are performed.

`/serveraudit` exports the read-only server configuration privately to the requesting administrator. Ticket closure relies on the tracked guild/channel record, requires a separate private archive destination and a successful transcript upload before deleting the ticket. Tickets exceeding 1,000 messages require manual archiving before deletion; the bot will not silently truncate. Existing ticket records are preserved.

Music functionality and installed music bots are unchanged. Phase 3 has not changed the live server or Discord permissions. Existing XP, birthdays and other records continue to use the Phase 2 migration safeguards.

## DISBOARD bump rewards

DISBOARD owns the actual `/bump` command. EDITH's `/bumpstatus` (prefix `.bumpstatus` or legacy `.bump`) only displays the estimated timer and your stats. A positive confirmation from the authentic DISBOARD bot is required to award XP; interaction metadata (or legacy slash interaction data) identifies the actual bumper. EDITH never guesses based on the previous chat message. If no bumper can be verified, the cooldown is recorded but no XP is granted.

Each verified bump awards 200 base XP (existing 1.5x server booster multiplier and level cap apply). The current streak counts consecutive confirmed server bumps by the same member; a different or unidentified bumper resets that sequence. Personal best and total verified bumps persist per guild. Existing XP and legacy cooldown rows are retained; verified streaks start from new confirmations because historical attribution cannot be established. Event deduplication, XP, streak and cooldown changes commit in one SQLite transaction.

Use `/serverconfig bump #channel` to choose the existing reminder channel if security setup did not map it. EDITH sends reminders roughly 15 minutes before and when the two-hour window reopens, at one-minute resolution; only the configured Bump Pings role is mentioned. Bump notifications and status messages no longer include a role toggle. Old EDITH toggle buttons cannot change a member role; clicking one removes the old component when possible. Other bots and native Discord permissions are not modified. An unconfigured server receives reminders in the last confirmed bump channel, not a random channel. Failed sends are retried. The bot must be online and able to read DISBOARD's public response and send embeds in the reminder channel; it does not reconstruct bumps while offline. On deployment sync global commands so EDITH's old slash `/bump` disappears. Validate a real successful DISBOARD response in a test server before production.

Administrators can use `/bumpaccess member action:grant` or `.bumpaccess @member grant` to assign the existing configured Bump Pings role, and `/bumpaccess member action:revoke` or `.bumpaccess @member revoke` to remove it. The command never creates roles or edits channel overwrites. It checks native administrator permission, actor/bot hierarchy, the existing role and configured bump channel, and logs successful changes privately. Grants fail closed if the role carries unrelated powers (including Mention Everyone and Create Invite) or unsafe channel permissions. Remove those powers manually while preserving the bump-channel View Channel/Send Messages access. If someone has independent access from another role, removing Bump Pings will not remove that access.

## Phase 4 — Giveaways

The giveaway module does not create channels or change roles. The Chill-Verse profile resolves the existing giveaway channel via `/securitysetup` or configure explicitly with `/serverconfig giveaways #giveaways`. On other servers, an unconfigured giveaway channel resolves to a uniquely named giveaways channel or the invoking text channel. An explicitly disabled or missing configured destination fails closed. A permitted host can explicitly choose another local text channel, except the operator backup vault.

| Slash command | Prefix alias | Function |
| --- | --- | --- |
| `/giveawaypanel` | `.giveawaypanel` | Restore or refresh the creation panel |
| `/giveawaystart` | `.gstart` | Start a free-entry giveaway |
| `/giveawayend` | `.gend` | End early and select winners |
| `/giveawaycancel` | `.gcancel` | Cancel before the closing deadline |
| `/giveawayreroll` | `.greroll` | Draw additional eligible winners, excluding all prior winners |
| `/giveawaylist` | `.glist` | List visible active giveaways |
| `/giveawayinfo` | `.ginfo` | Inspect a visible giveaway and recent draw history |

The creation panel is automatically dispatched to the configured or uniquely named giveaway channel. Head Moderator+ can refresh it with `/giveawaypanel`; an administrator can explicitly select and repair its route with `/giveawaypanel channel:#giveaways`. This works even when general auto-dispatch is off. For the original Chill-Verse guild only, one startup recovery can restore a missing or stale route when auto-dispatch is enabled and a safe existing giveaway channel is identifiable. No channel permissions or existing giveaway records are changed.

Full command names work for both prefixes and slash commands. Example: `.gstart 2h 2 "Community prize"`. Slash commands expose optional role, minimum EDITH level, minimum server membership days and destination channel without needing positional placeholder arguments. The giveaway message ID in the footer is the ID used by management commands.

Head Moderator+ may host, end or cancel; Authority+ may reroll (when configured with the Phase 3 staff policy). Native Manage Messages, local channel view/send permissions and the actual Discord administrator override apply. Unconfigured servers permit only Discord administrators to manage giveaways until staff roles are mapped. Staff actions are privately logged where the guild has a valid private audit channel. Prefix command results are sent by DM to avoid revealing private-channel giveaway information; slash results are ephemeral.

Members use persistent Join/Leave buttons. Each giveaway has one free entry per current human member; hosts and bots are excluded. Eligibility is checked at entry and again at draw or reroll using current membership, required role, server join date and server-specific EDITH level. A cryptographically strong random sampler selects distinct winners. If fewer eligible members enter than requested, only eligible members can win. Rerolls preserve prior winners and draw history; they do not revoke prizes or reselect anyone already drawn. Staff fulfill prizes manually; EDITH does not take payments or distribute purchases.

Giveaways last 1 minute to 30 days, allow 1–20 winner slots, up to 10 simultaneous open/closing giveaways per guild, up to 10,000 entries per giveaway and up to 20 rerolls. All state, entries, eligibility criteria, close actor, draw history and pending announcements are stored in the existing SQLite database. Entries close atomically at the deadline or early closure. The background worker checks due giveaways and refreshes counts every 30 seconds under normal load, including after downtime. Restart during a draw is recoverable, and the database prevents duplicate draws and winners. A failed Discord member lookup delays the draw rather than excluding potentially eligible members.

EDITH needs View Channel, Send Messages and Embed Links (and access to the giveaway message). It refreshes the original giveaway message, disables entry buttons when closed and sends winner announcements mentioning only the selected users. Delivery failure is retried; a crash between successfully posting a winner announcement and saving its delivery marker may repeat the announcement, but not the draw. Deleted channels or missing permissions can prevent delivery until restored. Test actual Discord button interactions, message visibility, and a short test giveaway before opening to the public.

## Community competitions

EDITH adds a separate competition hub for Gaming, Art, Photography, Poetry, Music and Other. Automatic panel dispatch targets a unique existing `#competitions` or `#contests` channel (decorative prefixes are supported). To choose a different existing channel, use `/panelchannel panel:competitions channel:#competitions` then `/autopanels refresh`. No channels or roles are created or overwritten. Members must have permission to post and read entries there.

Head Moderator and higher can create, judge or cancel with native Manage Messages and channel visibility; Discord administrators retain the override. Unmapped staff are denied. Use the **Create competition** button or `/competitionstart` (prefix: `.competitionstart "Art contest" Art 2d 1d 200`). Configure separate submission and voting periods (1 minute–30 days each) and fixed winner XP (0–1000). `/competitionlist` lists recent visible competitions, and `/competitioncancel message_id:<ID>` cancels an open event.

Participants post their own text or attachment in the competition channel and register its Discord message ID/link through **Submit entry**. One entry per member, replaceable before the submission deadline; hosts and bots cannot enter. During voting, **Entries / Vote** shows the original entries and accepts one changeable vote per current member; self-voting is blocked. Staff use **Judge** to score every entry from 0 to 100; entrants cannot judge. Each judge's own progress is private.

Community scores equal 100 × votes / highest eligible vote count (zero if no votes). Staff scores are the average of complete ballots by presently authorized judges. Final score is 50% community + 50% staff; ties break by staff score, then votes, then joint winners if still equal. After voting, EDITH waits for at least one complete authorized ballot for eligible entries and automatically finalizes. Entries whose authors left, lost access, edited after the deadline or removed their original message are excluded. Votes are accepted from members with access when they vote; voter identities are not published. Fixed XP is awarded in the same SQLite transaction as results (no booster multiplier, no XP at max level), preventing duplicate rewards after restart. The original event updates and EDITH posts non-pinging final-hour reminders and an announcement. Discord delivery retries can duplicate a notice if a crash occurs between send and recording delivery, but cannot duplicate XP. A deleted competition message cancels unfinished events.

Each guild may run five concurrent competitions, each with up to 25 entrants, 25 judges and 10,000 community voters. Submissions are stored as IDs, not copied message text or attachments. Competition records, votes, scores and results persist in SQLite and existing backups. Run a short live test after deployment.

## Phase 5 — EDITH AI assistant

AI is optional and disabled by default at both operator and guild level. Choose OpenAI (default, paid API) GroqCloud (a separate provider with a rate-limited free plan, not xAI Grok), or Cloudflare Workers AI. No key or real request is needed to start EDITH or run the offline tests. See the [Groq quickstart](https://console.groq.com/docs/quickstart) and [OpenAI quickstart](https://developers.openai.com/api/docs/quickstart).

**Operator setup (hosting environment, not Discord or GitHub):**

```dotenv
EDITH_AI_ENABLED=1
EDITH_AI_PROVIDER=groq
GROQ_API_KEY=your_private_key_here
GROQ_MODEL=openai/gpt-oss-20b
AI_GLOBAL_DAILY_LIMIT=30
AI_GUILD_DAILY_LIMIT=30
AI_USER_DAILY_LIMIT=3
AI_MAX_CONCURRENT=1
AI_COOLDOWN_SECONDS=20
```

Set these as secrets/environment variables on the hosting platform or a local ignored `.env`. Never send an API key to the bot, paste one in Discord or commit one to source. Never put it in a server setting. Invalid AI limits disable AI instead of breaking unrelated cogs. The request caps, maximum 1,500 input characters and 650 output tokens, one concurrent Groq request, and lack of automatic retries limit exposure; they are request limits, not a dollar-denominated billing cap. Configure project-side usage controls and monitor API usage as well.

Cloudflare alternative: set `EDITH_AI_PROVIDER=cloudflare`, `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (Workers AI Read/Edit only). Use the Workers Free plan, check current model terms and quotas, then set `CLOUDFLARE_FREE_PLAN_CONFIRMED=1`. This operator attestation does not verify billing status. EDITH uses only GPT-OSS 20B and Llama Guard 3 on Cloudflare, with safety checks before and after generation, one concurrent request, a global 65-second cooldown, and no retries or fallback. Failed or exhausted quota requests stop; never upgrade the account automatically. See [Workers AI REST API](https://developers.cloudflare.com/workers-ai/get-started/rest-api/) and [pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/).

**Chill-Verse setup:** `/securitysetup` maps the existing chat-ai channel if present; alternatively use `/serverconfig ai CHANNEL_ID`. Then an actual server administrator uses `/aiconfig setting:enabled value:on`. The AI service never creates channels. If a configured channel is missing or disabled it will not redirect prompts elsewhere. Other servers are independently opt-in.

| Slash command | Prefix equivalent | Purpose |
| --- | --- | --- |
| `/ai question:...` | `.ai question` / `.ask question` | Ask a question in the configured channel |
| `/aiclear` | `.aiclear` | Clear the requesting member's guild AI context |
| `/aiusage` | `.aiusage` | Check daily request allowance |
| `/aiprivacy` | `.aiprivacy` | Explain data and retention |
| `/aiconfig` | `.aiconfig` | Administrator-only settings |

AI configuration options: `enabled on/off`, `mode commands/mentions/chat` (default commands; mentions accepts questions starting with @EDITH; chat enables plain messages in the configured AI channel after posting a visible privacy notice), `memory on/off` (default on), and `limit NUMBER` (at most the operator's guild and global limits). Ordinary messages are forwarded only in explicitly enabled chat mode, in the channel with the required topic notice. Other channels, bots, commands, attachments and other-user mentions are ignored. Use `/aiconfig setting:mode value:chat` to enable it after configuring and enabling AI. Slash, prefix, opt-in mention and dedicated chat AI answers are public to members who can view the configured AI channel. Configuration, quota and privacy commands remain private for slash invocations. No mass mentions or attachments are processed.

AI input and output are checked using the OpenAI moderation endpoint for OpenAI or Groq’s GPT-OSS-Safeguard model for Groq. The Groq path limits simultaneous requests to one with a 65-second cooldown after each submitted request to accommodate free-tier moderation quotas; quotas and model availability depend on the provider account. Keep the Groq account on its Free plan to avoid paid usage. A failed safety check blocks delivery rather than skipping the check. EDITH has no tools, web access, server records, or authority to run moderation, role changes, or giveaways on behalf of the model. It only generates text and may be inaccurate. It blocks common credential patterns before sending but is not a complete secret detector.

EDITH sends the explicit question and, when enabled, only up to three previous turns from the same guild, channel, member and visibility scope. Conversation memory is RAM-only, expires after 15 minutes of inactivity, and is bounded; old private context cannot reappear in public replies. Reset it with `/aiclear`, disable memory with `/aiconfig memory off`, or restart EDITH. A reset does not undo an already-submitted API request. SQLite stores only date/guild/member request counts and last request time, not AI transcripts; rows older than the seven-day retention window are pruned on subsequent requests (normal database backups may contain older counts). Accepted attempts, including provider failures, count toward limits, which reset at 00:00 UTC. Normal Discord message history and existing public-message audit logs still apply. OpenAI Responses requests use `store:false`. The chosen provider’s data policies apply ([OpenAI](https://developers.openai.com/api/docs/guides/your-data), [Groq](https://console.groq.com/docs/your-data), [Cloudflare](https://developers.cloudflare.com/workers-ai/platform/data-usage/)). This is not guaranteed zero retention. Avoid sensitive personal data and secrets.

Run the offline tests, then test in a private Discord server with a configured API key, low request limits and a small prompt. No live API call or deployment is performed by the tests.

## Phase 6 — Web dashboard

An optional, minimal dark web dashboard runs in the same Python process as EDITH using aiohttp. It uses the existing SQLite database, never creates a second bot, and is disabled by default. Server administrators sign in through Discord OAuth2 using `identify guilds`; the dashboard intersects Discord's current administrator permissions with the guilds EDITH is in and independently rechecks the member using the bot before each protected read or write. A separate operator backup-vault guild is excluded; if it is the same as the original legacy guild, normal administrator access to community settings is permitted without exposing backup contents. No anonymous server access, bot token, OpenAI key, private message content, confession content, member database export or ticket transcripts are provided by the dashboard.

### Pages and controls

* **Overview:** members, tracked ranks, warnings count, verified bumps, active giveaways, open tickets, daily AI requests, channels and feature status. Bump timing is estimated from the stored timestamp.
* **General:** custom prefix, reset by leaving it blank.
* **Channels:** per-server routing for commands, welcome, announcements, confessions, audit, ticket archive/category, bump, AI and giveaways. "Automatic / default" clears an explicit setting; "Not configured" stores the channel-off setting (some legacy features still use local fallbacks). Private log channels must deny the default role, and the global backup vault cannot be selected.
* **Staff & roles:** choose native or mapped access tiers and existing bump/revive roles. No direct Discord role or channel edits.
* **AutoMod:** off/monitor/enforce, join raid alerts, invite and link settings. Native Discord AutoMod rules, custom terms and exemptions remain managed through existing tools.
* **AI assistant:** server enable, command/mention mode, memory and daily limit within operator caps. Requires the operator's configured AI service and an AI channel before enabling.
* **Giveaways:** recent giveaway status, entry counts, winner slots and links. Create, end, cancel and reroll in Discord.
* **Activity:** recent dashboard setting changes. A successful change is recorded atomically with the setting update and a private audit-log event is attempted where configured.

This phase does not move moderation or prize fulfillment to the website. Existing prefix/slash commands, native Discord permissions, Bump Pings access commands and member records remain intact. Dashboard edits use the same guild-local keys as the existing bot commands. Review actual private-channel access before choosing a log destination.

### Deploying the dashboard

1. Open the [Discord Developer Portal](https://discord.com/developers/applications), choose the existing EDITH application, copy its Application ID and obtain its OAuth2 client secret. Under OAuth2, add the exact redirect URI `https://YOUR-DASHBOARD-HOST/auth/callback`. Do not create a separate Discord bot or share the client secret.
2. Configure your hosting service or ignored local `.env`:

```dotenv
DASHBOARD_ENABLED=1
DASHBOARD_CLIENT_ID=your_existing_edith_application_id
DASHBOARD_CLIENT_SECRET=your_private_oauth_client_secret
DASHBOARD_PUBLIC_URL=https://your-dashboard-host.example
DASHBOARD_HOST=0.0.0.0
DASHBOARD_PORT=8080
```

Use the actual public HTTPS origin, not a placeholder or subpath. Expose the selected HTTP port only behind a trusted HTTPS reverse proxy/hosting service. Set the port to your platform's assigned port or omit `DASHBOARD_PORT` to use `PORT`. For local testing only, use `DASHBOARD_PUBLIC_URL=http://127.0.0.1:8080`, `DASHBOARD_HOST=127.0.0.1`, and register its matching callback. Public plain HTTP is rejected. Invalid configuration or bind failure leaves the main bot operational.

3. Run the existing bot process. Use `/dashboard` (or `.dashboard`) as an administrator to open the dashboard. `/healthz` is a simple readiness endpoint when enabled.
4. Sign in and select Chill-Verse. Test each settings form in a private guild before opening the dashboard publicly.

OAuth state is random, one-time, and short-lived. Sessions are stored in bounded server RAM for at most one hour, using opaque HttpOnly SameSite cookies (Secure on HTTPS). Session cookies contain no OAuth tokens. Logout and every write require the exact configured origin and a session CSRF token. Settings IDs and allowed values are checked on the server. Views escape untrusted strings, do not use third-party scripts, and send a restrictive content-security policy and no-store headers. The dashboard does not store refresh tokens or persistent access tokens; restart or expiration requires sign-in again. The app disables HTTP access logs to avoid retaining OAuth callback codes; configure your reverse proxy to redact callback query strings, apply request-rate limits, and use TLS. Discord API failures deny access rather than using an old permission snapshot. No hosting account, OAuth secret or DNS is configured by the repository change.

## Phase 7 — Minimal UI and release preparation

EDITH 2.0 release candidate 1 introduces consistent text-first notifications and a compact command directory (`.help`, `.list`, `/help`). Check the build with `.version` or `/version`. Existing member records, staff mappings, commands and persistent component IDs are preserved; Phase 7 does not change the schema. The Bump Pings role remains administrator-managed.

Startup no longer creates command or diagnostic channels automatically. Configure existing destinations with `/serverconfig`; use the administrator-only `.updatepanel` to refresh the directory or explicitly create a command channel when unconfigured. Existing command roster posts are recognized and refreshed.

See [RELEASE.md](RELEASE.md) for the pre-deployment checklist, migration validation and rollback steps. Live deployment, real Discord integration tests, dashboard browser validation and production readiness are still pending.


## Public Terms of Service and Privacy Policy

The dashboard publishes `/terms` and `/privacy` without sign-in and links both notices from every page. In Discord, `/terms`, `/privacy` and their prefix equivalents provide the public links when the dashboard is running. These pages do not expose guild settings, session data or database records.

Before public launch, set `EDITH_CONTACT_EMAIL` to an operator-monitored email address intended for public display. Review and approve the notices, including the actual hosting provider, data retention and third-party processing arrangements. No contact email or live domain is hard-coded. When the dashboard is deployed over HTTPS, copy its actual origin plus `/terms` and `/privacy` into the Discord Developer Portal. The links do not work when the dashboard is stopped or disabled.

The notices describe the current code, not a guarantee of legal compliance. The operator must establish and test a private identity-verification and data-access/correction/deletion workflow, including SQLite records, Discord logs, operator backups and service-provider copies. Check for encryption at rest, service-provider agreements, applicable international transfers and applicable local legal obligations; adjust the notice and actual retention controls accordingly. Do not enable App Discovery until the operator has reviewed the policies and fulfilled these requirements. See [Discord Developer Terms](https://support-dev.discord.com/hc/en-us/articles/8562894815383-Discord-Developer-Terms-of-Service) and [Discord Developer Policy](https://support-dev.discord.com/hc/en-us/articles/8563934450327-Discord-Developer-Policy).

## Automatic recovery from an operator-uploaded legacy backup

Use this only for a deliberate migration to a new private backup vault. Stop the previous EDITH service first and retain independent copies of the old database and any newer active database. Upload the standalone SQLite `.db` snapshot using the Discord account that owns the EDITH application (or its developer team). Do not upload a live SQLite database without its committed WAL data; use a valid snapshot. Keep the operator vault private to yourself and the bot, explicitly deny View Channel to @everyone, and review every role/member override.

Set these hosting environment variables:

| Variable | Purpose |
| --- | --- |
| `BACKUP_CHANNEL_ID` | New vault text channel ID |
| `OPERATOR_BACKUP_GUILD_ID` | Operator-controlled private vault guild ID |
| `BACKUP_IMPORT_MESSAGE_ID` | Exact Discord message ID of your manually uploaded .db file |
| `BACKUP_REQUIRE_RESTORE` | Set to `1` for Discord-only recovery; refuse to initialize an empty database if no trusted backup is available |
| `LEGACY_GUILD_ID` | Original community server ID for assigning legacy records |
| `DB_PATH` | A new, unused database path during migration; leave existing databases intact |

The selected message must contain exactly one .db attachment and must be authored directly by the application owner or team owner, not a webhook. At startup EDITH first retains a valid existing local file. If the path is missing, it checks for newer bot-authored snapshots in the vault, then fetches the exact operator-selected upload, validates and migrates a temporary copy, and installs it atomically without clobbering an existing local file. A corrupt or unauthorized import fails rather than creating an empty database. Never enter an untrusted message ID. The original user-uploaded message is not part of managed backup pruning.

After the first successful migration, inspect record counts and confirm the original guild's XP, birthdays and other records are preserved. Run the owner-only `/backup` (or `.backup`); verify the uploaded bot-authored snapshot and test restore in an isolated instance. Then clear `BACKUP_IMPORT_MESSAGE_ID` (set to 0) to prevent fallback to the older manual upload, while keeping `BACKUP_REQUIRE_RESTORE=1` for Discord-only backup recovery. For Render, do not remove a persistent disk until you have validated backup and recovery and retained independent copies. With ephemeral hosting, data committed after the last completed backup can be lost; this is not zero-loss storage. Do not reuse the old database path for a restore unless you have intentionally prepared a separate recovery copy.

### Chill-Verse member Nexus
On the original configured guild only, enabled automatic panel dispatch creates
`#edith-nexus` (under Startup & Support when available). One persistent selector
opens Nickname Studio, Color Studio, Birthday Registry, Role Nexus, Rank Milestones
and Command Matrix privately. Existing member onboarding access is respected.
After successful posting, only matching tracked EDITH panel messages are retired
to redirects; old channels, their other messages, and member data are preserved.
Tickets, confessions, private voice, rules, bump, giveaways and competitions retain
their separate channels and dispatch. `/autopanels refresh` or `/updatepanel`
refreshes the Nexus without creating duplicates. If creation fails, old panels
continue dispatching.
