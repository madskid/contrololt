"""Collect OLT-level graph data from standard/validated sources:
 - if_in / if_out : bit/s per interface (PON & uplink) from IF-MIB ifHCIn/OutOctets
 - pon_rx         : average Rx of online ONUs per PON (from ONU database data)
 - pon_olt_tx/pon_onu_tx : average optical Tx of online ONUs and OLT per PON (ZTE CLI)
 - onu_status     : ONU count per status
 - up_rx/up_tx/up_temp : uplink optical module Rx/Tx/temperature (`show interface optical-module-info`)
OLT temperature/fan/CPU/memory require ZTE-specific OIDs/commands that are not available yet."""
import asyncio
import logging
import re
import time
from datetime import timedelta

from sqlalchemy import delete, func, select

from app.config import settings
from app.db import SessionLocal
from app.drivers import hioso, zte
from app.drivers.snmp import SnmpError
from app.models import GraphSample, OLT, ONU, utcnow
from app.services import sync

log = logging.getLogger("smartolt.graphs")
IF_KEEP = re.compile(r"^(?:(?:gpon[-_]olt|x?gei|ge|fei|smartgroup)[-_]\S+|gpon_\d+/\d+/\d+)$", re.I)
_PREV: dict[tuple, tuple] = {}     # (olt_id, ifname) -> (monotonic_ts, in_octets, out_octets)
_PON_OPTICAL_LAST: dict[int, float] = {}
_ONU_SIGNAL_LAST: dict[int, float] = {}
ONU_SIGNAL_SAMPLE_INTERVAL = 300


def _signal_sample_due(last_sample: float | None, now: float) -> bool:
    return last_sample is None or now - last_sample >= ONU_SIGNAL_SAMPLE_INTERVAL


def _average_pon_optics(readings: dict[tuple, dict[str, float]]) -> dict[tuple, dict[str, float]]:
    totals: dict[tuple, dict[str, list[float]]] = {}
    for (shelf, slot, pon, _), levels in readings.items():
        bucket = totals.setdefault((shelf, slot, pon), {"olt_tx": [], "onu_tx": []})
        for metric in ("olt_tx", "onu_tx"):
            if levels.get(metric) is not None:
                bucket[metric].append(levels[metric])
    return {
        key: {metric: sum(values) / len(values) for metric, values in bucket.items() if values}
        for key, bucket in totals.items()
    }


def _onu_signal_samples(
    olt_id: int,
    readings: dict[tuple, dict[str, float]],
    onu_ids: dict[tuple, int],
    sampled_at,
) -> list[GraphSample]:
    rows = []
    for key, levels in readings.items():
        onu_id = onu_ids.get(key)
        if onu_id is None:
            continue
        for field, metric in (("onu_rx", "onu_rx"), ("olt_rx", "olt_rx")):
            value = levels.get(field)
            if value is not None:
                rows.append(GraphSample(
                    olt_id=olt_id, metric=metric, key=str(onu_id),
                    ts=sampled_at, value=float(value),
                ))
    return rows


def is_pon(name: str) -> bool:
    return bool(re.match(r"^(?:gpon[-_]olt[-_]\S+|gpon_\d+/\d+/\d+)$", name, re.I))


async def sample_olt(olt_id: int) -> int:
    async with SessionLocal() as s:
        olt = await s.get(OLT, olt_id)
        if not olt:
            return 0
        if olt.vendor == "cdata":
            return 0
        olt_name = olt.name
        hioso_conn = None
        zte_conn = None
        try:
            if olt.vendor == "hioso":
                hioso_conn = hioso.client_from_row(olt)
            else:
                zte_conn = zte.conn_from_row(olt)
        except ValueError as exc:
            log.warning("Graph sampling for %s skipped: %s", olt.name, exc)
            return 0
    now, rows = utcnow(), []
    try:
        if hioso_conn is not None:
            table = await hioso.read_interfaces(hioso_conn)
            mono = time.monotonic()
            for name, (_, in_octets, out_octets) in table.items():
                prev = _PREV.get((olt_id, name))
                _PREV[(olt_id, name)] = (mono, in_octets, out_octets)
                if prev and mono > prev[0] and in_octets >= prev[1] and out_octets >= prev[2]:
                    dt = mono - prev[0]
                    rows.append(GraphSample(olt_id=olt_id, metric="if_in", key=name, ts=now,
                                            value=(in_octets - prev[1]) * 8 / dt))
                    rows.append(GraphSample(olt_id=olt_id, metric="if_out", key=name, ts=now,
                                            value=(out_octets - prev[2]) * 8 / dt))
        elif zte_conn is not None:
            table = await zte.snmp_if_table(zte_conn, with_counters=True)
            mono = time.monotonic()
            for name, r in table.items():
                if not IF_KEEP.match(name) or r.get("in") is None or r.get("out") is None:
                    continue
                prev = _PREV.get((olt_id, name))
                _PREV[(olt_id, name)] = (mono, r["in"], r["out"])
                if prev and mono > prev[0] and r["in"] >= prev[1] and r["out"] >= prev[2]:
                    dt = mono - prev[0]
                    rows.append(GraphSample(olt_id=olt_id, metric="if_in", key=name, ts=now,
                                            value=(r["in"] - prev[1]) * 8 / dt))
                    rows.append(GraphSample(olt_id=olt_id, metric="if_out", key=name, ts=now,
                                            value=(r["out"] - prev[2]) * 8 / dt))
    except SnmpError as exc:
        log.info("Traffic graph for %s skipped: %s", olt_name, exc)
    if zte_conn is not None:
        try:   # Uplink optical module Rx/Tx/temperature (the command does not support copper ports).
            async with SessionLocal() as s:
                cfg, _ = await sync.load_info(s, olt_id, "uplinks")
            ports = [n for n, c in cfg.items() if c.get("admin") != "Disabled"]
            if ports:
                for name, d in (await zte.read_optical(zte_conn, ports)).items():
                    for metric, key in (("up_rx", "rx"), ("up_tx", "tx"), ("up_temp", "temp")):
                        if d[key] is not None:
                            rows.append(GraphSample(olt_id=olt_id, metric=metric, key=name, ts=now, value=d[key]))
        except Exception as exc:
            log.info("Optical graph for %s skipped: %s", olt_name, exc)
    optical_interval = max(settings.graph_interval, settings.poll_interval * max(1, settings.cli_rx_every))
    mono = time.monotonic()
    pon_optical_due = mono - _PON_OPTICAL_LAST.get(olt_id, float("-inf")) >= optical_interval
    signal_sample_due = _signal_sample_due(_ONU_SIGNAL_LAST.get(olt_id), mono)
    if zte_conn is not None and (pon_optical_due or signal_sample_due):
        if pon_optical_due:
            _PON_OPTICAL_LAST[olt_id] = mono
        try:
            async with SessionLocal() as s:
                online_onus = (await s.execute(
                    select(ONU.id, ONU.shelf, ONU.slot, ONU.pon, ONU.onu_number)
                    .where(ONU.olt_id == olt_id, ONU.status == "online")
                )).all()
            onu_ids = {tuple(row[1:]): row[0] for row in online_onus}
            onu_keys = list(onu_ids)
            readings = await zte.poll_cli_optics(zte_conn, onu_keys) if onu_keys else {}
            if pon_optical_due:
                for pon_key, levels in _average_pon_optics(readings).items():
                    for metric, value in levels.items():
                        rows.append(GraphSample(
                            olt_id=olt_id, metric=f"pon_{metric}",
                            key=f"{pon_key[1]}/{pon_key[2]}", ts=now, value=value,
                        ))
            if signal_sample_due:
                signal_sampled_at = utcnow()
                rows.extend(_onu_signal_samples(olt_id, readings, onu_ids, signal_sampled_at))
                if readings:
                    _ONU_SIGNAL_LAST[olt_id] = mono
        except (zte.TelnetError, zte.BusyError, asyncio.TimeoutError, OSError, ValueError) as exc:
            log.info("ONU signal/PON optical graph for %s skipped: %s", olt_name, exc)
    async with SessionLocal() as s:
        for slot, pon, avg in (await s.execute(
                select(ONU.slot, ONU.pon, func.avg(ONU.rx_power))
                .where(ONU.olt_id == olt_id, ONU.status == "online", ONU.rx_power.is_not(None))
                .group_by(ONU.slot, ONU.pon))).all():
            rows.append(GraphSample(olt_id=olt_id, metric="pon_rx", key=f"{slot}/{pon}", ts=now, value=float(avg)))
        counts = (await sync.counts_for(s, olt_id)).get(olt_id)
        for st in ("online", "offline", "los", "power_fail"):
            if counts:
                rows.append(GraphSample(olt_id=olt_id, metric="onu_status", key=st, ts=now, value=counts.get(st, 0)))
        s.add_all(rows)
        await s.commit()
    return len(rows)


async def cleanup(days: int | None = None) -> int:
    days = days or int(__import__("os").getenv("GRAPH_RETENTION_DAYS", "14"))
    async with SessionLocal() as s:
        res = await s.execute(delete(GraphSample).where(GraphSample.ts < utcnow() - timedelta(days=days)))
        await s.commit()
        return res.rowcount or 0
