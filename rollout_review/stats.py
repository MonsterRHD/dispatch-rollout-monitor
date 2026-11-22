"""按登记口径计算收益与保护项的统计证据。

* 主要收益：同窗口内对照组与处理组到首次人工接纳的平均分钟差，
  采用 Welch 形式的标准误，检验改善是否达到登记的最小有意义改善量。
* 不可退化项：仅对 ``cohort == "protected"`` 的请求计算约定改期率
  （``displaced``）差，采用两比例差检验，上限不得越过登记的保护线。
* 多次查看同一轮数据：每个阶段复看次数在查看前已登记，误判预算按
  Bonferroni 均分到每个复看时点（alpha/复看次数）。

只使用标准库；大样本下使用正态近似，样本不足以支撑近似时返回
``reliable=False``，调用方必须按证据不足处理，不得宣布改善。
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def normal_cdf(value: float) -> float:
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _mean(values: list[int]) -> float:
    return sum(values) / len(values)


def _sample_variance(values: list[int], mean: float) -> float:
    if len(values) < 2:
        return float("nan")
    return sum((value - mean) ** 2 for value in values) / (len(values) - 1)


@dataclass(frozen=True)
class BenefitEvidence:
    treatment_n: int
    control_n: int
    treatment_mean: float
    control_mean: float
    improvement: float          # control_mean - treatment_mean
    minimum_meaningful: float
    z: float
    p_value: float
    lower_bound: float          # 改善量的单侧 (1-alpha_look) 置信下界
    reliable: bool
    passed: bool


@dataclass(frozen=True)
class HarmEvidence:
    treatment_protected_n: int
    control_protected_n: int
    treatment_displaced: int
    control_displaced: int
    treatment_rate: float
    control_rate: float
    difference: float           # treatment_rate - control_rate
    harm_limit: float
    z: float
    p_value: float
    upper_bound: float          # 改期率差的单侧 (1-alpha_look) 置信上界
    reliable: bool
    observed_breach: bool       # 点估计已越过保护线（区别于仅因区间宽而未通过）
    passed: bool


@dataclass(frozen=True)
class OutcomeCounts:
    n: int
    withdrawn: int              # 接受后撤回
    displaced: int              # 原预约被迫改约
    met_promise: int            # 最终按时完成
    first_minutes_mean: float


def outcome_counts(minutes: list[int], withdrawn: list[bool],
                   displaced: list[bool], met: list[bool]) -> OutcomeCounts:
    n = len(minutes)
    return OutcomeCounts(
        n=n,
        withdrawn=sum(withdrawn),
        displaced=sum(displaced),
        met_promise=sum(met),
        first_minutes_mean=_mean(minutes) if n else float("nan"),
    )


def benefit_test(treatment_minutes: list[int], control_minutes: list[int],
                 minimum_meaningful: float, alpha_look: float) -> BenefitEvidence:
    n1, n0 = len(treatment_minutes), len(control_minutes)
    reliable = n1 >= 2 and n0 >= 2
    if not reliable:
        return BenefitEvidence(n1, n0, float("nan"), float("nan"), float("nan"),
                               minimum_meaningful, float("nan"), float("nan"),
                               float("nan"), False, False)
    mean1, mean0 = _mean(treatment_minutes), _mean(control_minutes)
    var1 = _sample_variance(treatment_minutes, mean1)
    var0 = _sample_variance(control_minutes, mean0)
    standard_error = math.sqrt(var1 / n1 + var0 / n0)
    improvement = mean0 - mean1
    if standard_error == 0:
        z = math.inf if improvement > minimum_meaningful else -math.inf
        p_value = 0.0 if z == math.inf else 1.0
        lower_bound = improvement
    else:
        z = (improvement - minimum_meaningful) / standard_error
        p_value = 1.0 - normal_cdf(z)
        z_crit = _normal_quantile(1.0 - alpha_look)
        lower_bound = improvement - z_crit * standard_error
    return BenefitEvidence(
        treatment_n=n1, control_n=n0, treatment_mean=mean1, control_mean=mean0,
        improvement=improvement, minimum_meaningful=minimum_meaningful,
        z=z, p_value=p_value, lower_bound=lower_bound,
        reliable=True, passed=lower_bound > minimum_meaningful,
    )


def harm_test(treatment_protected: int, treatment_displaced: int,
              control_protected: int, control_displaced: int,
              harm_limit: float, alpha_look: float) -> HarmEvidence:
    reliable = treatment_protected >= 5 and control_protected >= 5
    rate1 = treatment_displaced / treatment_protected if treatment_protected else float("nan")
    rate0 = control_displaced / control_protected if control_protected else float("nan")
    if not reliable:
        return HarmEvidence(treatment_protected, control_protected, treatment_displaced,
                            control_displaced, rate1, rate0, float("nan"), harm_limit,
                            float("nan"), float("nan"), float("nan"), False, False, False)
    difference = rate1 - rate0
    # 两比例差采用合并估计下的标准误做非劣效检验
    pooled = (treatment_displaced + control_displaced) / (treatment_protected + control_protected)
    standard_error = math.sqrt(
        pooled * (1 - pooled) * (1 / treatment_protected + 1 / control_protected)
    )
    if standard_error == 0:
        z = math.inf if difference < harm_limit else -math.inf
        p_value = 0.0 if z == math.inf else 1.0
        upper_bound = difference
        return HarmEvidence(
            treatment_protected, control_protected, treatment_displaced,
            control_displaced, rate1, rate0, difference, harm_limit,
            z, p_value, upper_bound, True, difference >= harm_limit,
            upper_bound < harm_limit,
        )
    else:
        z = (harm_limit - difference) / standard_error
        p_value = 1.0 - normal_cdf(z)
        z_crit = _normal_quantile(1.0 - alpha_look)
        # 单侧上界用未合并标准误，保守呈现
        unpooled_se = math.sqrt(
            rate1 * (1 - rate1) / treatment_protected
            + rate0 * (1 - rate0) / control_protected
        )
        upper_bound = difference + z_crit * unpooled_se
    return HarmEvidence(
        treatment_protected_n=treatment_protected,
        control_protected_n=control_protected,
        treatment_displaced=treatment_displaced,
        control_displaced=control_displaced,
        treatment_rate=rate1, control_rate=rate0, difference=difference,
        harm_limit=harm_limit, z=z, p_value=p_value, upper_bound=upper_bound,
        # observed_breach：点估计本身已经越线，属于可据以回落的反证；
        # 仅置信上界越线而点估计未越线时为证据不充分，按未通过但非反证处理。
        reliable=True,
        observed_breach=difference >= harm_limit,
        passed=upper_bound < harm_limit,
    )


def _normal_quantile(p: float) -> float:
    """标准正态分位数（Acklam 有理逼近，足够满足本地复核精度）。"""
    if not 0 < p < 1:
        raise ValueError("分位点必须在 (0,1) 内")
    a = (-3.969683028665376e+01, 2.209460984245205e+02,
         -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02,
         -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01,
         -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01,
         2.445134137142996e+00, 3.754408661907416e+00)
    low, high = 0.02425, 1 - 0.02425
    if p < low:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    if p <= high:
        q = p - 0.5
        r = q * q
        return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
               (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    q = math.sqrt(-2 * math.log(1 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
