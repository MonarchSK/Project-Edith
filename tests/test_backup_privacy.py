"""Backup channel content must not be copied into community message logs."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.audit import AuditLogs


class BackupPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_backup_messages_and_threads_do_not_enter_audit_logs(self):
        cog=SimpleNamespace(get_or_create_audit_channel=AsyncMock())
        with patch("config.BACKUP_CHANNEL_ID",100):
            for channel in (SimpleNamespace(id=100), SimpleNamespace(id=101,parent_id=100)):
                msg=SimpleNamespace(author=SimpleNamespace(bot=False),guild=SimpleNamespace(id=1),channel=channel)
                await AuditLogs.on_message_delete(cog,msg)
                await AuditLogs.on_message_edit(cog,msg,msg)
                await AuditLogs.on_bulk_message_delete(cog,[msg])
        cog.get_or_create_audit_channel.assert_not_awaited()
