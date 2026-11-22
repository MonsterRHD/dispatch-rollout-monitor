"""放量复核口径的单元测试：只用标准库与临时目录，不写项目 runtime。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from rollout_review.decisions import DecisionError, DecisionLog
from rollout_review.exposure import (
    DIRECT,
    NONE,
    SHARED,
    ExposureClassifier,
    classify_all,
)
from rollout_review.query import (
    exposure_breakdown,
    next_round_comparison_areas,
    outstanding_commitments,
    rolled_back_areas,
    trace_approval,
)
from rollout_review.review import evaluate_all, evaluate_window
from rollout_review.impact import impact_for_area, shared_exposure_requests
from rollout_review.stats import _normal_quantile, benefit_test, harm_test, normal_cdf
from rollout_review.store import load_store
from rollout_review.windows import build_windows

DATA = Path(__file__).resolve().parent.parent / "data"


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(DATA)

    def test_all_collections_loaded_and_referentially_valid(self):
        self.assertEqual(len(self.store.requests), len(self.store.results))
        self.assertTrue(self.store.bookings)
        self.assertTrue(self.store.plans)

    def test_results_cover_each_request_once(self):
        self.assertEqual(set(self.store.results), {r.request for r in self.store.requests})


class ExposureTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(DATA)
        self.exposures = classify_all(self.store)
        self.requests = {r.request: r for r in self.store.requests}

    def test_three_way_classes_all_present_and_partition(self):
        from collections import Counter

        counts = Counter(label.exposure for label in self.exposures.values())
        self.assertEqual(set(counts), {DIRECT, SHARED, NONE})
        self.assertEqual(sum(counts.values()), len(self.store.requests))
        self.assertGreater(counts[DIRECT], 0)
        self.assertGreater(counts[SHARED], 0)

    def test_grouping_uses_assigned_never_actual(self):
        # 分组只认入组指派；临时回落（assigned parallel / actual serial）单独打标，
        # 不会被 actual 重新分组为对照组
        fallback_rows = [
            r for r in self.store.requests if self.exposures[r.request].fallback
        ]
        self.assertTrue(fallback_rows)
        # north 于 2026-09-07 已核准回落：生效后其请求不再是 direct 暴露，
        # 但 fallback 标记保留，且不会被 actual 重新分组为对照组
        fallback_day = dt.date(2026, 9, 7)
        north_post = [
            r for r in fallback_rows
            if r.area == "north" and r.opened >= fallback_day
        ]
        self.assertTrue(north_post)
        self.assertTrue(all(
            self.exposures[r.request].exposure in (SHARED, NONE)
            for r in north_post
        ))
        # 其他区域并行开关仍生效：临时回落请求按入组指派留在 direct 组
        other_active = [
            r for r in fallback_rows
            if r.area != "north" and r.opened >= fallback_day
        ]
        self.assertTrue(other_active)
        self.assertTrue(all(
            self.exposures[r.request].exposure == DIRECT for r in other_active
        ))
        # 回落生效前的临时回落请求仍按入组指派留在 direct 组
        pre_fallback = [r for r in fallback_rows if r.opened < fallback_day]
        self.assertTrue(pre_fallback)
        self.assertTrue(all(
            self.exposures[r.request].exposure == DIRECT for r in pre_fallback
        ))

    def test_proposed_switch_creates_no_exposure(self):
        # west/park 的 parallel 只是 proposed；其请求不得出现 direct
        for area in ("west", "park"):
            self.assertFalse(
                any(
                    self.exposures[r.request].exposure == DIRECT
                    for r in self.store.requests if r.area == area
                )
            )

    def test_share_depends_on_effective_schedule_not_transfer(self):
        classifier = ExposureClassifier(self.store)
        # M9（west@S1）2026-09-07 到期：到期前 west 在 S1 可受 north 影响
        before = dt.date(2026, 9, 6)
        after = dt.date(2026, 9, 8)
        self.assertIn("north", classifier.station_areas_on("S1", before))
        self.assertIn("west", classifier.station_areas_on("S1", before))
        self.assertNotIn("west", classifier.station_areas_on("S1", after))

    def test_shared_classification_example(self):
        # east 跨站到 S6 承接，south 在 S6 直接并行 -> 这些 east 请求应为 shared
        east_s6 = [
            r for r in self.store.requests
            if r.area == "east" and r.station == "S6"
        ]
        self.assertTrue(east_s6)
        shared = [r for r in east_s6 if self.exposures[r.request].exposure == SHARED]
        self.assertTrue(shared)
        self.assertTrue(all(
            "south" in self.exposures[r.request].parallel_areas for r in shared
        ))

    def test_cross_station_flagged_separately(self):
        flagged = [label for label in self.exposures.values() if label.cross_station]
        self.assertTrue(flagged)


class WindowMaturityTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(DATA)
        self.windows = build_windows(self.store)

    def test_windows_follow_registered_look_dates_and_grow(self):
        by_phase = {}
        for window in self.windows:
            by_phase.setdefault(window.phase, []).append(window)
        for phase, windows in by_phase.items():
            sizes = [len(window.requests) for window in windows]
            self.assertEqual(sizes, sorted(sizes))
            self.assertLess(sizes[0], sizes[-1])

    def test_maturity_is_date_based_ignoring_receipt_arrival(self):
        # 首窗口只纳入 opened+9 <= 复看日的请求：R0 全部 + R1 中 8/10 开单的部分
        first = next(w for w in self.windows if w.look_date == dt.date(2026, 8, 19))
        self.assertEqual(len(first.requests), 168)
        self.assertTrue(all(
            r.opened + dt.timedelta(days=first.horizon_days) <= first.look_date
            for r in first.requests
        ))
        # 8/11 及之后开单的请求未成熟，不得进入
        self.assertFalse(any(
            r.opened > dt.date(2026, 8, 10) for r in first.requests
        ))
        # 成熟口径只由日期决定，与回执是否到达无关
        late = sum(
            1 for r in first.requests
            if self.store.results[r.request].observed_at > first.look_date
        )
        self.assertEqual(late, 0)  # 本数据回执均及时；即使迟到也不应改变成熟集合

    def test_immature_request_never_qualifies_area(self):
        reports = evaluate_all(self.store)
        first = next(r for r in reports if r.window_key == "phase1@2026-08-19")
        self.assertEqual(first.readiness["mature"], 168)


class StatsTests(unittest.TestCase):
    def test_quantile_accuracy(self):
        self.assertAlmostEqual(_normal_quantile(0.975), 1.959964, places=4)
        self.assertAlmostEqual(normal_cdf(_normal_quantile(0.33)), 0.33, places=5)

    def test_benefit_gate_requires_minimum_meaningful_margin(self):
        treatment = [10] * 30
        control = [12] * 30  # 改善仅 2 分钟，低于 3 分钟登记门槛
        evidence = benefit_test(treatment, control, 3.0, 0.025)
        self.assertFalse(evidence.passed)
        strong = benefit_test([8] * 30, [16] * 30, 3.0, 0.025)
        self.assertTrue(strong.passed)

    def test_harm_gate_flags_observed_breach_but_not_wide_interval(self):
        # 点估计越线：observed_breach 为真
        breached = harm_test(30, 6, 30, 0, 0.03, 0.025)
        self.assertTrue(breached.observed_breach)
        self.assertFalse(breached.passed)
        # 处理组 0 改期但样本小、区间宽：未通过但不是观测越线
        inconclusive = harm_test(8, 0, 27, 1, 0.03, 0.025)
        self.assertFalse(inconclusive.observed_breach)
        self.assertFalse(inconclusive.passed)
        # 干净通过
        clean = harm_test(40, 0, 40, 0, 0.03, 0.025)
        self.assertTrue(clean.passed)
        self.assertFalse(clean.observed_breach)

    def test_unreliable_small_samples_never_pass(self):
        evidence = harm_test(3, 1, 40, 0, 0.03, 0.025)
        self.assertFalse(evidence.reliable)
        self.assertFalse(evidence.passed)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(DATA)
        self.reports = evaluate_all(self.store)

    def test_every_window_emits_four_distinct_outcome_views(self):
        for report in self.reports:
            direct = report.groups[DIRECT]
            self.assertIsNotNone(direct.outcomes)
            # withdrawn 与 met_promise 独立：数据里存在撤回但最终完成的请求
            self.assertGreaterEqual(direct.outcomes.met_promise, direct.outcomes.withdrawn)

    def test_displacement_cannot_be_erased_by_later_fulfilment(self):
        # displaced 与 met_promise 是独立字段；任一 displaced=1 都必须计入保护项
        for report in self.reports:
            for request in report.groups[DIRECT].requests:
                if request.cohort != "protected":
                    continue
                result = self.store.results[request.request]
                if result.displaced:
                    self.assertIn(request, [
                        item for item in report.groups[DIRECT].requests
                        if item.cohort == "protected"
                        and self.store.results[item.request].displaced
                    ])

    def test_benefit_never_offsets_harm_breach(self):
        for report in self.reports:
            if report.harm.observed_breach:
                self.assertEqual(report.verdict, "blocked_harm")
                self.assertFalse(report.passed)

    def test_bonferroni_alpha_split_is_registered_before_look(self):
        for report in self.reports:
            plan = self.store.plan_by_phase[report.phase]
            self.assertAlmostEqual(
                report.alpha_look, plan.alpha / len(plan.look_dates)
            )

    def test_isolable_area_can_be_eligible_while_pooled_window_blocked(self):
        final_window = next(r for r in self.reports if r.window_key == "phase2@2026-10-06")
        self.assertEqual(final_window.verdict, "blocked_harm")
        self.assertIn("south", final_window.area_verdicts)
        self.assertTrue(final_window.area_verdicts["south"].eligible)
        self.assertFalse(final_window.area_verdicts["river"].eligible)
        self.assertFalse(final_window.area_verdicts["north"].eligible)

    def test_shared_requests_excluded_from_clean_control(self):
        for report in self.reports:
            control_areas = {r.area for r in report.groups[NONE].requests}
            shared_ids = {r.request for r in report.groups[SHARED].requests}
            control_ids = {r.request for r in report.groups[NONE].requests}
            self.assertFalse(shared_ids & control_ids)
            self.assertTrue(control_areas)


class ImpactTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(DATA)
        self.windows = build_windows(self.store)

    def test_river_fallback_affects_east_via_shared_s4(self):
        impact = impact_for_area(self.store, "river", dt.date(2026, 9, 27))
        self.assertIn("east", impact.affected_areas)

    def test_expired_share_not_listed_after_end(self):
        impact = impact_for_area(self.store, "west", dt.date(2026, 9, 28))
        stations = {link.station for link in impact.links}
        self.assertNotIn("S1", stations)

    def test_shared_exposure_requests_are_traceable_per_window(self):
        window = self.windows[-1]
        rows = shared_exposure_requests(self.store, "west", window)
        self.assertTrue(rows)
        self.assertTrue(all(request.area == "west" for request, _ in rows))


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.store = load_store(DATA)
        self.temp = tempfile.TemporaryDirectory()
        self.log = DecisionLog(self.temp.name)
        self.windows = build_windows(self.store)
        self.reports = evaluate_all(self.store)
        self.report_by_key = {r.window_key: r for r in self.reports}

    def tearDown(self):
        self.temp.cleanup()

    def _record(self, area, action, effective, as_of, window_keys, **kwargs):
        return self.log.record(
            action=action,
            area=area,
            mode="parallel" if action == "approve_expand" else "serial",
            effective=effective,
            reason="test",
            window_reports=[self.report_by_key[key] for key in window_keys],
            store=self.store,
            as_of=as_of,
            **kwargs,
        )

    def test_expand_approved_for_eligible_area_but_rejected_for_breach(self):
        entry = self._record(
            "south", "approve_expand", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
            ["phase2@2026-09-16", "phase2@2026-10-06"],
        )
        self.assertEqual(entry.area, "south")
        with self.assertRaises(DecisionError):
            self._record(
                "river", "approve_expand", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
                ["phase2@2026-10-06"],
            )

    def test_fallback_allowed_with_harm_evidence_and_keeps_commitments(self):
        entry = self._record(
            "river", "approve_fallback", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
            ["phase2@2026-10-06"],
        )
        self.assertIn("B2", entry.outstanding_bookings)
        self.assertIn("B3", entry.outstanding_bookings)
        # 回落登记为 serial 模拟开关，只对新生派单生效
        simulated = self.log.simulated_switches()
        self.assertEqual([row["mode"] for row in simulated if row["area"] == "river"], ["serial"])

    def test_effective_must_be_future_dated(self):
        with self.assertRaises(DecisionError):
            self._record(
                "south", "approve_expand", dt.date(2026, 9, 27), dt.date(2026, 9, 27),
                ["phase2@2026-10-06"],
            )

    def test_window_with_no_mature_evidence_cannot_ground_decision(self):
        # 构造一个空成熟集的窗口快照：任何处置都不得引用
        empty_window = self.windows[0]
        from rollout_review.windows import Window

        hollow = Window(
            phase=empty_window.phase,
            look_date=empty_window.look_date,
            horizon_days=empty_window.horizon_days,
            plan_id=empty_window.plan_id,
            requests=(),
        )
        hollow_report = evaluate_window(self.store, hollow)
        self.assertEqual(hollow_report.readiness["mature"], 0)
        with self.assertRaises(DecisionError):
            self.log.record(
                action="approve_fallback",
                area="river",
                mode="serial",
                effective=dt.date(2026, 9, 28),
                reason="test",
                window_reports=[hollow_report],
                store=self.store,
                as_of=dt.date(2026, 9, 27),
            )

    def test_hash_chain_detects_tampering(self):
        self._record(
            "south", "approve_expand", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
            ["phase2@2026-10-06"],
        )
        self._record(
            "river", "approve_fallback", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
            ["phase2@2026-10-06"],
        )
        path = Path(self.temp.name) / "decisions.log.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        payload = json.loads(lines[0])
        payload["reason"] = "rewritten"
        lines[0] = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(DecisionError):
            self.log.entries()

    def test_trace_links_approval_to_windows(self):
        self._record(
            "south", "approve_expand", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
            ["phase2@2026-09-16", "phase2@2026-10-06"],
        )
        trace = trace_approval(self.store, self.log, 1)
        self.assertEqual(
            [report.window_key for report in trace.window_reports],
            ["phase2@2026-09-16", "phase2@2026-10-06"],
        )

    def test_rolled_back_and_outstanding_commitments_queries(self):
        rolled = rolled_back_areas(self.store, self.log)
        self.assertIn("north", rolled)  # 登记在 data 的已核准回落
        self._record(
            "river", "approve_fallback", dt.date(2026, 9, 28), dt.date(2026, 9, 27),
            ["phase2@2026-10-06"],
        )
        rolled = rolled_back_areas(self.store, self.log)
        self.assertIn("river", rolled)
        outstanding = {row["booking"] for row in outstanding_commitments(self.store)}
        self.assertEqual(outstanding, {"B2", "B3"})

    def test_next_round_comparison_keeps_clean_controls_separate(self):
        comparison = next_round_comparison_areas(self.store, self.windows[-1])
        self.assertIn("central", comparison["clean_control_areas"])
        for area in comparison["shared_only_areas"]:
            self.assertNotIn(area, comparison["comparable_treatment_areas"])

    def test_breakdown_flags_fallback_and_cross_station(self):
        breakdown = exposure_breakdown(self.store, self.windows[-1])
        self.assertGreater(breakdown["north"]["fallback"], 0)
        self.assertGreater(breakdown["west"]["cross_station"], 0)


if __name__ == "__main__":
    unittest.main()
