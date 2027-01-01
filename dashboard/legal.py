"""Public legal notices; only operator-approved contact information is rendered."""
import os
import re
from html import escape

LAST_UPDATED = "30 December 2026"


def contact_email():
    value = os.getenv("EDITH_CONTACT_EMAIL", "").strip()
    # Intentionally accept ordinary email addresses only, not arbitrary URI schemes.
    if len(value) <= 254 and re.fullmatch(
        r"[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}", value
    ):
        return value
    return ""


def contact_html():
    email = contact_email()
    if email:
        safe = escape(email, quote=True)
        return f'<a href="mailto:{safe}">{safe}</a>'
    return ("a private support ticket in a server using EDITH, asking the server administrator "
            "to forward your request to Monarch SK. The operator must configure a direct "
            "contact address before public launch.")


def terms_body():
    return f'''<h2>1. About EDITH</h2>
<p>EDITH 2.0 is a community-management Discord application developed by Monarch SK. It provides moderation, XP, giveaways, utility, music, support tickets, birthdays, confessions and optional AI and dashboard features. EDITH is an independent application, not an official product of Discord, OpenAI, Groq or Cloudflare.</p>
<h2>2. Eligibility and acceptable use</h2>
<p>You must meet Discord's minimum age and any applicable local age requirements. Use EDITH only for lawful purposes and follow the <a href="https://discord.com/terms">Discord Terms of Service</a> and <a href="https://discord.com/guidelines">Community Guidelines</a>. Do not use EDITH to harass, exploit, spam, threaten, distribute illegal or adult content, bypass moderation, obtain another person's private data or compromise the service. Do not submit passwords, tokens or sensitive personal information.</p>
<h2>3. Server administration</h2>
<p>Server administrators decide which features, channels and permissions to configure. They are responsible for informing their members about enabled logging, moderation and other data processing, protecting private channels and complying with applicable rules. EDITH does not grant permission to violate another user's rights. Moderation decisions can be reviewed with the relevant server staff. Administrators may require members to complete registration and accept server rules before EDITH assigns a membership role; native Discord screening and channel permissions remain under server administration.</p>
<h2>4. Giveaways and music</h2>
<p>Giveaways and competitions are free to enter. Hosts are responsible for lawful eligibility rules, prizes and fulfillment; EDITH manages entries, competition voting and judging, and winner selection, not payments or external prize delivery. No entry fee, wagering or gambling is permitted. Use music features only for material you may lawfully access and play under the relevant platform's rules.</p>
<h2>5. Optional AI assistance</h2>
<p>When enabled, EDITH's AI feature sends explicit requests to the configured provider (OpenAI, Groq or Cloudflare Workers AI). AI output may be inaccurate or inappropriate and is not professional advice. Review it before relying on it. Do not submit private information, unlawful or harmful content, exploit minors, or attempt to bypass safety measures. Use AI only for safe community conversation. See our <a href="/privacy">Privacy Policy</a> for details.</p>
<h2>6. Availability and changes</h2>
<p>EDITH is provided on an as-available basis. Features may be limited, changed or temporarily unavailable because of maintenance, service limits or third-party outages. Access may be restricted for misuse. Nothing in these terms removes rights or remedies that cannot be excluded under applicable law. Material changes will be described on this page with an updated date.</p>
<h2>7. Contact and complaints</h2>
<p>For EDITH support, abuse reports or questions about these terms, contact {contact_html()}. Do not post private evidence or credentials in public channels.</p>'''


def privacy_body():
    return f'''<h2>1. Who operates EDITH</h2>
<p>EDITH 2.0 is operated by Monarch SK. This notice describes how the bot and its optional administrator dashboard process information when used in Discord servers. For questions or requests, contact {contact_html()}.</p>
<h2>2. Information processed and why</h2>
<ul>
<li><strong>Discord identity and server information:</strong> user, server, role, channel and message IDs; names, avatars, permissions and membership information as needed for commands, server configuration and access checks. Optional self-selected colors, interests, pronouns and notification roles are visible on your Discord profile when assigned; EDITH does not infer age, gender or pronouns from registration information.</li>
<li><strong>Activity and utility:</strong> XP, level, message counts, voice minutes, daily per-channel activity counts and separate message/voice activity XP (no message content or voice recordings for activity analytics), bump events and streaks, revive activity, birthday day/month, AFK reason and original nickname, private voice room ownership, giveaway entries and draws, and competition event IDs, submission message IDs, vote records, staff scores, results and XP rewards.</li>
<li><strong>Member registration:</strong> when a server enables onboarding, EDITH stores the Discord user and server IDs, current join timestamp, rules version and acceptance timestamp, preferred name and reason for joining. Use a preferred name rather than a legal name and do not disclose sensitive information. Birthday registration is required to complete new onboarding forms, uses day and month only (not year), and birthdays may be announced in the server. Registration answers are available privately to authorized server administrators and the bot operator for support and backup.</li>
<li><strong>Safety and support:</strong> enabled moderation features inspect messages for violations. Warnings, staff IDs, reasons and timestamps are recorded; edited/deleted message logs can include text, attachment links and author information. Ticket archives may contain messages, authors, timestamps and attachments or their links and may be sent to the ticket creator.</li>
<li><strong>Confessions:</strong> submissions are stored with server, record ID, content and timestamp, rather than a submitter ID in the confession table, and are posted in the configured channel. Content or surrounding circumstances can still identify a person. Do not include private information.</li>
<li><strong>Dashboard:</strong> Discord OAuth sign-in requests identity and server membership, checks administrator permissions, keeps a temporary session and records server setting changes and the acting administrator.</li>
<li><strong>Music:</strong> search terms or media URLs are processed to look up and play requested audio.</li>
</ul>
<p>These data are used to run requested functionality, administer servers, maintain safety, prevent abuse, recover from failures and enforce usage limits. EDITH is not designed to sell personal data or use it for targeted advertising.</p>
<h2>3. Optional AI integration</h2>
<p>AI is disabled by default and requires operator and server activation. Explicit AI prompts (commands or opted-in direct mentions), plain text in an administrator-enabled AI chat channel displaying a privacy notice, and, if enabled, bounded recent conversation context are sent to the configured provider (OpenAI, Groq or Cloudflare Workers AI) for generation and safety checks. Ordinary chat outside the specifically enabled and disclosed AI channel is not forwarded for assistance. Context is held in RAM and scoped to server, channel, member and visibility; the bot keeps up to three earlier turns and expires inactive context after about 15 minutes. Use <code>/aiclear</code> to clear your current AI context or ask an administrator to disable memory or AI. This does not recall earlier API calls or delete Discord messages.</p>
<p>EDITH stores quota counts and last request times in SQLite, not a persistent AI transcript. AI answers from slash commands, prefix commands, direct mentions and dedicated AI chat are visible to members who can view the configured AI channel and may remain in Discord history and ordinary audit logs. OpenAI Responses API requests use <code>store:false</code>. The selected provider’s own retention and data controls still apply. See <a href="https://developers.openai.com/api/docs/guides/your-data">OpenAI API data controls</a> or <a href="https://console.groq.com/docs/your-data">Groq data controls</a> or <a href="https://developers.cloudflare.com/workers-ai/platform/data-usage/">Cloudflare data controls</a>. Do not submit credentials or confidential data.</p>
<h2>4. Sharing and visibility</h2>
<p>Discord processes bot interactions and messages under its <a href="https://discord.com/privacy">Privacy Policy</a>. Depending on the feature and configuration, information is visible to server members in the selected channel, authorized staff in private logs, or the bot operator for maintenance and backup. The hosting provider processes the application and storage needed to run EDITH; the optional AI service shares explicit requests with the configured provider as explained above. Music searches or URLs are sent to the relevant media provider. Data may also be disclosed when required by applicable law. Service providers may process data in other countries.</p>
<h2>5. Storage, retention and backups</h2>
<p>EDITH stores feature records in a server-scoped SQLite database. Persistent records such as XP, birthdays, onboarding registrations, moderation warnings, confessions and giveaway history currently have no universal automated expiry; the operator must review and remove data when it is no longer needed or deletion is required. Message audit logs are configured for cleanup after three days, subject to permission, volume and service availability. Ticket archives, staff logs and Discord messages may remain until removed by authorized staff or the operator. Daily activity aggregates are pruned after 35 UTC calendar days during scheduled maintenance; lifetime activity XP and counts remain. Public rank cards show top channels only when visible to everyone; private own-profile views can show channels the requester can access. Weekly server activity reports may display members’ activity counts and leaderboard positions. Old AI quota rows are pruned after the seven-day retention window when new requests occur.</p>
<p>If the operator enables backup uploads, SQLite snapshots are sent to an operator-only Discord backup vault; the backup task is designed to retain the latest three successful snapshots. Offline copies, historical backups and Discord archives may still contain older records. Deletion requests require reviewing these copies and removing or preventing restoration of affected information where necessary.</p>
<h2>6. Dashboard cookies and security</h2>
<p>Temporary, necessary cookies support Discord sign-in, OAuth state and session management. The dashboard uses opaque session cookies and stores OAuth access tokens in bounded server RAM for at most one hour. It rechecks administrator authorization for protected operations. Signing out or restarting ends the local session; browser cookies expire separately. The application does not include advertising or analytics scripts. The hosting provider or reverse proxy may retain technical access logs. No system is perfectly secure.</p>
<h2>7. Your choices and data requests</h2>
<p>You may request access, correction or deletion of your EDITH data, and exercise any other rights available under applicable law. Send a private request to {contact_html()}, identifying your Discord user ID, relevant server and requested records. We may verify your identity before acting. Do not include passwords or tokens. Requests will be reviewed and acted on promptly as required; legally required retention may apply. For anonymous confessions, include the server and confession number or message link so the record can be located without identifying other users. For data controlled by server staff or Discord, we may need to coordinate with them. Deleting a Discord message, leaving a server, or uninstalling EDITH does not by itself erase all database records or backups.</p>
<h2>8. Children and changes</h2>
<p>EDITH is intended for users who meet Discord's minimum age and applicable local age rules. If you believe information was collected from an ineligible user, contact the operator privately. This notice will be updated when data practices change.</p>'''
