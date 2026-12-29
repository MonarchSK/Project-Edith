# EDITH 2.0 — Release candidate 1

Build: `2.0.0-rc.1` · branch: `development/v2`

This candidate completes the seven development phases. It is not a production deployment.

## Changes

- Shared minimal Discord embed styling for bump confirmations/reminders, giveaways, AI responses, welcome, revive, leveling and announcements.
- Compact command directory, available with `.help`, `.list`, and `/help`; `.version` and `/version` show the build.
- Startup refreshes an existing command panel, but never creates a commands or error channel. An administrator may explicitly create the commands hub with `.updatepanel` when no channel mapping is set. Set a private errors destination with `/serverconfig`. Existing panel messages are updated instead of duplicated.
- Retains Bump Pings administrator control, Chat Revive opt-in, giveaway entry, music controls, and persistent component IDs. Existing posted panels may retain old styling until refreshed.
- No new schema migration in Phase 7. Earlier migrations remain active.

## Before deployment

- [ ] Review the development branch; do not promote it automatically.
- [ ] Run `python -m pip install -r requirements.txt`, `python -m compileall -q main.py core cogs dashboard tests`, and `python -m unittest discover -s tests -v` in the intended Python environment.
- [ ] Stop the previous bot before starting a replacement. Use a persistent disk for `DB_PATH` and retain a verified, private snapshot of the original SQLite database. Do not copy a live WAL database as a plain file. Use SQLite's backup API, e.g. `core.database.create_snapshot` for an existing supported EDITH database, and retain the snapshot separately.
- [ ] Test the migration against a copy first. Set `LEGACY_GUILD_ID` to the original Chill-Verse server ID. Compare XP, birthdays, confessions, warnings, tickets and other records before/after; confirm legacy rows are associated only with the original guild.
- [ ] Keep all credentials out of the repository and server audit exports private. Set `DISCORD_TOKEN` securely, use a private operator-only backup vault, and configure `BACKUP_CHANNEL_ID` and `OPERATOR_BACKUP_GUILD_ID`. Verify channel audience, including explicit role/member overrides.
- [ ] Validate required gateway intents, bot and channel permissions, role hierarchy and the existing bot/application IDs. Start with private test guilds and a separate test bot.
- [ ] Confirm all cogs load and slash sync succeeds. Run `/version`, `/help`, and prefix equivalents. On Chill-Verse, run `/securitysetup` to map existing roles/channels and review `/serverconfig`. Do not run layout provisioning unless explicitly desired.
- [ ] Test verified DISBOARD bumps, XP/name/streak, duplicate-event handling, both reminders and administrator-only `/bumpaccess`. Verify the Bump Pings role does not grant unsafe permissions; do not enable self-service.
- [ ] Exercise AutoMod in monitor mode before enforcement. Confirm the intended staff tiers and private logs. Test music alongside existing music bots, rank/XP, tickets, birthdays, welcome, and Chat Revive. Test real voice and audio dependencies on the host.
- [ ] Test a short giveaway with eligible/noneligible members, restart recovery, end, cancellation and reroll; confirm isolation in a second server.
- [ ] Keep AI and dashboard off until explicitly configured. For AI, use low limits and check live API access/billing, privacy and channel restrictions. For dashboard, configure OAuth redirect, HTTPS, secrets and rate limiting; validate administrator access, revocation, forms and mobile/desktop rendering in a real browser.
- [ ] Configure a public operator-monitored `EDITH_CONTACT_EMAIL`; review the privacy and terms notices, establish a private data-request workflow for the database, logs, backups and providers, verify encryption at rest and provider agreements, and test both unauthenticated HTTPS legal pages. Add the real URLs to Discord before requesting App Discovery.
- [ ] For an explicitly selected old backup upload, follow the automatic recovery section in README. Use a fresh DB_PATH, verify the original records, run an owner backup, test recovery, and remove the import message setting only after verification. Keep a private copy of every pre-migration database.
- [ ] Check backup and restore on a copy. Record service logs and health during staged rollout; monitor database growth and API rate limits before inviting public servers.

## Rollback

If the candidate fails, stop it before starting another instance. Preserve a fresh v2 snapshot for investigation. Do not point the prior bot at a migrated database unless its compatibility is established. Restore the pre-upgrade snapshot into a separate path, restore the prior application revision and environment, and reconcile new activity manually (restoring an old snapshot omits activity since that snapshot). Keep all snapshots private and verify restored record counts and server scope.

Limitations: offline tests do not validate Discord availability, real gateway events, production permissions, voice playback, OAuth consent, browser layout, API billing or actual hosting deployment. Do not declare this build production-verified until the checklist is complete.
