from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app import api


class _Scalars:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    def __init__(self, olt, onus):
        self.olt = olt
        self.onus = onus

    async def get(self, _model, _key):
        return self.olt

    async def scalars(self, _query):
        return _Scalars(self.onus)

    async def commit(self):
        pass


class _StatusSession:
    def __init__(self, onu, olt):
        self.onu = onu
        self.olt = olt

    async def get(self, model, _key):
        return self.onu if model is api.ONU else self.olt

    async def commit(self):
        pass


class _QueuedSession:
    def __init__(self, olt, onus):
        self.olt = olt
        self.onus = onus
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def get(self, model, _key):
        return self.olt if model is api.OLT else None

    async def scalars(self, _query):
        return _Scalars(self.onus)

    async def commit(self):
        self.committed = True


class LiveRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_diagnostics_returns_cached_readings_and_queues_zte_refresh(self):
        onu = SimpleNamespace(
            id=3, olt_id=1, hidden_duplicate=False, shelf=1, slot=2, pon=9, onu_number=73,
            status="online", phase_state="working", rx_power=-18.67, olt_rx_power=None,
        )
        olt = SimpleNamespace(id=1, name="OLT", vendor="zte")
        session = _Session(olt, [onu])
        request = SimpleNamespace(state=SimpleNamespace(allowed_olt_ids=None))

        with (
            patch.object(api, "_queue_diagnostic_optics") as queue_refresh,
            patch.object(api.zte, "live_poll_cli_port", new_callable=AsyncMock) as live_poll_port,
        ):
            result = await api.live_refresh_onus(
                request, olt_id=1, slot=None, pon=None, cli_ids=[3], diagnostics=True, s=session,
            )

        self.assertTrue(result["queued"])
        self.assertEqual(result["changes"], [{
            "id": 3, "status": "online", "phase_state": "working",
            "rx_power": -18.67, "olt_rx_power": None,
        }])
        queue_refresh.assert_called_once_with(1, [3])
        live_poll_port.assert_not_awaited()

    async def test_queued_diagnostic_refresh_persists_optics_to_database(self):
        onu = SimpleNamespace(
            id=3, olt_id=1, hidden_duplicate=False, shelf=1, slot=2, pon=9, onu_number=73,
            status="online", phase_state="working", rx_power=None, olt_rx_power=None,
            status_changed_at=None, updated_at=None,
        )
        olt = SimpleNamespace(id=1, vendor="zte")
        session = _QueuedSession(olt, [onu])
        conn = object()

        with (
            patch.object(api, "SessionLocal", return_value=session),
            patch.object(api.zte, "conn_from_row", return_value=conn),
            patch.object(api.zte, "live_poll_cli_port", new_callable=AsyncMock, return_value=(
                {}, {(1, 2, 9, 73): {"onu_rx": -19.43, "olt_rx": -26.362}},
            )),
            patch.object(api.bus, "publish", new_callable=AsyncMock) as publish,
        ):
            await api._refresh_diagnostic_optics(1, [3])

        self.assertEqual(onu.rx_power, -19.43)
        self.assertEqual(onu.olt_rx_power, -26.362)
        self.assertTrue(session.committed)
        publish.assert_awaited_once()

    async def test_diagnostics_queues_selected_onu_without_waiting_for_live_optics(self):
        onu = SimpleNamespace(
            id=3, olt_id=1, hidden_duplicate=False, shelf=1, slot=2, pon=9, onu_number=73,
            status="online", phase_state="working", rx_power=-18.67, olt_rx_power=-18.60,
        )
        olt = SimpleNamespace(id=1, name="OLT", vendor="zte")
        session = _Session(olt, [onu])
        request = SimpleNamespace(state=SimpleNamespace(allowed_olt_ids=None))

        with (
            patch.object(api, "_queue_diagnostic_optics") as queue_refresh,
            patch.object(api.zte, "poll_snmp", new_callable=AsyncMock) as poll_snmp,
            patch.object(api.zte, "live_poll_cli_batch", new_callable=AsyncMock) as live_poll_batch,
            patch.object(api.zte, "live_poll_cli_port", new_callable=AsyncMock) as live_poll_port,
        ):
            result = await api.live_refresh_onus(
                request, olt_id=1, slot=None, pon=None, cli_ids=[3], diagnostics=True, s=session,
            )

        self.assertTrue(result["queued"])
        self.assertEqual(result["changes"][0]["rx_power"], -18.67)
        self.assertEqual(result["changes"][0]["olt_rx_power"], -18.60)
        queue_refresh.assert_called_once_with(1, [3])
        poll_snmp.assert_not_awaited()
        live_poll_batch.assert_not_awaited()
        live_poll_port.assert_not_awaited()

    async def test_queued_diagnostic_refresh_clears_saved_optics_when_live_status_is_los(self):
        onu = SimpleNamespace(
            id=3, olt_id=1, hidden_duplicate=False, shelf=1, slot=2, pon=9, onu_number=73,
            status="online", phase_state="working", rx_power=-18.67, olt_rx_power=-25.0,
            status_changed_at=None, updated_at=None,
        )
        olt = SimpleNamespace(id=1, name="OLT", vendor="zte")
        session = _QueuedSession(olt, [onu])
        conn = object()

        with (
            patch.object(api, "SessionLocal", return_value=session),
            patch.object(api.zte, "conn_from_row", return_value=conn),
            patch.object(api.zte, "live_poll_cli_port", new_callable=AsyncMock, return_value=(
                {(1, 2, 9, 73): ("los", "LOS")},
                {(1, 2, 9, 73): {"onu_rx": -18.63, "olt_rx": -26.0}},
            )),
            patch.object(api.sync, "counts_for", new_callable=AsyncMock, return_value={1: {}}),
            patch.object(api.bus, "publish", new_callable=AsyncMock),
        ):
            await api._refresh_diagnostic_optics(1, [3])

        self.assertEqual(onu.status, "los")
        self.assertIsNone(onu.rx_power)
        self.assertIsNone(onu.olt_rx_power)
        self.assertTrue(session.committed)

    async def test_status_saves_fresh_optics_when_detail_phase_times_out(self):
        onu = SimpleNamespace(
            id=3, olt_id=1, shelf=1, slot=2, pon=9, onu_number=73,
            status="online", phase_state="working", rx_power=-24.09, olt_rx_power=-35.58,
            distance_m=None, auth_date=None,
        )
        olt = SimpleNamespace(id=1, vendor="zte", cli_family="legacy")
        session = _StatusSession(onu, olt)
        conn = object()
        reading = {
            "status": "unknown", "status_valid": False, "phase_state": "",
            "fields": {}, "history": [], "optical": {"onu_rx": -19.43, "olt_rx": -26.362},
            "mac": {"ok": False}, "raw": {"detail": "partial", "attenuation": "fresh"},
            "error": "Timed out while reading ONU detail information",
        }

        with (
            patch.object(api, "_onu_ctx", new_callable=AsyncMock, return_value=(onu, olt, conn, (1, 2, 9, 73))),
            patch.object(api.zte, "onu_status", new_callable=AsyncMock, return_value=reading),
            patch.object(api.bus, "publish", new_callable=AsyncMock),
            patch.object(api.sync, "counts_for", new_callable=AsyncMock, return_value={1: {}}),
        ):
            result = await api.onu_status(3, summary=False, s=session)

        self.assertEqual(onu.rx_power, -19.43)
        self.assertEqual(onu.olt_rx_power, -26.362)
        self.assertEqual(onu.status, "online")
        self.assertEqual(result["optical"], reading["optical"])

    async def test_get_status_clears_saved_optics_when_live_status_is_los(self):
        onu = SimpleNamespace(
            id=3, olt_id=1, shelf=1, slot=2, pon=9, onu_number=73,
            status="online", phase_state="working", rx_power=-18.67, olt_rx_power=-25.0,
            distance_m=None, auth_date=None,
        )
        olt = SimpleNamespace(id=1, vendor="zte", cli_family="legacy")
        session = _StatusSession(onu, olt)
        conn = object()
        reading = {
            "status": "los", "status_valid": True, "phase_state": "LOS",
            "fields": {}, "history": [], "optical": {
                "onu_rx": -19.43, "olt_rx": -26.362, "onu_tx": 2.0, "olt_tx": 9.0,
                "att_up": 28.0, "att_down": 29.0,
            },
            "mac": {"ok": False}, "raw": {"detail": "", "attenuation": ""},
            "error": "",
        }

        with (
            patch.object(api, "_onu_ctx", new_callable=AsyncMock, return_value=(onu, olt, conn, (1, 2, 9, 73))),
            patch.object(api.zte, "onu_status", new_callable=AsyncMock, return_value=reading),
            patch.object(api.bus, "publish", new_callable=AsyncMock),
            patch.object(api.sync, "counts_for", new_callable=AsyncMock, return_value={1: {}}),
        ):
            result = await api.onu_status(3, summary=False, s=session)

        self.assertEqual(onu.status, "los")
        self.assertIsNone(onu.rx_power)
        self.assertIsNone(onu.olt_rx_power)
        self.assertTrue(all(value is None for value in result["optical"].values()))
