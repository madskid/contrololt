import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import api_master


class _Scalars:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    def __init__(self, olt, jobs):
        self.rows = iter(([olt], jobs))

    async def scalars(self, _query):
        return _Scalars(next(self.rows))


class UnconfiguredMoveFilteringTests(unittest.IsolatedAsyncioTestCase):
    async def test_hides_target_while_move_is_scheduled_or_running(self):
        olt = SimpleNamespace(id=1, name="OLT", write_enabled=True)
        job = SimpleNamespace(
            target_olt_id=1, target_slot=3, target_pon=8, sn="ZTEG12345678",
        )
        scan = {
            "ok": True,
            "rows": [
                {"shelf": 1, "slot": 3, "pon": 8, "index": 1, "sn": "zteg12345678",
                 "state": "unknown", "model": ""},
                {"shelf": 1, "slot": 3, "pon": 8, "index": 2, "sn": "ZTEG87654321",
                 "state": "unknown", "model": ""},
            ],
            "raw": "", "total": 2,
        }

        @asynccontextmanager
        async def interactive(_olt_id):
            yield

        with (
            patch.object(api_master.zte.links, "interactive", new=interactive),
            patch.object(api_master.zte, "conn_from_row", return_value=object()),
            patch.object(api_master.zte, "scan_uncfg", new_callable=AsyncMock, return_value=scan),
        ):
            result = await api_master.unconfigured(s=_Session(olt, [job]))

        self.assertEqual([item["sn"] for item in result["items"]], ["ZTEG87654321"])
