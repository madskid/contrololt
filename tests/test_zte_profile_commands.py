import asyncio
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.drivers import zte
from app.drivers.telnet import CmdResult, TelnetError, TelnetSession
from app.services import provision
from app.drivers.zte import olt_config_command, profile_for


class ZteProfileCommandTests(unittest.TestCase):
    def test_replace_sn_uses_c6xx_running_config_syntax(self):
        conn = type("Conn", (), {"profile": profile_for("c6xx")})()

        self.assertEqual(
            olt_config_command(conn, 1, 3, 4),
            "show running-config-interface gpon_olt-1/3/4",
        )

    def test_legacy_running_config_syntax_is_unchanged(self):
        conn = type("Conn", (), {"profile": profile_for("legacy")})()

        self.assertEqual(
            olt_config_command(conn, 1, 3, 4),
            "show running-config interface gpon-olt_1/3/4",
        )


class SpeedProfileValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_incomplete_profile_listing_does_not_reject_selected_profile(self):
        cli = SimpleNamespace(run=AsyncMock(side_effect=[
            CmdResult(text="Profile name :OTHER-UP", complete=False, error=False),
            CmdResult(text="Profile name :OTHER-DL", complete=False, error=False),
        ]))
        olt = SimpleNamespace(cli_family="legacy")

        await provision.verify_speed_profiles(cli, olt, "UP-50M", "DOWN-50M")

    async def test_complete_profile_listing_rejects_profile_confirmed_missing(self):
        cli = SimpleNamespace(run=AsyncMock(side_effect=[
            CmdResult(text="Profile name :OTHER-UP", complete=True, error=False),
            CmdResult(text="Profile name :DOWN-50M", complete=True, error=False),
        ]))
        olt = SimpleNamespace(cli_family="legacy")

        with self.assertRaisesRegex(provision.PlanError, "UP-50M"):
            await provision.verify_speed_profiles(cli, olt, "UP-50M", "DOWN-50M")


class SpeedProfilePlanTests(unittest.TestCase):
    def test_apply_speed_formats_both_legacy_profile_names(self):
        olt = SimpleNamespace(cli_family="legacy", shelf=1)
        onu = SimpleNamespace(shelf=1, slot=3, pon=2, onu_number=17)

        plan = provision.plan_apply_speed(
            olt, onu, {"dl_profile_id": 1, "ul_profile_id": 2},
            {"ul_name": "UP-50M", "dl_name": "DOWN-50M"},
        )

        self.assertIn("tcont 1 profile UP-50M", plan.commands)
        self.assertIn(
            "gemport 1 traffic-limit downstream DOWN-50M",
            plan.commands,
        )
        self.assertFalse(any(
            command.startswith("gemport 1 traffic-limit upstream ")
            for command in plan.commands
        ))
        self.assertEqual(provision.validate_commands(plan.commands), plan.commands)


class _IncompleteCli(TelnetSession):
    def __init__(self, host="127.0.0.1", port=23, connect_timeout=10, results=None):
        super().__init__(host, port, connect_timeout)
        self.is_closed = False
        self.last_command: tuple[str, float, float, bool] | None = None
        self.results = list(results or [])
        self.commands = []

    @property
    def closed(self):
        return self.is_closed

    async def run(self, cmd, overall=60, idle=20, confirm=False):
        self.last_command = (cmd, overall, idle, confirm)
        self.commands.append(cmd)
        if self.results:
            return self.results.pop(0)
        return CmdResult(text="", complete=False, error=False)

    async def close(self):
        self.is_closed = True


class ZteIncompleteResponseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.conn = zte.OltConn(
            id=1, name="OLT", ip="127.0.0.1", telnet_port=23, telnet_user="user",
            telnet_pass="password", enable_pass="", snmp_community="public",
            snmp_port=161, shelf=1, family="legacy",
        )
        self.registry = zte.LinkRegistry()
        self.cli = _IncompleteCli()
        self.links_patch = patch.object(zte, "links", self.registry)
        self.links_patch.start()
        self.addCleanup(self.links_patch.stop)

    def install_link(self, lane):
        link = zte._Link()
        link.tel, link.sig = self.cli, self.conn.sig
        self.registry._links[(self.conn.id, lane)] = link
        return link

    @asynccontextmanager
    async def open_operator_session(self, *_args, **_kwargs):
        try:
            yield self.cli
        finally:
            await self.cli.close()

    async def test_interactive_work_is_marked_for_background_pollers(self):
        self.assertFalse(self.registry.interactive_pending(self.conn.id))
        async with self.registry.interactive(self.conn.id):
            self.assertTrue(self.registry.interactive_pending(self.conn.id))
        self.assertFalse(self.registry.interactive_pending(self.conn.id))

    async def test_live_port_refresh_yields_to_interactive_work(self):
        state = SimpleNamespace(complete=True, error=False, text="")
        cli = SimpleNamespace(run=AsyncMock(return_value=state))

        @asynccontextmanager
        async def open_session(*_args, **_kwargs):
            yield cli

        with (
            patch.object(self.registry, "fresh_session", side_effect=open_session),
            patch.object(self.registry, "interactive_pending", side_effect=[False, False, True]),
        ):
            states, readings = await zte.live_poll_cli_port(
                self.conn, [(1, 1, 1)], [(1, 1, 1, 1)],
            )

        self.assertEqual(states, {})
        self.assertEqual(readings, {})
        cli.run.assert_awaited_once()

    async def test_onu_status_rejects_incomplete_response(self):
        with (
            patch.object(self.registry, "operator_session", side_effect=self.open_operator_session),
            self.assertRaisesRegex(TelnetError, "ONU optical levels"),
        ):
            await zte.onu_status(self.conn, (1, 1, 1, 1), include_mac=False)
        self.assertTrue(self.cli.closed)

    async def test_onu_status_returns_optics_when_detail_times_out(self):
        self.cli.results = [
            CmdResult(
                text="up Rx :-26.362(dbm) Tx:2.049(dbm)\ndown Tx:9.256(dbm) Rx:-19.430(dbm)",
                complete=True, error=False,
            ),
            CmdResult(text="partial detail", complete=False, error=False),
        ]
        with patch.object(self.registry, "operator_session", side_effect=self.open_operator_session) as session:
            result = await zte.onu_status(self.conn, (1, 1, 1, 1), include_mac=False)

        self.assertEqual(result["optical"]["olt_rx"], -26.362)
        self.assertEqual(result["optical"]["onu_rx"], -19.43)
        self.assertFalse(result["status_valid"])
        self.assertIn("Timed out while reading ONU detail", result["error"])
        session.assert_called_once_with(self.conn, wait=15)
        self.assertEqual(self.cli.commands[0], self.conn.profile.atten_cmd.format(
            **zte.onu_command_format(self.conn, (1, 1, 1, 1)),
        ))
        self.assertTrue(self.cli.closed)

    async def test_operator_session_is_independent_of_diagnostic_and_check_locks(self):
        busy_links = [zte._Link(), zte._Link()]
        for lane, link in zip(("check", "diagnostic"), busy_links):
            await link.lock.acquire()
            self.registry._links[(self.conn.id, lane)] = link

        try:
            with (
                patch.object(self.registry, "operator_session", side_effect=self.open_operator_session) as session,
                self.assertRaisesRegex(TelnetError, "ONU optical levels"),
            ):
                await asyncio.wait_for(
                    zte.onu_status(self.conn, (1, 1, 1, 1), include_mac=False),
                    timeout=0.1,
                )
            session.assert_called_once()
        finally:
            for link in busy_links:
                link.lock.release()

    async def test_operator_session_opens_and_closes_a_fresh_telnet_connection(self):
        session = SimpleNamespace(login=AsyncMock(), close=AsyncMock(), closed=False)
        with patch.object(zte, "TelnetSession", return_value=session):
            async with self.registry.operator_session(self.conn) as cli:
                self.assertIs(cli, session)
        session.login.assert_awaited_once_with("user", "password", "")
        session.close.assert_awaited_once()
        self.assertIsNone(self.registry._sem)
        self.assertIsNot(
            self.registry._priority_semaphore("running_config"),
            self.registry._priority_semaphore("unconfigured"),
        )

    async def test_unconfigured_scan_skips_fallback_when_primary_succeeds_empty(self):
        self.conn.family = "c6xx"
        self.cli.results = [CmdResult(text="No unconfigured ONUs", complete=True, error=False)]

        with patch.object(self.registry, "priority_session", side_effect=self.open_operator_session) as session:
            result = await zte.scan_uncfg(self.conn)

        self.assertEqual(result["rows"], [])
        self.assertTrue(result["ok"])
        session.assert_called_once_with(
            self.conn, pool="unconfigured", lane="unconfigured", wait=30,
        )
        self.assertEqual(self.cli.commands, [self.conn.profile.uncfg_cmd])

    async def test_unconfigured_scan_uses_fallback_when_primary_is_rejected(self):
        self.conn.family = "c6xx"
        self.cli.results = [
            CmdResult(text="% Invalid command", complete=True, error=True),
            CmdResult(text="No unconfigured ONUs", complete=True, error=False),
        ]

        with patch.object(self.registry, "priority_session", side_effect=self.open_operator_session) as session:
            result = await zte.scan_uncfg(self.conn)

        self.assertTrue(result["ok"])
        session.assert_called_once_with(
            self.conn, pool="unconfigured", lane="unconfigured", wait=30,
        )
        self.assertEqual(self.cli.commands, [
            self.conn.profile.uncfg_cmd, self.conn.profile.uncfg_cmd_alt,
        ])

    async def test_onu_mac_rejects_incomplete_response(self):
        link = self.install_link("check")
        with self.assertRaisesRegex(TelnetError, "ONU MAC table"):
            await zte.read_onu_mac(self.conn, (1, 1, 1, 1))
        self.assertIsNone(link.tel)
        self.assertTrue(self.cli.closed)

    async def test_onu_text_rejects_incomplete_response(self):
        with (
            patch.object(self.registry, "priority_session", side_effect=self.open_operator_session) as session,
            self.assertRaisesRegex(TelnetError, "Timed out while running"),
        ):
            await zte.onu_text(self.conn, (1, 1, 1, 1), "config")
        session.assert_called_once_with(
            self.conn, pool="running_config", lane="running_config", wait=30,
        )
        self.assertTrue(self.cli.closed)

    async def test_registration_plan_uses_its_priority_session_pool(self):
        self.cli.results = [
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
        ]
        with patch.object(self.registry, "priority_session", side_effect=self.open_operator_session) as session:
            result = await provision.run_plan(
                self.conn, ["description sample"], priority_pool="registration",
            )

        self.assertTrue(result.ok)
        session.assert_called_once_with(
            self.conn, pool="registration", lane="config", wait=90,
        )
        self.assertEqual(self.cli.commands, ["configure terminal", "description sample", "end"])

    async def test_profile_rejection_is_not_reported_as_success_and_rolls_back(self):
        self.cli.results = [
            CmdResult(text="", complete=True, error=False),
            CmdResult(text=".[Successful]", complete=True, error=False),
            CmdResult(
                text="%Code 63981-GPONRM : Profile does not exist.",
                complete=True,
                error=False,
            ),
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
            CmdResult(text="", complete=True, error=False),
        ]
        commands = [
            "onu 1 type F601 sn ZTEG12345678",
            "wan-ip 1 mode pppoe username subscriber password secret "
            "vlan-profile PPPOE host 1",
        ]
        rollback = ["interface gpon-olt_1/1/1", "no onu 1", "exit"]

        with patch.object(self.registry, "priority_session", side_effect=self.open_operator_session):
            result = await provision.run_plan(
                self.conn, commands, rollback=rollback, priority_pool="registration",
            )

        self.assertFalse(result.ok)
        self.assertTrue(result.rolled_back)
        self.assertIn("Profile does not exist", result.log[2]["output"])
        self.assertEqual(self.cli.commands[-4:], ["interface gpon-olt_1/1/1", "no onu 1", "exit", "end"])


if __name__ == "__main__":
    unittest.main()
