"""本地模拟的核准、回落与审计日志。

所有处置只写入运行目录（默认 ``runtime/``），不修改 ``data/`` 登记资料，
也不连接真实派单系统。审计日志逐条哈希链接，任何一次处置都能回溯到它
引用的观察窗口、共享影响面和当时仍负有的预约承诺。

关键约束：

* 回落开关的生效日必须晚于当前证据窗口，开关只影响新生派单；
  已发生的暴露留在原窗口证据里，不能改写，也不允许把回落前的请求
  混入新的证据窗口（窗口按 ``opened`` 与方案期固定）。
* 未核准（proposed）开关不产生暴露；核准动作必须引用可解释的窗口证据，
  且保护项未通过的区域不得核准放量。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from .exposure import ExposureClassifier
from .impact import impact_for_area
from .review import WindowReport
from .store import DataStore, Switch

RUNTIME_DIR = Path(__file__).resolve().parent.parent / "runtime"
LOG_NAME = "decisions.log.jsonl"
STATE_NAME = "simulated_switches.json"


class DecisionError(ValueError):
    """处置不满足前置条件。"""


@dataclass(frozen=True)
class DecisionEntry:
    seq: int
    timestamp: str
    action: str            # approve_expand / approve_fallback / continue_trial
    area: str
    mode: str
    effective: str
    reason: str
    window_keys: tuple[str, ...]
    affected_areas: tuple[str, ...]
    outstanding_bookings: tuple[str, ...]
    evidence_verdict: str
    prev_hash: str
    entry_hash: str

    def to_dict(self) -> dict[str, object]:
        return {
            "seq": self.seq,
            "timestamp": self.timestamp,
            "action": self.action,
            "area": self.area,
            "mode": self.mode,
            "effective": self.effective,
            "reason": self.reason,
            "window_keys": list(self.window_keys),
            "affected_areas": list(self.affected_areas),
            "outstanding_bookings": list(self.outstanding_bookings),
            "evidence_verdict": self.evidence_verdict,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
        }


class DecisionLog:
    def __init__(self, runtime_dir: Path | str = RUNTIME_DIR):
        self.runtime_dir = Path(runtime_dir)
        self.log_path = self.runtime_dir / LOG_NAME
        self.state_path = self.runtime_dir / STATE_NAME

    # ---------- 读取 ----------
    def entries(self) -> list[DecisionEntry]:
        if not self.log_path.exists():
            return []
        entries = []
        for line in self.log_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            payload = json.loads(line)
            entries.append(DecisionEntry(**{**payload,
                                            "window_keys": tuple(payload["window_keys"]),
                                            "affected_areas": tuple(payload["affected_areas"]),
                                            "outstanding_bookings": tuple(payload["outstanding_bookings"])}))
        self._verify_chain(entries)
        return entries

    def _verify_chain(self, entries: list[DecisionEntry]) -> None:
        previous = ""
        for index, entry in enumerate(entries):
            if entry.seq != index + 1 or entry.prev_hash != previous:
                raise DecisionError("审计日志顺序或哈希链断裂")
            if entry.entry_hash != _hash_payload(entry, previous):
                raise DecisionError(f"第 {entry.seq} 条日志哈希不匹配")
            previous = entry.entry_hash

    def simulated_switches(self) -> list[dict[str, str]]:
        if not self.state_path.exists():
            return []
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    # ---------- 写入 ----------
    def _append(self, entry: DecisionEntry) -> None:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as target:
            target.write(json.dumps(entry.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")

    def record(
        self,
        *,
        action: str,
        area: str,
        mode: str,
        effective: dt.date,
        reason: str,
        window_reports: list[WindowReport],
        store: DataStore,
        as_of: dt.date,
        passed_areas: set[str] | None = None,
        require_area_eligible: bool = True,
    ) -> DecisionEntry:
        if effective <= as_of:
            raise DecisionError("处置生效日必须晚于核准当日，只能影响新生派单")
        if not window_reports:
            raise DecisionError("核准必须引用至少一个已走满的观察窗口")
        for report in window_reports:
            if report.readiness["mature"] == 0:
                raise DecisionError(f"窗口 {report.window_key} 没有成熟证据，不能作为核准依据")
        if action == "approve_expand":
            if require_area_eligible:
                # 复看窗口逐期扩大；至少有一个已成熟窗口给出可解释通过，
                # 且引用的所有窗口都没有反证（该区域保护项越线即否决）。
                eligible_windows = [
                    report.window_key for report in window_reports
                    if area in report.area_verdicts and report.area_verdicts[area].eligible
                ]
                contradicted = [
                    report.window_key for report in window_reports
                    if area in report.area_verdicts
                    and report.area_verdicts[area].harm is not None
                    and report.area_verdicts[area].harm.observed_breach
                ]
                if contradicted:
                    raise DecisionError(
                        f"区域 {area} 在引用窗口 {contradicted} 中保护项越线，"
                        "收益不能抵掉越过保护线的改约"
                    )
                if not eligible_windows:
                    raise DecisionError(
                        f"区域 {area} 在全部引用窗口中都未同时通过收益与保护项"
                    )
            elif "insufficient_evidence" in {report.verdict for report in window_reports}:
                raise DecisionError("证据不足的窗口不能作为放量核准依据")
        elif action == "approve_fallback":
            immature = [
                report.window_key for report in window_reports
                if report.verdict == "insufficient_evidence"
            ]
            if immature:
                raise DecisionError(f"未成熟窗口 {immature} 不能支撑回落决策")
        # 回落允许在 harm 失控时使用，但必须显式引用已成熟的证据窗口
        impact = impact_for_area(store, area, as_of, passed_areas or set())
        outstanding = self._outstanding_bookings(store, area, impact)
        entries = self.entries()
        previous = entries[-1].entry_hash if entries else ""
        entry = DecisionEntry(
            seq=len(entries) + 1,
            timestamp=dt.datetime.combine(as_of, dt.time(12, 0)).isoformat(),
            action=action,
            area=area,
            mode=mode,
            effective=effective.isoformat(),
            reason=reason,
            window_keys=tuple(report.window_key for report in window_reports),
            affected_areas=impact.affected_areas,
            outstanding_bookings=tuple(outstanding),
            evidence_verdict=",".join(sorted({report.verdict for report in window_reports})),
            prev_hash=previous,
            entry_hash="",
        )
        sealed = DecisionEntry(**{**entry.__dict__, "entry_hash": _hash_payload(entry, previous)})
        self._append(sealed)
        if action.startswith("approve"):
            self._upsert_switch(sealed)
        return sealed

    def _outstanding_bookings(self, store: DataStore, area: str, impact) -> list[str]:
        stations = {link.station for link in impact.links if link.area == area}
        return [
            booking.booking
            for booking in store.bookings
            if booking.fulfilled is None and booking.station in stations
        ]

    def _upsert_switch(self, entry: DecisionEntry) -> None:
        switches = [item for item in self.simulated_switches() if item["area"] != entry.area]
        switches.append({
            "area": entry.area,
            "mode": entry.mode,
            "state": "signed",
            "effective": entry.effective,
            "source_log_seq": str(entry.seq),
        })
        switches.sort(key=lambda item: (item["area"], item["effective"]))
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(switches, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _hash_payload(entry: DecisionEntry, previous: str) -> str:
    payload = {key: value for key, value in entry.to_dict().items() if key != "entry_hash"}
    payload["prev_hash"] = previous
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def effective_mode_with_simulated(store: DataStore, log: DecisionLog,
                                  area: str, day: dt.date) -> str:
    """合并登记开关与本地模拟开关后的有效方式（模拟开关仅用于本地推演）。"""
    classifier = ExposureClassifier(store)
    mode = classifier.timeline.mode_on(area, day)
    for item in log.simulated_switches():
        if item["area"] == area and dt.date.fromisoformat(item["effective"]) <= day:
            mode = item["mode"]
    return mode


def proposed_switches(store: DataStore) -> list[Switch]:
    return [switch for switch in store.switches if switch.state == "proposed"]
