"""可追溯查询：核准依据、处置后状态、未清承诺与下一轮对照面。"""
from __future__ import annotations

from dataclasses import dataclass

from .decisions import DecisionEntry, DecisionLog
from .exposure import DIRECT, NONE, SHARED, classify_all
from .review import WindowReport, evaluate_window
from .store import DataStore
from .windows import Window, build_windows


@dataclass(frozen=True)
class ApprovalTrace:
    entry: DecisionEntry
    window_reports: tuple[WindowReport, ...]
    report_by_key: dict[str, WindowReport]


def trace_approval(store: DataStore, log: DecisionLog, seq: int) -> ApprovalTrace:
    """一次核准引用了哪几个观察窗口，以及这些窗口当时的证据结论。"""
    entries = log.entries()
    entry = next((item for item in entries if item.seq == seq), None)
    if entry is None:
        raise KeyError(f"日志中不存在第 {seq} 条处置")
    exposures = classify_all(store)
    reports = {
        window.key: evaluate_window(store, window, exposures)
        for window in build_windows(store)
    }
    missing = [key for key in entry.window_keys if key not in reports]
    if missing:
        raise KeyError(f"处置引用的窗口已不存在: {missing}")
    return ApprovalTrace(
        entry=entry,
        window_reports=tuple(reports[key] for key in entry.window_keys),
        report_by_key={key: reports[key] for key in entry.window_keys},
    )


def rolled_back_areas(store: DataStore, log: DecisionLog) -> dict[str, DecisionEntry]:
    """处置发生后已改回 serial 的区域（含登记的已核准回落与本地模拟回落）。"""
    result: dict[str, DecisionEntry] = {}
    for entry in log.entries():
        if entry.action == "approve_fallback" and entry.mode == "serial":
            result[entry.area] = entry
    for switch in store.switches:
        if switch.state == "signed" and switch.mode == "serial" and switch.reason == "fallback":
            result.setdefault(
                switch.area,
                DecisionEntry(
                    seq=0, timestamp=switch.effective.isoformat(),
                    action="approve_fallback", area=switch.area, mode="serial",
                    effective=switch.effective.isoformat(), reason=switch.reason,
                    window_keys=(), affected_areas=(), outstanding_bookings=(),
                    evidence_verdict="registered", prev_hash="", entry_hash="registered",
                ),
            )
    return dict(sorted(result.items()))


def outstanding_commitments(store: DataStore) -> list[dict[str, object]]:
    """仍负有原承诺的预约（履约字段为空），回落不能取消这些承诺。"""
    request_map = store.request_map
    rows = []
    for booking in store.bookings:
        if booking.fulfilled is not None:
            continue
        request = request_map[booking.related_request]
        rows.append({
            "booking": booking.booking,
            "related_request": booking.related_request,
            "area": request.area,
            "station": booking.station,
            "promised": booking.promised.isoformat(),
            "cohort": request.cohort,
            "assigned": request.assigned,
            "actual": request.actual,
        })
    return rows


def next_round_comparison_areas(store: DataStore, latest_window: Window) -> dict[str, list[str]]:
    """下一轮仍有对照可解释的区域。

    直接放量组与无影响组同时存在的区域才可做组间解释；仅经共享受影响的
    区域单列，不能充当干净对照或直接扩展依据。
    """
    exposures = classify_all(store)
    buckets: dict[str, set[str]] = {DIRECT: set(), NONE: set(), SHARED: set()}
    for request in latest_window.requests:
        buckets[exposures[request.request].exposure].add(request.area)
    comparable = sorted(buckets[DIRECT] & buckets[NONE])
    shared_only = sorted(buckets[SHARED] - buckets[DIRECT])
    clean_controls = sorted(buckets[NONE] - buckets[DIRECT])
    return {
        "comparable_treatment_areas": comparable,
        "shared_only_areas": shared_only,
        "clean_control_areas": clean_controls,
    }


def exposure_breakdown(store: DataStore, window: Window) -> dict[str, dict[str, int]]:
    """按区域列出三种暴露的请求量，并附临时回落/跨站承接计数。"""
    exposures = classify_all(store)
    breakdown: dict[str, dict[str, int]] = {}
    for request in window.requests:
        label = exposures[request.request]
        row = breakdown.setdefault(request.area, {
            DIRECT: 0, SHARED: 0, NONE: 0, "fallback": 0, "cross_station": 0,
        })
        row[label.exposure] += 1
        row["fallback"] += int(label.fallback)
        row["cross_station"] += int(label.cross_station)
    return dict(sorted(breakdown.items()))
