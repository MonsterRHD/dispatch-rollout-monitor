"""共享接单点影响分析。

核准新的开通或回落范围前，值班人需要看到：目标区域的接单点在有效班期内
与哪些区域共享，这些区域当前是已通过、仍在观察还是未切换，以及历史上
有多少请求经共享站暴露。影响完全由 ``shares`` 班期和已核准开关推导，
不参考实际转单。
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .exposure import DIRECT, SHARED, ExposureClassifier
from .store import DataStore, Share
from .windows import Window


@dataclass(frozen=True)
class SharedLink:
    station: str
    area: str
    share: Share
    mode_today: str


@dataclass(frozen=True)
class AreaImpact:
    target_area: str
    as_of: dt.date
    links: tuple[SharedLink, ...]
    affected_areas: tuple[str, ...]
    passed_areas: tuple[str, ...]
    observing_areas: tuple[str, ...]
    switched_off_areas: tuple[str, ...]


def shared_links(store: DataStore, area: str, as_of: dt.date) -> tuple[SharedLink, ...]:
    """目标区域在当日仍在岗的接单点，及其同站当班的全部区域。"""
    classifier = ExposureClassifier(store)
    links: list[SharedLink] = []
    own_stations = {
        share.station
        for share in store.shares
        if share.area == area and share.start <= as_of
        and (share.end is None or share.end >= as_of)
    }
    for station in sorted(own_stations):
        for other in sorted(classifier.station_areas_on(station, as_of)):
            share = next(
                item for item in store.shares
                if item.area == other and item.station == station
                and item.start <= as_of and (item.end is None or item.end >= as_of)
            )
            links.append(
                SharedLink(
                    station=station,
                    area=other,
                    share=share,
                    mode_today=classifier.timeline.mode_on(other, as_of),
                )
            )
    return tuple(links)


def impact_for_area(store: DataStore, area: str, as_of: dt.date,
                    passed_areas: set[str] | None = None) -> AreaImpact:
    """汇总受影响区域并按当前开关状态分组（proposed 一律视为未切换）。"""
    classifier = ExposureClassifier(store)
    links = shared_links(store, area, as_of)
    affected = sorted({link.area for link in links if link.area != area})
    switched_off = sorted(
        other for other in affected
        if classifier.timeline.mode_on(other, as_of) == "serial"
    )
    passed = sorted(other for other in affected if other in (passed_areas or set()))
    observing = sorted(
        other for other in affected
        if other not in switched_off and other not in (passed_areas or set())
    )
    return AreaImpact(
        target_area=area,
        as_of=as_of,
        links=links,
        affected_areas=tuple(affected),
        passed_areas=tuple(passed),
        observing_areas=tuple(observing),
        switched_off_areas=tuple(switched_off),
    )


def shared_exposure_requests(store: DataStore, area: str, window: Window):
    """窗口内该区域经共享站受影响（而非直接放量）的请求。"""
    classifier = ExposureClassifier(store)
    rows = []
    for request in window.requests:
        if request.area != area:
            continue
        exposure = classifier.classify(request)
        if exposure.exposure == SHARED:
            rows.append((request, exposure))
    return rows


def direct_requests(store: DataStore, area: str, window: Window):
    classifier = ExposureClassifier(store)
    return [
        request for request in window.requests
        if request.area == area and classifier.classify(request).exposure == DIRECT
    ]
