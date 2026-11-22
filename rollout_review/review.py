"""观察轮次证据评估。

每个窗口按方案登记的主要收益（平均到首接纳分钟改善）、不可退化项
（protected 请求的约定改期率差保护线）、复看时点（Bonferroni 分摊误判
预算）和适用范围（按入组指派分组、共享受影响单独成列）给结论。

硬规则：

* 收益与保护项同时通过才允许给出通过结论；主要指标再好，证据显示
  原预约被挤占越过保护线也不能用收益抵掉。
* 分组只使用入组指派 ``assigned``，``actual`` 不参与分组，避免用实际
  接单方式重分组后宣布改善；临时回落与跨站承接只作计数说明。
* 未成熟请求不进入窗口；证据不足（样本不可靠）按未通过处理。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .exposure import DIRECT, NONE, SHARED, Exposure, classify_all
from .stats import (
    BenefitEvidence,
    HarmEvidence,
    OutcomeCounts,
    benefit_test,
    harm_test,
    outcome_counts,
)
from .store import DataStore, Plan, Request
from .windows import Window, plan_for_window, receipt_readiness


@dataclass
class GroupFacts:
    exposure: str
    requests: list[Request] = field(default_factory=list)
    fallback_requests: list[Request] = field(default_factory=list)
    cross_station_requests: list[Request] = field(default_factory=list)
    outcomes: OutcomeCounts | None = None
    protected_n: int = 0
    displaced: int = 0
    withdrawn: int = 0
    met_promise: int = 0

    @property
    def n(self) -> int:
        return len(self.requests)


@dataclass
class AreaVerdict:
    area: str
    eligible: bool
    reason: str
    benefit: BenefitEvidence | None
    harm: HarmEvidence | None
    treatment_n: int
    control_n: int
    shared_n: int
    fallback_n: int
    cross_station_n: int


@dataclass
class WindowReport:
    window_key: str
    phase: str
    look_date: str
    plan_id: str
    alpha: float
    alpha_look: float
    benefit_minutes: float
    harm_limit: float
    readiness: dict[str, int]
    groups: dict[str, GroupFacts]
    benefit: BenefitEvidence
    harm: HarmEvidence
    benefit_passed: bool
    harm_passed: bool
    verdict: str  # pass / blocked_harm / blocked_benefit / insufficient_evidence
    area_verdicts: dict[str, AreaVerdict]

    @property
    def passed(self) -> bool:
        return self.verdict == "pass"


def _group_facts(store: DataStore, requests: list[Request],
                 exposures: dict[str, Exposure]) -> dict[str, GroupFacts]:
    groups = {name: GroupFacts(exposure=name) for name in (DIRECT, SHARED, NONE)}
    for request in requests:
        label = exposures[request.request].exposure
        facts = groups[label]
        facts.requests.append(request)
        if exposures[request.request].fallback:
            facts.fallback_requests.append(request)
        if exposures[request.request].cross_station:
            facts.cross_station_requests.append(request)
    for facts in groups.values():
        if not facts.requests:
            continue
        result_rows = [store.results[item.request] for item in facts.requests]
        facts.outcomes = outcome_counts(
            [row.first_minutes for row in result_rows],
            [row.withdrawn for row in result_rows],
            [row.displaced for row in result_rows],
            [row.met_promise for row in result_rows],
        )
        protected = [item for item in facts.requests if item.cohort == "protected"]
        facts.protected_n = len(protected)
        facts.displaced = sum(store.results[item.request].displaced for item in protected)
        facts.withdrawn = sum(store.results[item.request].withdrawn for item in facts.requests)
        facts.met_promise = sum(store.results[item.request].met_promise for item in facts.requests)
    return groups


def evaluate_window(store: DataStore, window: Window,
                    exposures: dict[str, Exposure] | None = None) -> WindowReport:
    plan = plan_for_window(store, window)
    exposures = exposures or classify_all(store)
    groups = _group_facts(store, list(window.requests), exposures)
    alpha_look = plan.alpha / len(plan.look_dates)

    treatment = groups[DIRECT]
    control = groups[NONE]  # 经共享站受影响的请求不充当干净对照
    benefit = benefit_test(
        [store.results[item.request].first_minutes for item in treatment.requests],
        [store.results[item.request].first_minutes for item in control.requests],
        plan.benefit_minutes,
        alpha_look,
    )
    harm = harm_test(
        treatment.protected_n, treatment.displaced,
        control.protected_n, control.displaced,
        plan.harm_limit, alpha_look,
    )
    benefit_passed = benefit.reliable and benefit.passed
    harm_passed = harm.reliable and harm.passed
    if not benefit.reliable or not harm.reliable:
        verdict = "insufficient_evidence"
    elif not harm_passed:
        verdict = "blocked_harm"
    elif not benefit_passed:
        verdict = "blocked_benefit"
    else:
        verdict = "pass"

    area_verdicts = _area_verdicts(store, plan, window, groups, exposures, alpha_look)
    return WindowReport(
        window_key=window.key,
        phase=window.phase,
        look_date=window.look_date.isoformat(),
        plan_id=plan.id,
        alpha=plan.alpha,
        alpha_look=alpha_look,
        benefit_minutes=plan.benefit_minutes,
        harm_limit=plan.harm_limit,
        readiness={key: int(value) for key, value in receipt_readiness(store, window).items()},
        groups=groups,
        benefit=benefit,
        harm=harm,
        benefit_passed=benefit_passed,
        harm_passed=harm_passed,
        verdict=verdict,
        area_verdicts=area_verdicts,
    )


def _area_verdicts(store: DataStore, plan: Plan, window: Window,
                   groups: dict[str, GroupFacts],
                   exposures: dict[str, Exposure],
                   alpha_look: float) -> dict[str, AreaVerdict]:
    """只对窗口内存在直接放量请求的区域给可解释结论。

    对照组使用同窗口全部 ``none`` 请求（其他未切换且未受共享影响的区域），
    保证比较双方处于同一时间窗。共享受影响区域不在此列扩展。
    """
    control = groups[NONE]
    control_minutes = [store.results[item.request].first_minutes for item in control.requests]
    verdicts: dict[str, AreaVerdict] = {}
    direct_areas = sorted({item.area for item in groups[DIRECT].requests})
    for area in direct_areas:
        treated = [item for item in groups[DIRECT].requests if item.area == area]
        shared_n = sum(
            1 for item in window.requests
            if item.area == area and exposures[item.request].exposure == SHARED
        )
        fallback_n = sum(
            1 for item in window.requests
            if item.area == area and exposures[item.request].fallback
        )
        cross_n = sum(
            1 for item in window.requests
            if item.area == area and exposures[item.request].cross_station
        )
        benefit = benefit_test(
            [store.results[item.request].first_minutes for item in treated],
            control_minutes, plan.benefit_minutes, alpha_look,
        )
        treated_protected = [item for item in treated if item.cohort == "protected"]
        displaced = sum(store.results[item.request].displaced for item in treated_protected)
        harm = harm_test(
            len(treated_protected), displaced,
            control.protected_n, control.displaced,
            plan.harm_limit, alpha_look,
        )
        reasons = []
        if not benefit.reliable or not harm.reliable:
            eligible = False
            reasons.append("证据不足，样本不能支撑登记检验")
        else:
            if harm.observed_breach:
                reasons.append("protected 改期率点估计越过保护线，收益不可抵消失控")
            elif harm.passed:
                reasons.append("protected 改期率差未越过保护线")
            else:
                reasons.append("保护项区间未收敛到保护线内，证据不充分")
            if benefit.passed:
                reasons.append("分钟改善达到最小有意义改善量")
            else:
                reasons.append("分钟改善未达到最小有意义改善量")
            eligible = benefit.passed and harm.passed
        verdicts[area] = AreaVerdict(
            area=area, eligible=eligible, reason="；".join(reasons),
            benefit=benefit, harm=harm,
            treatment_n=len(treated), control_n=control.n, shared_n=shared_n,
            fallback_n=fallback_n, cross_station_n=cross_n,
        )
    return verdicts


def evaluate_all(store: DataStore) -> list[WindowReport]:
    from .windows import build_windows

    exposures = classify_all(store)
    return [evaluate_window(store, window, exposures) for window in build_windows(store)]
