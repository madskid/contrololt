import unittest
from types import SimpleNamespace

from app.drivers.telnet import CmdResult
from app.drivers import zte_parsers as P
from app.services.onu_moves import _verify_sn_available
from app.services.provision import PlanError, plan_register


class VerifyDestinationSerialTests(unittest.TestCase):
    def test_known_not_registered_response_allows_move(self):
        result = CmdResult(
            text="% Error 62310-gponsrv: No related information to show.",
            complete=True,
            error=True,
        )

        _verify_sn_available(result, "FHTTC184492D")

    def test_existing_serial_rejects_move(self):
        result = CmdResult(
            text="gpon-onu_1/2/15:67",
            complete=True,
            error=False,
        )

        with self.assertRaisesRegex(PlanError, "already registered"):
            _verify_sn_available(result, "FHTTC184492D")

    def test_other_cli_errors_and_incomplete_responses_still_fail(self):
        with self.assertRaisesRegex(PlanError, "Permission denied"):
            _verify_sn_available(
                CmdResult(text="% Error: Permission denied", complete=True, error=True),
                "FHTTC184492D",
            )


class MoveWithoutDownloadLimitTests(unittest.TestCase):
    def test_move_preserves_source_without_downstream_limit(self):
        source_config = """\
Building configuration...
interface gpon-onu_1/2/15:53
  name SARTIYEM
  tcont 1 name t1 profile GPON-1G
  gemport 1 name g1 tcont 1
  service-port 1 vport 1 user-vlan 805 vlan 805
!
end
pon-onu-mng gpon-onu_1/2/15:53
  service ServiceName gemport 1 vlan 805
!
"""
        source = next(row for row in P.parse_running_config(source_config) if row["onu_number"] == 53)
        self.assertEqual(source["up_profile"], "GPON-1G")
        self.assertEqual(source["dl_profile"], "")

        plan = plan_register(
            SimpleNamespace(cli_family="legacy", shelf=1),
            {
                "slot": 3, "pon": 8, "sn": "ZTEG12345678", "onu_type": "F622",
                "name": "SARTIYEM", "vlan": 805, "mode": "bridge", "service": "ServiceName",
            },
            {"used": set(), "ul_name": "GPON-1G", "dl_name": "", "skip_dl_limit": True},
        )

        self.assertIn("tcont 1 name ServiceName profile GPON-1G", plan.commands)
        self.assertIn("service-port 1 vport 1 user-vlan 805 vlan 805", plan.commands)
        self.assertNotIn("gemport 1 traffic-limit downstream", "\n".join(plan.commands))

    def test_download_profile_remains_required_for_regular_registration(self):
        with self.assertRaisesRegex(PlanError, "Select download and upload"):
            plan_register(
                SimpleNamespace(cli_family="legacy", shelf=1),
                {
                    "slot": 3, "pon": 8, "sn": "ZTEG12345678", "onu_type": "F622",
                    "name": "SARTIYEM", "vlan": 805, "mode": "bridge", "service": "ServiceName",
                },
                {"used": set(), "ul_name": "GPON-1G", "dl_name": ""},
            )
        with self.assertRaisesRegex(PlanError, "incomplete response: empty response"):
            _verify_sn_available(
                CmdResult(text="", complete=False, error=False),
                "FHTTC184492D",
            )
