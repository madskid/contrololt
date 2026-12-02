import unittest
from unittest.mock import AsyncMock, patch

from app.drivers.telnet import TelnetError, TelnetSession


class _Writer:
    def __init__(self):
        self.sent = []

    def write(self, data):
        self.sent.append(data)

    async def drain(self):
        pass

    def is_closing(self):
        return False


class TelnetEnableTests(unittest.IsolatedAsyncioTestCase):
    async def _login_with_prompts(self, prompts):
        writer = _Writer()
        client = TelnetSession("olt", 23)
        client._collect = AsyncMock(side_effect=prompts)
        client.run = AsyncMock()
        with patch("asyncio.open_connection", new=AsyncMock(return_value=(object(), writer))):
            try:
                await client.login("user", "password")
            except BaseException:
                await client.close()
                raise
        return client, writer

    async def test_login_enters_enable_mode_before_returning(self):
        client, writer = await self._login_with_prompts([
            ("olt>", 2),
            ("olt#", 1),
        ])

        self.assertIn(b"enable\r\n", writer.sent)
        self.assertEqual(client.prompt, "olt#")
        client.run.assert_awaited_once_with("terminal length 0", overall=8, idle=5)

    async def test_login_keeps_existing_enable_mode(self):
        client, writer = await self._login_with_prompts([("olt#", 2)])

        self.assertNotIn(b"enable\r\n", writer.sent)
        self.assertEqual(client.prompt, "olt#")

    async def test_login_rejects_session_that_remains_in_user_mode(self):
        with self.assertRaisesRegex(TelnetError, "Failed to enter enable mode"):
            await self._login_with_prompts([
                ("olt>", 2),
                ("olt>", 1),
            ])

    async def test_terminal_input_is_forwarded_without_appending_newline(self):
        client = TelnetSession("olt", 23)
        writer = _Writer()
        client.writer = writer

        await client.send_terminal_data("\x03")

        self.assertEqual(writer.sent, [b"\x03"])


if __name__ == "__main__":
    unittest.main()
