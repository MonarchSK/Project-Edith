# Project EDITH — 2.0 development

Phase 1 is a compatibility-first core and SQLite upgrade. **This branch is not yet suitable for public multi-server deployment.** Existing levels, AFK records, birthdays and some channel routing are still global; Phase 2 will migrate and integrate server isolation.

## Local setup

Use Python 3.10+ (the tests were run on Python 3.12).

1. Install dependencies: `python -m pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and configure the existing bot token and channel IDs. Never commit credentials or database files.
3. Run `python -m unittest discover -s tests -v` (offline tests with mocked Discord sync).
4. Run `python main.py` only in a private test environment using a test bot token.

## Database safety

* A valid local database takes precedence over remote backups. The local file is never automatically overwritten.
* If the local database is missing, the bot searches the most recent 100 messages in the configured backup channel for SQLite files uploaded by that same bot account. Invalid SQLite candidates are skipped. A valid snapshot is installed atomically without overwriting any existing file.
* If the configured vault is inaccessible or contains only invalid trusted snapshots, startup stops rather than creating a replacement empty database. A new database is allowed when no configured backup exists, or the scanned history contains no trusted snapshots and is shorter than the recovery window.
* An invalid local database or missing main database with SQLite sidecars requires manual recovery. Preserve the main file and sidecars before attempting recovery.
* Migration version 1 retains legacy tables and data, adds guild settings and lookup indexes, and upgrades the older bump table if needed. Existing commands still use their legacy tables.
* Backups use SQLite's online backup API to include committed WAL data. Backups contain member data; keep the vault private and restricted to the appropriate operators.

Before upgrading a deployed instance, stop the old process and make a separate verified SQLite snapshot (including committed WAL changes). Keep the original database and use a test bot for the first startup. Do not run two bot instances using the same database or token. If recovery is required, copy a verified snapshot into a new location while the bot is stopped and set `DB_PATH` accordingly.

The global prefix remains compatible with `.` and `;`; `BOT_PREFIX` may add another prefix. Per-server settings storage is available but is not wired into command routing yet.

## Phase 1 scope

Core schema, recovery, snapshot generation, environment configuration, settings storage, and offline tests. Public guild isolation, permissions hardening, the new UI, AutoMod, giveaways, dashboard and AI are planned for subsequent phases.
