# Project EDITH — 2.0 development

Phase 4 adds a persistent, server-isolated giveaway module to Phase 3 security, AutoMod and verified DISBOARD bump rewards. **Validate this branch privately before public deployment.**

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

## Database and backup safety

A valid existing local database is never overwritten automatically. With missing local storage, the bot searches the configured backup channel for same-bot SQLite snapshots and validates them before atomic recovery; inaccessible or corrupt trusted backups fail closed. Invalid local files and orphaned sidecars require manual recovery.

The shared SQLite database contains multiple servers' private data, including archive tables. Never configure an ordinary community server as its backup destination. New Discord backup uploads require BOTH `BACKUP_CHANNEL_ID` and `OPERATOR_BACKUP_GUILD_ID` to point to a dedicated, operator-controlled, private vault; the default role must not be able to view the channel. All members/roles that can read the vault, including its administrators, must be trusted operators. If unset, shared uploads are disabled; use persistent local storage plus operator-managed backups. The older configured backup channel can still be used for initial recovery. Only the bot owner can manually run the global backup or global sync commands. A server admin cannot change operator vault configuration.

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
| `/giveawaystart` | `.gstart` | Start a free-entry giveaway |
| `/giveawayend` | `.gend` | End early and select winners |
| `/giveawaycancel` | `.gcancel` | Cancel before the closing deadline |
| `/giveawayreroll` | `.greroll` | Draw additional eligible winners, excluding all prior winners |
| `/giveawaylist` | `.glist` | List visible active giveaways |
| `/giveawayinfo` | `.ginfo` | Inspect a visible giveaway and recent draw history |

Full command names work for both prefixes and slash commands. Example: `.gstart 2h 2 "Community prize"`. Slash commands expose optional role, minimum EDITH level, minimum server membership days and destination channel without needing positional placeholder arguments. The giveaway message ID in the footer is the ID used by management commands.

Head Moderator+ may host, end or cancel; Authority+ may reroll (when configured with the Phase 3 staff policy). Native Manage Messages, local channel view/send permissions and the actual Discord administrator override apply. Unconfigured servers use native permissions. Staff actions are privately logged where the guild has a valid private audit channel. Prefix command results are sent by DM to avoid revealing private-channel giveaway information; slash results are ephemeral.

Members use persistent Join/Leave buttons. Each giveaway has one free entry per current human member; hosts and bots are excluded. Eligibility is checked at entry and again at draw or reroll using current membership, required role, server join date and server-specific EDITH level. A cryptographically strong random sampler selects distinct winners. If fewer eligible members enter than requested, only eligible members can win. Rerolls preserve prior winners and draw history; they do not revoke prizes or reselect anyone already drawn. Staff fulfill prizes manually; EDITH does not take payments or distribute purchases.

Giveaways last 1 minute to 30 days, allow 1–20 winner slots, up to 10 simultaneous open/closing giveaways per guild, up to 10,000 entries per giveaway and up to 20 rerolls. All state, entries, eligibility criteria, close actor, draw history and pending announcements are stored in the existing SQLite database. Entries close atomically at the deadline or early closure. The background worker checks due giveaways and refreshes counts every 30 seconds under normal load, including after downtime. Restart during a draw is recoverable, and the database prevents duplicate draws and winners. A failed Discord member lookup delays the draw rather than excluding potentially eligible members.

EDITH needs View Channel, Send Messages and Embed Links (and access to the giveaway message). It refreshes the original giveaway message, disables entry buttons when closed and sends winner announcements mentioning only the selected users. Delivery failure is retried; a crash between successfully posting a winner announcement and saving its delivery marker may repeat the announcement, but not the draw. Deleted channels or missing permissions can prevent delivery until restored. Test actual Discord button interactions, message visibility, and a short test giveaway before opening to the public.

## Remaining work

The AI assistant, dashboard and UI redesign remain planned. Test live Discord permissions, command interactions, production migration, log audience, and scalability with a separate private test bot before public deployment.
