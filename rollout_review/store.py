"""只读装载 ``data/`` 下的交换集合并建立索引。

数据契约见 ``docs/data.md``：所有字段值均为字符串，解析在本模块完成，
业务层不再直接处理字符串转换。
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

ASSIGN_MODES = {"parallel", "serial"}
COHORTS = {"protected", "new"}
SWITCH_STATES = {"signed", "proposed"}


def parse_date(value: str) -> dt.date:
    return dt.date.fromisoformat(value)


def parse_datetime(value: str) -> dt.datetime:
    return dt.datetime.fromisoformat(value)


def _read_rows(name: str, directory: Path) -> list[dict[str, str]]:
    if not name.replace("_", "").isalnum():
        raise ValueError("集合名不合法")
    with (directory / f"{name}.json").open(encoding="utf-8") as source:
        content = json.load(source)
    fields, key, rows = content["fields"], content["key"], content["rows"]
    if key not in fields or len(fields) != len(set(fields)) or not isinstance(rows, list):
        raise ValueError(f"{name} 的字段登记无效")
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != set(fields):
            raise ValueError(f"{name} 有不符合字段登记的记录")
        if not all(isinstance(value, str) for value in row.values()):
            raise ValueError(f"{name} 的字段值必须是字符串")
        if not row[key] or row[key] in seen:
            raise ValueError(f"{name} 的记录键缺失或重复")
        seen.add(row[key])
    return rows


@dataclass(frozen=True)
class Plan:
    id: str
    phase: str
    start: dt.date
    end: dt.date
    look_dates: tuple[dt.date, ...]
    horizon_days: int
    benefit_minutes: float
    harm_limit: float
    alpha: float


@dataclass(frozen=True)
class Share:
    id: str
    area: str
    station: str
    start: dt.date
    end: dt.date | None  # 空串表示仍在岗


@dataclass(frozen=True)
class Request:
    request: str
    opened: dt.date
    area: str
    phase: str
    assigned: str
    actual: str
    station: str
    cohort: str


@dataclass(frozen=True)
class Result:
    request: str
    first_minutes: int
    withdrawn: bool
    displaced: bool
    met_promise: bool
    observed_at: dt.date


@dataclass(frozen=True)
class Switch:
    id: str
    area: str
    mode: str
    state: str
    effective: dt.date
    reason: str


@dataclass(frozen=True)
class Booking:
    booking: str
    related_request: str
    station: str
    promised: dt.datetime
    fulfilled: dt.datetime | None


@dataclass
class DataStore:
    plans: list[Plan]
    shares: list[Share]
    requests: list[Request]
    results: dict[str, Result]
    switches: list[Switch]
    bookings: list[Booking]

    @property
    def plan_by_phase(self) -> dict[str, Plan]:
        return {plan.phase: plan for plan in self.plans}

    @property
    def request_map(self) -> dict[str, Request]:
        return {row.request: row for row in self.requests}

    @property
    def areas(self) -> list[str]:
        return sorted({row.area for row in self.requests})


def load_store(directory: Path | str = DATA_DIR) -> DataStore:
    """装载并交叉校验全部集合。"""
    directory = Path(directory)
    raw = {path.stem: _read_rows(path.stem, directory) for path in sorted(directory.glob("*.json"))}

    plans = [
        Plan(
            id=row["id"],
            phase=row["phase"],
            start=parse_date(row["start"]),
            end=parse_date(row["end"]),
            look_dates=tuple(parse_date(v) for v in row["look_dates"].split(",")),
            horizon_days=int(row["horizon_days"]),
            benefit_minutes=float(row["benefit_minutes"]),
            harm_limit=float(row["harm_limit"]),
            alpha=float(row["alpha"]),
        )
        for row in raw["phase_plan"]
    ]
    shares = [
        Share(
            id=row["id"],
            area=row["area"],
            station=row["station"],
            start=parse_date(row["start"]),
            end=parse_date(row["end"]) if row["end"] else None,
        )
        for row in raw["shares"]
    ]
    requests = [
        Request(
            request=row["request"],
            opened=parse_date(row["opened"]),
            area=row["area"],
            phase=row["phase"],
            assigned=row["assigned"],
            actual=row["actual"],
            station=row["station"],
            cohort=row["cohort"],
        )
        for row in raw["requests"]
    ]
    results = {
        row["request"]: Result(
            request=row["request"],
            first_minutes=int(row["first_minutes"]),
            withdrawn=row["withdrawn"] == "1",
            displaced=row["displaced"] == "1",
            met_promise=row["met_promise"] == "1",
            observed_at=parse_date(row["observed_at"]),
        )
        for row in raw["results"]
    }
    switches = [
        Switch(
            id=row["id"],
            area=row["area"],
            mode=row["mode"],
            state=row["state"],
            effective=parse_date(row["effective"]),
            reason=row["reason"],
        )
        for row in raw["switches"]
    ]
    bookings = [
        Booking(
            booking=row["booking"],
            related_request=row["related_request"],
            station=row["station"],
            promised=parse_datetime(row["promised"]),
            fulfilled=parse_datetime(row["fulfilled"]) if row["fulfilled"] else None,
        )
        for row in raw["bookings"]
    ]

    _validate(plans, shares, requests, results, switches, bookings)
    return DataStore(plans, shares, requests, results, switches, bookings)


def _validate(
    plans: list[Plan],
    shares: list[Share],
    requests: list[Request],
    results: dict[str, Result],
    switches: list[Switch],
    bookings: list[Booking],
) -> None:
    phases = {plan.phase for plan in plans}
    request_ids = {row.request for row in requests}
    for row in requests:
        if row.assigned not in ASSIGN_MODES or row.actual not in ASSIGN_MODES:
            raise ValueError(f"{row.request} 的指派/实际方式取值非法")
        if row.cohort not in COHORTS:
            raise ValueError(f"{row.request} 的保护范围取值非法")
        if row.phase not in phases:
            raise ValueError(f"{row.request} 引用了未登记的方案阶段")
    if set(results) != request_ids:
        raise ValueError("results 与 requests 必须一一对应")
    for row in switches:
        if row.state not in SWITCH_STATES or row.mode not in ASSIGN_MODES:
            raise ValueError(f"开关 {row.id} 的状态或方式取值非法")
    for booking in bookings:
        if booking.related_request not in request_ids:
            raise ValueError(f"预约 {booking.booking} 引用了不存在的请求")
    # 同一方案的复看时点必须递增且落在方案期之后
    for plan in plans:
        if list(plan.look_dates) != sorted(plan.look_dates):
            raise ValueError(f"方案 {plan.id} 的复看时点未按时间登记")
        if not 0 < plan.alpha < 1 or not 0 <= plan.harm_limit <= 1:
            raise ValueError(f"方案 {plan.id} 的误判预算或保护上限非法")
