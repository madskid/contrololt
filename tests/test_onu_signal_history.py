from datetime import datetime
from types import SimpleNamespace
from typing import cast
import unittest

from fastapi import HTTPException, Request
from fastapi.dependencies.utils import request_params_to_args
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import onu_signal_history, router


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    def __init__(self, onu, rows):
        self.onu = onu
        self.rows = rows

    async def get(self, _model, _onu_id):
        return self.onu

    async def execute(self, _query):
        return _Rows(self.rows)


class OnuSignalHistoryTests(unittest.IsolatedAsyncioTestCase):
    def test_query_string_accepts_the_supported_hour_windows(self):
        route = next(
            route for route in router.routes
            if getattr(route, "path", None) == "/api/onus/{onu_id}/signal-history"
        )
        for value in ("24", "168"):
            parsed, errors = request_params_to_args(route.dependant.query_params, {"hours": value})
            self.assertEqual(errors, [])
            self.assertEqual(parsed, {"hours": int(value)})

    async def test_history_combines_onu_and_olt_rx_for_each_sample_time(self):
        timestamp = datetime(2026, 12, 2, 3, 0)
        onu = SimpleNamespace(id=12, olt_id=3, hidden_duplicate=False)
        session = _Session(onu, [
            ("onu_rx", timestamp, -19.43),
            ("olt_rx", timestamp, -26.36),
        ])
        request = cast(Request, SimpleNamespace(state=SimpleNamespace(allowed_olt_ids=None)))

        result = await onu_signal_history(12, request, 24, cast(AsyncSession, session))

        self.assertEqual(result["hours"], 24)
        self.assertEqual(result["samples"], [{
            "time": "2026-12-02T03:00:00Z",
            "onu_rx": -19.43,
            "olt_rx": -26.36,
        }])

    async def test_history_hides_onus_outside_limited_account_access(self):
        onu = SimpleNamespace(id=12, olt_id=3, hidden_duplicate=False)
        request = cast(Request, SimpleNamespace(state=SimpleNamespace(allowed_olt_ids={4})))

        with self.assertRaises(HTTPException) as error:
            await onu_signal_history(12, request, 168, cast(AsyncSession, _Session(onu, [])))

        self.assertEqual(error.exception.status_code, 404)

    async def test_history_rejects_unsupported_hour_windows(self):
        request = cast(Request, SimpleNamespace(state=SimpleNamespace(allowed_olt_ids=None)))
        with self.assertRaises(HTTPException) as error:
            await onu_signal_history(12, request, 25, cast(AsyncSession, _Session(None, [])))
        self.assertEqual(error.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
