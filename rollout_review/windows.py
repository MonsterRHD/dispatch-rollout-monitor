"""观察轮次与结果窗口的成熟口径。

每个方案阶段登记了若干复看时点（``look_dates``）和履约窗口长度
（``horizon_days``）。一笔请求在 ``opened + horizon_days <= 复看时点``
时才算成熟；成熟只由日期决定，与履约回执是否已经到达无关——迟到的回执
不会让一个未成熟区域被当作自动达标。

同一阶段多次查看同一批数据时，窗口只会扩大不会缩小，证据按窗口快照固定。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .store import DataStore, Plan, Request


@dataclass(frozen=True)
class Window:
    phase: str
    look_date: dt.date
    horizon_days: int
    plan_id: str
    requests: tuple[Request, ...]

    @property
    def key(self) -> str:
        return f"{self.phase}@{self.look_date.isoformat()}"

    def maturity_day(self, request: Request) -> dt.date:
        return request.opened + dt.timedelta(days=self.horizon_days)

    def is_mature(self, request: Request) -> bool:
        return self.maturity_day(request) <= self.look_date


def build_windows(store: DataStore) -> list[Window]:
    """按方案登记生成全部观察窗口（每阶段每个复看时点一个）。"""
    windows: list[Window] = []
    for plan in store.plans:
        phase_requests = [row for row in store.requests if row.phase == plan.phase]
        for look_date in plan.look_dates:
            mature = tuple(
                row
                for row in phase_requests
                if row.opened + dt.timedelta(days=plan.horizon_days) <= look_date
            )
            windows.append(
                Window(
                    phase=plan.phase,
                    look_date=look_date,
                    horizon_days=plan.horizon_days,
                    plan_id=plan.id,
                    requests=mature,
                )
            )
    return windows


def plan_for_window(store: DataStore, window: Window) -> Plan:
    return store.plan_by_phase[window.phase]


def receipt_readiness(store: DataStore, window: Window) -> dict[str, object]:
    """回执齐备情况：迟到回执单独计数，不参与成熟判定。"""
    ready = late = 0
    for request in window.requests:
        observed = store.results[request.request].observed_at
        if observed <= window.look_date:
            ready += 1
        else:
            late += 1
    return {
        "mature": len(window.requests),
        "receipts_ready_at_look": ready,
        "late_receipts": late,
    }
