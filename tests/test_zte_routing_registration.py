from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app import api_write
from app.services import provision
from app.services.provision import plan_register, plan_routing_vlan_update, validate_commands


class ZteRoutingRegistrationTests(unittest.TestCase):
    def test_legacy_registration_uses_vlan_profile_matching_the_requested_vlan(self):
        profile = "onu profile vlan PPPOE tag-mode tag cvlan 810 pri 7"

        self.assertEqual(
            provision.pppoe_vlan_profile_for_vlan(profile, 810),
            "PPPOE",
        )
        self.assertEqual(
            provision.pppoe_vlan_profile_for_vlan(
                "onu profile vlan VLAN-822 tag-mode tag cvlan 822 pri 7", 822,
            ),
            "VLAN-822",
        )

    def test_legacy_vlan_profile_lookup_rejects_missing_or_ambiguous_mappings(self):
        with self.assertRaisesRegex(provision.PlanError, "No OLT VLAN profile"):
            provision.pppoe_vlan_profile_for_vlan(
                "onu profile vlan PPPOE tag-mode tag cvlan 810 pri 7", 822,
            )
        with self.assertRaisesRegex(provision.PlanError, "Multiple OLT VLAN profiles"):
            provision.pppoe_vlan_profile_for_vlan(
                "onu profile vlan PPPOE tag-mode tag cvlan 810 pri 7\n"
                "onu profile vlan VLAN-810 tag-mode tag cvlan 810 pri 7",
                810,
            )

    def test_c320_registers_pppoe_using_the_discovered_vlan_profile(self):
        olt = SimpleNamespace(cli_family="legacy", shelf=1)
        plan = plan_register(
            olt,
            {
                "slot": 2,
                "pon": 1,
                "sn": "ZTEG12345678",
                "onu_type": "F601",
                "name": "ONU-4",
                "vlan": 810,
                "mode": "routing",
                "service": "PPPOE",
                "pppoe_user": "subscriber",
                "pppoe_password": "secret123",
            },
            {
                "ul_name": "UP-50M",
                "dl_name": "DOWN-50M",
                "used": set(),
                "pppoe_vlan_profile": "PPPOE",
            },
        )

        self.assertIn(
            "wan-ip 1 mode pppoe username subscriber password secret123 "
            "vlan-profile PPPOE host 1",
            plan.commands,
        )
        self.assertEqual(validate_commands(plan.commands), plan.commands)

    def test_pppoe_credentials_update_uses_the_discovered_legacy_vlan_profile(self):
        olt = SimpleNamespace(cli_family="legacy", shelf=1)
        onu = SimpleNamespace(
            shelf=1,
            slot=2,
            pon=1,
            onu_number=1,
            vlan=810,
            mode="routing",
        )

        plan = provision.plan_pppoe_credentials(
            olt,
            onu,
            {"pppoe_user": "subscriber", "pppoe_password": "secret123"},
            {"pppoe_vlan_profile": "PPPOE"},
        )

        self.assertIn(
            "wan-ip 1 mode pppoe username subscriber password secret123 "
            "vlan-profile PPPOE host 1",
            plan.commands,
        )
        self.assertEqual(validate_commands(plan.commands), plan.commands)

    def test_c300_routing_vlan_update_uses_omci_format(self):
        olt = SimpleNamespace(cli_family="legacy", shelf=1)
        onu = SimpleNamespace(
            shelf=1,
            slot=3,
            pon=1,
            onu_number=6,
            name="KABANG-SANTI",
            sn="ZTEG12345678",
        )
        interface_config = "service-port 1 vport 1 user-vlan 822 vlan 822"
        mng_config = (
            "service INTERNET gemport 1 vlan 822\n"
            "wan-ip 1 mode pppoe username kabang-santi password 1234 vlan-profile VLAN-822\n"
            "host 1\n"
            "vlan port veip_1 mode hybrid"
        )

        plan = plan_routing_vlan_update(olt, onu, 823, interface_config, mng_config)

        self.assertIn("service-port 1 vport 1 user-vlan 823 vlan 823", plan.commands)
        self.assertIn("service INTERNET gemport 1 vlan 823", plan.commands)
        self.assertIn(
            "wan-ip 1 mode pppoe username kabang-santi password 1234 vlan-profile VLAN-823 host 1",
            plan.commands,
        )
        self.assertEqual(validate_commands(plan.commands), plan.commands)

    def test_c300_routing_registration_uses_omci_pppoe_commands(self):
        olt = SimpleNamespace(cli_family="legacy", shelf=1)
        plan = plan_register(
            olt,
            {
                "slot": 3,
                "pon": 1,
                "sn": "ZTEG12345678",
                "onu_type": "F601",
                "name": "ONU-4",
                "vlan": 819,
                "mode": "routing",
                "service": "INTERNET",
                "pppoe_user": "subscriber",
                "pppoe_password": "secret123",
            },
            {"ul_name": "UP-30M", "dl_name": "DOWN-30M", "used": set()},
        )

        self.assertIn("service-port 1 vport 1 user-vlan 819 vlan 819", plan.commands)
        self.assertIn("service-port 1 description ONU-4", plan.commands)
        self.assertIn("gemport 1 traffic-limit downstream DOWN-30M", plan.commands)
        self.assertIn("service INTERNET gemport 1 vlan 819", plan.commands)
        self.assertIn(
            "wan-ip 1 mode pppoe username subscriber password secret123 vlan-profile VLAN-819 host 1",
            plan.commands,
        )
        self.assertFalse(any(command == "host 1" for command in plan.commands))
        self.assertNotIn("pppoe 1 nat enable user subscriber password secret123", plan.commands)
        self.assertEqual(validate_commands(plan.commands), plan.commands)

    def test_c300_routing_vlan_update_accepts_inline_host_binding(self):
        olt = SimpleNamespace(cli_family="legacy", shelf=1)
        onu = SimpleNamespace(
            shelf=1,
            slot=3,
            pon=1,
            onu_number=6,
            name="KABANG-SANTI",
            sn="ZTEG12345678",
        )
        interface_config = "service-port 1 vport 1 user-vlan 822 vlan 822"
        mng_config = (
            "service INTERNET gemport 1 vlan 822\n"
            "wan-ip 1 mode pppoe username kabang-santi password secret123 "
            "vlan-profile VLAN-822 host 1\n"
            "vlan port veip_1 mode hybrid"
        )

        plan = plan_routing_vlan_update(olt, onu, 823, interface_config, mng_config)

        self.assertIn(
            "wan-ip 1 mode pppoe username kabang-santi password secret123 vlan-profile VLAN-823 host 1",
            plan.commands,
        )
        self.assertFalse(any(command == "host 1" for command in plan.commands))
        self.assertEqual(validate_commands(plan.commands), plan.commands)

    def test_c6xx_bridge_registration_does_not_add_routing_only_commands(self):
        olt = SimpleNamespace(cli_family="c6xx", shelf=1)
        plan = plan_register(
            olt,
            {
                "slot": 3,
                "pon": 1,
                "sn": "ZTEG12345678",
                "onu_type": "F601",
                "name": "ONU-4",
                "vlan": 819,
                "mode": "bridge",
                "service": "INTERNET",
            },
            {"ul_name": "UP-30M", "dl_name": "DOWN-30M", "used": set()},
        )

        self.assertNotIn("service-port 1 description apip", plan.commands)
        self.assertNotIn("qos traffic-policy DOWN-30M direction egress", plan.commands)
        self.assertNotIn("wan 1 service internet host 1", plan.commands)

    def test_c6xx_routing_registration_includes_wan_binding_and_vport_qos(self):
        olt = SimpleNamespace(cli_family="c6xx", shelf=1)
        plan = plan_register(
            olt,
            {
                "slot": 3,
                "pon": 1,
                "sn": "ZTEG12345678",
                "onu_type": "F601",
                "name": "ONU-4",
                "vlan": 819,
                "mode": "routing",
                "service": "INTERNET",
                "pppoe_user": "subscriber",
                "pppoe_password": "secret123",
            },
            {"ul_name": "UP-30M", "dl_name": "DOWN-30M", "used": set()},
        )

        self.assertIn("service-port 1 user-vlan 819 vlan 819", plan.commands)
        self.assertIn("service-port 1 description apip", plan.commands)
        self.assertIn("qos traffic-policy DOWN-30M direction egress", plan.commands)
        self.assertIn(
            "wan-ip ipv4 mode pppoe username subscriber password secret123 "
            "vlan-profile PPPoE host 1",
            plan.commands,
        )
        self.assertIn("wan 1 service internet host 1", plan.commands)
        self.assertEqual(validate_commands(plan.commands), plan.commands)


class LegacyPppoeProfileLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_lookup_uses_registration_pool_and_caches_result(self):
        olt = SimpleNamespace(id=987)
        conn = object()
        cache_key = (olt.id, 810)
        api_write._LEGACY_PPPOE_PROFILE_CACHE.pop(cache_key, None)
        cli = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(
            error=False,
            complete=True,
            text="onu profile vlan PPPOE tag-mode tag cvlan 810 pri 7",
        )))

        @asynccontextmanager
        async def open_session(*_args, **_kwargs):
            yield cli

        try:
            with (
                patch.object(api_write.zte, "conn_from_row", return_value=conn),
                patch.object(api_write.zte.links, "priority_session", side_effect=open_session) as session,
            ):
                first = await api_write._legacy_pppoe_vlan_profile(olt, 810)
                second = await api_write._legacy_pppoe_vlan_profile(olt, 810)

            self.assertEqual(first, "PPPOE")
            self.assertEqual(second, "PPPOE")
            session.assert_called_once_with(conn, pool="registration", lane=None, wait=30)
            cli.run.assert_awaited_once_with("show running-config", overall=900, idle=45)
        finally:
            api_write._LEGACY_PPPOE_PROFILE_CACHE.pop(cache_key, None)


if __name__ == "__main__":
    unittest.main()
