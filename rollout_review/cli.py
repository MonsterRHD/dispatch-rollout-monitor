"""命令行入口：本地复核、影响查看、核准/回落模拟与追溯查询。

运行示例：

    python3 rollout_review/cli.py review
    python3 rollout_review/cli.py impact --area west --as-of 2026-09-28
    python3 rollout_review/cli.py approve --area hill --mode parallel \
        --effective 2026-09-28 --window phase2@2026-09-16 phase2@2026-10-06
    python3 rollout_review/cli.py fallback --area river --mode serial \
        --effective 2026-09-28 --window phase2@2026-10-06 --reason 保护线越限
    python3 rollout_review/cli.py trace --seq 1
    python3 rollout_review/cli.py status
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 兼容 python3 -I：显式把项目根目录放入模块搜索路径
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rollout_review.decisions import DecisionError, DecisionLog  # noqa: E402
from rollout_review.query import (  # noqa: E402
    exposure_breakdown,
    next_round_comparison_areas,
    outstanding_commitments,
    rolled_back_areas,
    trace_approval,
)
from rollout_review.review import evaluate_all, evaluate_window  # noqa: E402
from rollout_review.impact import impact_for_area  # noqa: E402
from rollout_review.store import parse_date, load_store  # noqa: E402
from rollout_review.windows import build_windows  # noqa: E402

VERDICT_TEXT = {
    "pass": "通过（收益与保护项同时达标）",
    "blocked_harm": "否决（原预约改期越过保护线，收益不得抵消）",
    "blocked_benefit": "搁置（未达到登记的最小有意义改善）",
    "insufficient_evidence": "证据不足（窗口未成熟或样本不可靠）",
}


def _print_json(payload: object) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _evidence_payload(report) -> dict[str, object]:
    groups = {}
    for name, facts in report.groups.items():
        groups[name] = {
            "requests": facts.n,
            "protected": facts.protected_n,
            "withdrawn": facts.withdrawn,
            "displaced_protected": facts.displaced,
            "met_promise": facts.met_promise,
            "temporary_fallback": len(facts.fallback_requests),
            "cross_station": len(facts.cross_station_requests),
            "mean_first_minutes": None if facts.outcomes is None else round(facts.outcomes.first_minutes_mean, 3),
        }
    areas = {
        area: {
            "eligible": verdict.eligible,
            "reason": verdict.reason,
            "treatment_n": verdict.treatment_n,
            "control_n": verdict.control_n,
            "shared_n": verdict.shared_n,
            "temporary_fallback_n": verdict.fallback_n,
            "cross_station_n": verdict.cross_station_n,
            "benefit": None if verdict.benefit is None else _benefit_payload(verdict.benefit),
            "harm": None if verdict.harm is None else _harm_payload(verdict.harm),
        }
        for area, verdict in report.area_verdicts.items()
    }
    return {
        "window": report.window_key,
        "plan": report.plan_id,
        "look_date": report.look_date,
        "alpha_registered": report.alpha,
        "alpha_per_look_bonferroni": round(report.alpha_look, 6),
        "readiness": report.readiness,
        "verdict": report.verdict,
        "verdict_text": VERDICT_TEXT[report.verdict],
        "benefit_gate": {
            "passed": report.benefit_passed,
            **_benefit_payload(report.benefit),
        },
        "harm_gate": {
            "passed": report.harm_passed,
            **_harm_payload(report.harm),
        },
        "exposure_groups": groups,
        "area_verdicts": areas,
    }


def _benefit_payload(evidence) -> dict[str, object]:
    return {
        "treatment_n": evidence.treatment_n,
        "control_n": evidence.control_n,
        "treatment_mean_minutes": _round(evidence.treatment_mean),
        "control_mean_minutes": _round(evidence.control_mean),
        "improvement_minutes": _round(evidence.improvement),
        "minimum_meaningful_minutes": evidence.minimum_meaningful,
        "lower_bound_minutes": _round(evidence.lower_bound),
        "p_value": _round(evidence.p_value),
        "reliable": evidence.reliable,
    }


def _harm_payload(evidence) -> dict[str, object]:
    return {
        "treatment_protected_n": evidence.treatment_protected_n,
        "control_protected_n": evidence.control_protected_n,
        "treatment_displaced": evidence.treatment_displaced,
        "control_displaced": evidence.control_displaced,
        "treatment_rate": _round(evidence.treatment_rate),
        "control_rate": _round(evidence.control_rate),
        "difference": _round(evidence.difference),
        "upper_bound": _round(evidence.upper_bound),
        "harm_limit": evidence.harm_limit,
        "observed_breach": getattr(evidence, "observed_breach", None),
        "p_value": _round(evidence.p_value),
        "reliable": evidence.reliable,
    }


def _round(value):
    if value is None or isinstance(value, str):
        return value
    try:
        import math
        if math.isnan(value) or math.isinf(value):
            return None
    except (TypeError, ValueError):
        return None
    return round(value, 6)


def cmd_review(store: DataStore, args: argparse.Namespace) -> None:
    reports = evaluate_all(store)
    if args.window:
        reports = [report for report in reports if report.window_key in args.window]
        if not reports:
            raise SystemExit(f"未找到窗口 {args.window}，可选：{[r.window_key for r in evaluate_all(store)]}")
    payload = [_evidence_payload(report) for report in reports]
    _print_json(payload if len(payload) > 1 else payload[0])


def cmd_impact(store: DataStore, args: argparse.Namespace) -> None:
    as_of = parse_date(args.as_of)
    passed = set(args.passed_areas.split(",")) if args.passed_areas else set()
    impact = impact_for_area(store, args.area, as_of, passed)
    _print_json({
        "target_area": impact.target_area,
        "as_of": impact.as_of.isoformat(),
        "shared_links": [
            {
                "station": link.station,
                "area": link.area,
                "share_id": link.share.id,
                "share_window": f"{link.share.start}..{link.share.end or 'open'}",
                "mode_today": link.mode_today,
            }
            for link in impact.links
        ],
        "affected_areas": list(impact.affected_areas),
        "already_passed_areas": list(impact.passed_areas),
        "still_observing_areas": list(impact.observing_areas),
        "currently_serial_areas": list(impact.switched_off_areas),
    })


def _select_windows(store: DataStore, keys: list[str]):
    windows = {window.key: window for window in build_windows(store)}
    missing = [key for key in keys if key not in windows]
    if missing:
        raise SystemExit(f"未登记的观察窗口 {missing}；可选：{sorted(windows)}")
    return [evaluate_window(store, windows[key]) for key in keys]


def cmd_approve(store: DataStore, log: DecisionLog, args: argparse.Namespace) -> None:
    reports = _select_windows(store, args.window)
    as_of = parse_date(args.as_of)
    entry = log.record(
        action="approve_expand",
        area=args.area,
        mode=args.mode,
        effective=parse_date(args.effective),
        reason=args.reason,
        window_reports=reports,
        store=store,
        as_of=as_of,
        passed_areas=set(args.passed_areas.split(",")) if args.passed_areas else None,
    )
    _print_json({"recorded": entry.to_dict(), "simulated_switches": log.simulated_switches()})


def cmd_fallback(store: DataStore, log: DecisionLog, args: argparse.Namespace) -> None:
    reports = _select_windows(store, args.window)
    as_of = parse_date(args.as_of)
    entry = log.record(
        action="approve_fallback",
        area=args.area,
        mode="serial",
        effective=parse_date(args.effective),
        reason=args.reason,
        window_reports=reports,
        store=store,
        as_of=as_of,
    )
    _print_json({"recorded": entry.to_dict(), "simulated_switches": log.simulated_switches()})


def cmd_trace(store: DataStore, log: DecisionLog, args: argparse.Namespace) -> None:
    trace = trace_approval(store, log, args.seq)
    _print_json({
        "entry": trace.entry.to_dict(),
        "windows": [_evidence_payload(report) for report in trace.window_reports],
    })


def cmd_status(store: DataStore, log: DecisionLog, args: argparse.Namespace) -> None:
    windows = build_windows(store)
    latest = windows[-1]
    payload = {
        "decision_log": [entry.to_dict() for entry in log.entries()],
        "simulated_switches": log.simulated_switches(),
        "rolled_back_areas": {
            area: entry.to_dict() if entry.seq else {"registered_fallback": entry.effective,
                                                     "reason": entry.reason}
            for area, entry in rolled_back_areas(store, log).items()
        },
        "outstanding_commitments": outstanding_commitments(store),
        "latest_window": latest.key,
        "next_round_comparison": next_round_comparison_areas(store, latest),
        "exposure_breakdown_latest_window": exposure_breakdown(store, latest),
    }
    _print_json(payload)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="滚动放量与回落的本地复核模拟")
    parser.add_argument("--data", default=str(PROJECT_ROOT / "data"), help="交换资料目录")
    parser.add_argument("--runtime", default=str(PROJECT_ROOT / "runtime"), help="本地处置目录")
    sub = parser.add_subparsers(dest="command", required=True)

    review = sub.add_parser("review", help="评估全部或指定观察窗口")
    review.add_argument("--window", nargs="*", help="如 phase1@2026-08-19")
    review.set_defaults(func=lambda s, l, a: cmd_review(s, a))

    impact = sub.add_parser("impact", help="查看共享接单点影响面")
    impact.add_argument("--area", required=True)
    impact.add_argument("--as-of", required=True, help="YYYY-MM-DD")
    impact.add_argument("--passed-areas", default="", help="逗号分隔的已通过区域")
    impact.set_defaults(func=lambda s, l, a: cmd_impact(s, a))

    approve = sub.add_parser("approve", help="本地模拟核准放量")
    approve.add_argument("--area", required=True)
    approve.add_argument("--mode", default="parallel", choices=["parallel"])
    approve.add_argument("--effective", required=True)
    approve.add_argument("--as-of", required=True)
    approve.add_argument("--reason", default="")
    approve.add_argument("--window", nargs="+", required=True)
    approve.add_argument("--passed-areas", default="")
    approve.set_defaults(func=cmd_approve)

    fallback = sub.add_parser("fallback", help="本地模拟回落（只影响新生派单）")
    fallback.add_argument("--area", required=True)
    fallback.add_argument("--effective", required=True)
    fallback.add_argument("--as-of", required=True)
    fallback.add_argument("--reason", default="fallback")
    fallback.add_argument("--window", nargs="+", required=True)
    fallback.set_defaults(func=cmd_fallback)

    trace = sub.add_parser("trace", help="追溯一次核准引用的窗口证据")
    trace.add_argument("--seq", type=int, required=True)
    trace.set_defaults(func=cmd_trace)

    status = sub.add_parser("status", help="处置、回落、未清承诺与下一轮对照总览")
    status.set_defaults(func=cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    store = load_store(args.data)
    log = DecisionLog(args.runtime)
    try:
        args.func(store, log, args)
    except (DecisionError, KeyError) as error:
        print(f"处置被拒绝：{error}", file=sys.stderr)
        return 2
    except (OSError, json.JSONDecodeError) as error:
        print(f"本地日志读取失败：{error}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
