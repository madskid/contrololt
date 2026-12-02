from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.api import _merge_cli_onu_rx
from app.drivers import zte
from app.drivers.zte_parsers import parse_power_attenuation
from app.services.graphs import _average_pon_optics, _onu_signal_samples, _signal_sample_due


class PonOpticalGraphTests(unittest.TestCase):
    def test_signal_history_sampling_resumes_at_five_minute_boundary(self):
        self.assertFalse(_signal_sample_due(100.0, 399.0))
        self.assertTrue(_signal_sample_due(100.0, 400.0))

    def test_attenuation_parser_maps_olt_and_onu_rx(self):
        readings = parse_power_attenuation(
            "GPON1-DLNGO-1#show pon power attenuation gpon-onu_1/3/9:22\n"
            "           OLT                  ONU              Attenuation\n"
            "----------------------------------------------------------------------\n"
            " up      Rx :-26.362(dbm)      Tx:2.049(dbm)        28.411(dB)\n"
            " down    Tx :9.256(dbm)        Rx:-19.430(dbm)      28.686(dB)\n"
        )

        self.assertEqual(readings["olt_rx"], -26.362)
        self.assertEqual(readings["onu_rx"], -19.43)
        self.assertEqual(readings["onu_tx"], 2.049)
        self.assertEqual(readings["olt_tx"], 9.256)

    def test_optical_tx_is_averaged_per_pon_and_ignores_missing_values(self):
        averages = _average_pon_optics({
            (1, 2, 3, 1): {"olt_tx": 4.0, "onu_tx": 2.0},
            (1, 2, 3, 2): {"olt_tx": 6.0},
            (1, 2, 4, 1): {"onu_tx": 4.0},
        })

        self.assertEqual(averages, {
            (1, 2, 3): {"olt_tx": 5.0, "onu_tx": 2.0},
            (1, 2, 4): {"onu_tx": 4.0},
        })

    def test_onu_rx_samples_are_saved_per_onu(self):
        from datetime import datetime

        sampled_at = datetime(2026, 12, 2, 3, 0)
        rows = _onu_signal_samples(
            7,
            {(1, 2, 3, 4): {"onu_rx": -19.43, "olt_rx": -26.36}},
            {(1, 2, 3, 4): 123},
            sampled_at,
        )

        self.assertEqual(
            [(row.olt_id, row.metric, row.key, row.ts, row.value) for row in rows],
            [
                (7, "onu_rx", "123", sampled_at, -19.43),
                (7, "olt_rx", "123", sampled_at, -26.36),
            ],
        )

    def test_cli_onu_rx_never_overwrites_olt_rx(self):
        key = (1, 2, 9, 73)
        readings = {key: (-18.67, -25.0)}

        _merge_cli_onu_rx(readings, {key: (-18.63, None)})

        self.assertEqual(readings[key], (-18.67, -25.0))

    def test_cli_onu_rx_fills_missing_snmp_onu_rx(self):
        key = (1, 2, 9, 73)
        readings = {key: (None, -25.0)}

        _merge_cli_onu_rx(readings, {key: (-18.63, None)})

        self.assertEqual(readings[key], (-18.63, -25.0))


class ZtePonOpticalReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_batch_reads_onu_rx_once_per_pon(self):
        state = SimpleNamespace(complete=True, error=False, text="")
        rx = SimpleNamespace(
            complete=True,
            error=False,
            text="gpon-onu_1/3/9:22 -26.362(dBm)",
        )
        cli = SimpleNamespace(run=AsyncMock(side_effect=[state, rx]))

        @asynccontextmanager
        async def open_session(*_args, **_kwargs):
            yield cli

        conn = zte.OltConn(
            id=1, name="OLT", ip="192.0.2.1", telnet_port=23, telnet_user="user",
            telnet_pass="pass", enable_pass="", snmp_community="community", snmp_port=161,
            shelf=1, family="legacy",
        )
        with patch.object(zte.links, "fresh_session", side_effect=open_session):
            states, readings = await zte.live_poll_cli_batch(conn, [(1, 3, 9)])

        self.assertEqual(states, {})
        self.assertEqual(readings, {(1, 3, 9, 22): (-26.362, None)})
        self.assertEqual(cli.run.await_count, 2)

    async def test_live_port_refresh_reads_only_selected_port_optics(self):
        state = SimpleNamespace(complete=True, error=False, text="")
        attenuation = SimpleNamespace(
            complete=True,
            error=False,
            text="up Rx :-26.362(dbm) Tx:2.049(dbm)\n"
                 "down Tx :9.256(dbm) Rx:-19.430(dbm)",
        )
        cli = SimpleNamespace(run=AsyncMock(side_effect=[state, attenuation]))

        @asynccontextmanager
        async def open_session(*_args, **_kwargs):
            yield cli

        conn = zte.OltConn(
            id=1, name="OLT", ip="192.0.2.1", telnet_port=23, telnet_user="user",
            telnet_pass="pass", enable_pass="", snmp_community="community", snmp_port=161,
            shelf=1, family="legacy",
        )
        with patch.object(zte.links, "fresh_session", side_effect=open_session):
            states, readings = await zte.live_poll_cli_port(
                conn, [(1, 3, 9)], [(1, 3, 9, 22)],
            )

        self.assertEqual(states, {})
        self.assertEqual(readings, {(1, 3, 9, 22): {"olt_rx": -26.362, "onu_rx": -19.43}})
        self.assertEqual(cli.run.await_count, 2)

    async def test_live_port_refresh_retries_header_only_attenuation_result(self):
        state = SimpleNamespace(complete=True, error=False, text="")
        header_only = SimpleNamespace(
            complete=True, error=False,
            text="OLT ONU Attenuation\n------------------------------",
        )
        attenuation = SimpleNamespace(
            complete=True,
            error=False,
            text="up Rx :-26.362(dbm) Tx:2.049(dbm)\n"
                 "down Tx :9.256(dbm) Rx:-19.430(dbm)",
        )
        cli = SimpleNamespace(run=AsyncMock(side_effect=[state, header_only, attenuation]))

        @asynccontextmanager
        async def open_session(*_args, **_kwargs):
            yield cli

        conn = zte.OltConn(
            id=1, name="OLT", ip="192.0.2.1", telnet_port=23, telnet_user="user",
            telnet_pass="pass", enable_pass="", snmp_community="community", snmp_port=161,
            shelf=1, family="legacy",
        )
        with patch.object(zte.links, "fresh_session", side_effect=open_session):
            states, readings = await zte.live_poll_cli_port(
                conn, [(1, 3, 9)], [(1, 3, 9, 22)],
            )

        self.assertEqual(states, {})
        self.assertEqual(readings, {(1, 3, 9, 22): {"olt_rx": -26.362, "onu_rx": -19.43}})
        self.assertEqual(cli.run.await_count, 3)

    async def test_poll_reads_attenuation_for_each_online_onu(self):
        response = SimpleNamespace(
            complete=True,
            error=False,
            text="Up Rx:-28.0(dBm) Tx:2.0(dBm)\nDown Rx:-20.0(dBm) Tx:4.0(dBm)",
        )
        cli = SimpleNamespace(run=AsyncMock(return_value=response))

        @asynccontextmanager
        async def open_session(*_args, **_kwargs):
            yield cli

        conn = zte.OltConn(
            id=1, name="OLT", ip="192.0.2.1", telnet_port=23, telnet_user="user",
            telnet_pass="pass", enable_pass="", snmp_community="community", snmp_port=161,
            shelf=1, family="legacy",
        )
        with patch.object(zte.links, "session", side_effect=open_session):
            readings = await zte.poll_cli_optics(conn, [(1, 2, 3, 4)])

        self.assertEqual(readings, {
            (1, 2, 3, 4): {"olt_rx": -28.0, "onu_rx": -20.0, "olt_tx": 4.0, "onu_tx": 2.0},
        })
        cli.run.assert_awaited_once_with(
            "show pon power attenuation gpon-onu_1/2/3:4", overall=30, idle=15,
        )


if __name__ == "__main__":
    unittest.main()
