"""暴露口径：直接放量、经共享站受影响、无影响三分。

口径要点（对应业务约定）：

* 分组只认请求入组时的 ``assigned``，不允许用 ``actual`` 重新分组；
  ``actual != assigned``（临时回落）与跨站承接单独打标。
* 只承认 ``state == "signed"`` 的开关，``proposed`` 不产生任何暴露。
* 共享关系以 ``shares`` 的有效班期（start/end）为准，不能由实际转单向回推。
* 暴露是请求级标签：直接放量（``direct``）、经共享接单点受影响（``shared``）、
  无此影响（``none``）。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .store import DataStore, Request, Share, Switch

DIRECT = "direct"
SHARED = "shared"
NONE = "none"
EXPOSURES = (DIRECT, SHARED, NONE)


@dataclass(frozen=True)
class Exposure:
    exposure: str
    fallback: bool          # 入组 parallel 但实际 serial（临时回落）
    cross_station: bool     # 承接站不在本区域在岗站表内（跨站接单）
    parallel_areas: frozenset[str]  # 承接站当班期间处于并行的其他区域


class SwitchTimeline:
    """按区域汇总已核准开关，给出任一日期的有效方式。"""

    def __init__(self, switches: list[Switch]):
        self._by_area: dict[str, list[Switch]] = {}
        for switch in switches:
            if switch.state != "signed":
                continue  # 未核准开关不改变任何暴露
            self._by_area.setdefault(switch.area, []).append(switch)
        for entries in self._by_area.values():
            entries.sort(key=lambda item: item.effective)

    def mode_on(self, area: str, day: dt.date) -> str:
        mode = "serial"  # 无已核准开关即旧方式
        for switch in self._by_area.get(area, []):
            if switch.effective <= day:
                mode = switch.mode
            else:
                break
        return mode

    def signed_switches(self, area: str) -> list[Switch]:
        return list(self._by_area.get(area, []))


def _share_active(share: Share, day: dt.date) -> bool:
    return share.start <= day and (share.end is None or share.end >= day)


class ExposureClassifier:
    def __init__(self, store: DataStore):
        self.timeline = SwitchTimeline(store.switches)
        self._home_stations: dict[str, set[str]] = {}
        self._station_shares: dict[str, list[Share]] = {}
        for share in store.shares:
            self._home_stations.setdefault(share.area, set()).add(share.station)
            self._station_shares.setdefault(share.station, []).append(share)

    def station_areas_on(self, station: str, day: dt.date) -> frozenset[str]:
        """该接单点在指定日期的当班区域（依赖有效班期，不看实际转单）。"""
        return frozenset(
            share.area
            for share in self._station_shares.get(station, [])
            if _share_active(share, day)
        )

    def parallel_areas_at(self, station: str, day: dt.date) -> frozenset[str]:
        return frozenset(
            area
            for area in self.station_areas_on(station, day)
            if self.timeline.mode_on(area, day) == "parallel"
        )

    def classify(self, request: Request) -> Exposure:
        day = request.opened
        fallback = request.assigned == "parallel" and request.actual == "serial"
        cross_station = request.station not in self._home_stations.get(request.area, set())

        own_parallel = (
            request.assigned == "parallel"
            and self.timeline.mode_on(request.area, day) == "parallel"
        )
        if own_parallel:
            exposure = DIRECT
        else:
            others = frozenset(
                area
                for area in self.parallel_areas_at(request.station, day)
                if area != request.area
            )
            exposure = SHARED if others else NONE
        return Exposure(exposure, fallback, cross_station, others if not own_parallel else frozenset())


def classify_all(store: DataStore) -> dict[str, Exposure]:
    classifier = ExposureClassifier(store)
    return {row.request: classifier.classify(row) for row in store.requests}
