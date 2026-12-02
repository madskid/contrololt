from contextlib import asynccontextmanager
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app import api_mikrotik
from app.api_mikrotik import (
    _cached_wan_ip_result,
    _has_ambiguous_pppoe_matches,
    _one_pppoe_match_per_user,
    _read_missing_onu_macs,
    _routers_for_olt,
)
from app.drivers.mikrotik import MikroClient


class AmbiguousPppoeMatchesTests(unittest.TestCase):
    def test_multiple_pppoe_users_for_one_onu_are_ambiguous(self):
        matches = [
            {"mac_compact": "80F1A87AE278", "username": "first-user"},
            {"mac_compact": "AABBCCDDEEFF", "username": "second-user"},
        ]

        self.assertTrue(_has_ambiguous_pppoe_matches(matches))

    def test_one_pppoe_user_across_sessions_is_not_ambiguous(self):
        matches = [
            {"mac_compact": "80F1A87AE278", "username": "one-user"},
            {"mac_compact": "AABBCCDDEEFF", "username": "one-user"},
        ]

        self.assertFalse(_has_ambiguous_pppoe_matches(matches))

    def test_multiple_sessions_for_the_configured_user_are_not_ambiguous(self):
        matches = [
            {"mac_compact": "80F1A87AE278", "username": "one-user"},
            {"mac_compact": "80F1A87AE278", "username": "ONE-USER"},
        ]

        self.assertFalse(_has_ambiguous_pppoe_matches(matches))

    def test_no_matches_are_not_ambiguous(self):
        self.assertFalse(_has_ambiguous_pppoe_matches([]))

    def test_multiple_sessions_for_one_user_are_collapsed_to_one(self):
        matches = [
            {"username": "one-user", "router": "ROUTER", "mac_compact": "AABBCCDDEEFF", "ip": "10.0.0.2"},
            {"username": "ONE-USER", "router": "ROUTER", "mac_compact": "001122334455", "ip": "10.0.0.3"},
        ]

        self.assertEqual(len(_one_pppoe_match_per_user(matches)), 1)

    def test_explicit_olt_router_link_overrides_name_matching(self):
        purwosari = SimpleNamespace(id=1, name="ROUTER PURWOSARI")
        other = SimpleNamespace(id=2, name="ROUTER OTHER")
        olt = SimpleNamespace(vendor="cdata", name="EPON PURWOSARI", mikrotik_router_id=2)

        self.assertEqual(_routers_for_olt([purwosari, other], olt), [other])

    def test_unlinked_cdata_olt_keeps_name_matching(self):
        purwosari = SimpleNamespace(id=1, name="ROUTER PURWOSARI")
        other = SimpleNamespace(id=2, name="ROUTER OTHER")
        olt = SimpleNamespace(vendor="cdata", name="EPON PURWOSARI", mikrotik_router_id=None)

        self.assertEqual(_routers_for_olt([purwosari, other], olt), [purwosari])


class CachedWanIpTests(unittest.TestCase):
    def test_cached_matches_are_formatted_as_last_known_results(self):
        row = SimpleNamespace(
            router="Router A", username="subscriber", mac="AA:BB:CC:DD:EE:FF",
            mac_compact="AABBCCDDEEFF", ip="192.0.2.10", updated_at=datetime.now(),
        )

        result = _cached_wan_ip_result([row])

        self.assertTrue(result["cached"])
        self.assertEqual(result["matches"][0]["url"], "http://192.0.2.10/")
        self.assertEqual(result["matches"][0]["username"], "subscriber")
        self.assertEqual(result["active_sessions"], 0)

    def test_empty_cached_result_has_no_matches(self):
        result = _cached_wan_ip_result([])

        self.assertEqual(result["matches"], [])
        self.assertTrue(result["cached"])


class TargetedPppoeLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_queries_router_for_one_username_and_only_pppoe_sessions(self):
        client = MikroClient("router", "user", "password")
        client._print = AsyncMock(return_value=[
            {"name": "subscriber", "service": "pppoe"},
            {"name": "subscriber", "service": "pptp"},
        ])

        result = await client.pppoe_active_for_user("subscriber")

        client._print.assert_awaited_once()
        self.assertIn("?name=subscriber", client._print.await_args.args)
        self.assertEqual(result, [{"name": "subscriber", "service": "pppoe"}])


class MissingOnuMacLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_wan_refresh_reads_and_persists_missing_olt_mac(self):
        onu = SimpleNamespace(id=91001, shelf=1, slot=2, pon=1, onu_number=1)
        olt = SimpleNamespace(id=91)
        session = SimpleNamespace(
            scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
            commit=AsyncMock(),
        )
        rows = [{"mac": "5c:3a:3d:3a:17:d5"}]

        @asynccontextmanager
        async def interactive(_olt_id):
            yield

        try:
            with (
                patch.object(api_mikrotik.zte.links, "interactive", side_effect=interactive),
                patch.object(api_mikrotik.zte, "conn_from_row", return_value=object()),
                patch.object(api_mikrotik.zte, "read_onu_mac", new=AsyncMock(
                    return_value={"ok": True, "rows": rows},
                )) as read_mac,
                patch.object(api_mikrotik.sync, "store_onu_macs", new=AsyncMock(return_value=True)) as store,
            ):
                macs, error = await _read_missing_onu_macs(session, onu, olt)

            self.assertEqual(macs, ["5c:3a:3d:3a:17:d5"])
            self.assertIsNone(error)
            read_mac.assert_awaited_once()
            store.assert_awaited_once_with(session, onu.id, rows)
            session.commit.assert_awaited_once()
        finally:
            api_mikrotik._ONU_MAC_EMPTY_RETRY.pop(onu.id, None)
            api_mikrotik._ONU_MAC_SCAN_LOCKS.pop(onu.id, None)

    async def test_empty_olt_mac_scan_is_throttled(self):
        onu = SimpleNamespace(id=91002, shelf=1, slot=2, pon=1, onu_number=1)
        olt = SimpleNamespace(id=92)
        session = SimpleNamespace(
            scalars=AsyncMock(return_value=SimpleNamespace(all=lambda: [])),
            commit=AsyncMock(),
        )

        @asynccontextmanager
        async def interactive(_olt_id):
            yield

        try:
            with (
                patch.object(api_mikrotik.zte.links, "interactive", side_effect=interactive),
                patch.object(api_mikrotik.zte, "conn_from_row", return_value=object()),
                patch.object(api_mikrotik.zte, "read_onu_mac", new=AsyncMock(
                    return_value={"ok": True, "rows": []},
                )) as read_mac,
            ):
                first = await _read_missing_onu_macs(session, onu, olt)
                second = await _read_missing_onu_macs(session, onu, olt)

            self.assertEqual(first[0], [])
            self.assertIn("no learned MAC", first[1])
            self.assertEqual(second[0], [])
            self.assertIn("checked recently", second[1])
            read_mac.assert_awaited_once()
        finally:
            api_mikrotik._ONU_MAC_EMPTY_RETRY.pop(onu.id, None)
            api_mikrotik._ONU_MAC_SCAN_LOCKS.pop(onu.id, None)


if __name__ == "__main__":
    unittest.main()
