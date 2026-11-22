# 滚动放量复核口径与本地模拟说明

本目录实现把人工逐站询问改为并行询问后的滚动放量复核。所有输入只读
`data/` 下预先登记的交换文件；核准、回落与审计日志只写本地 `runtime/`
（已在 `.gitignore` 中忽略），不连接真实派单系统。

## 1. 暴露三分（`exposure.py`）

每笔请求按**入组时的指派** `assigned` 与**当日已核准开关**判定，不允许用
实际处理方式 `actual` 重分组：

| 标签 | 判定 |
| --- | --- |
| `direct` | 入组 `parallel`，且本区域当日存在生效中的已核准并行开关 |
| `shared` | 不满足 direct，但承接站在有效班期内还有别的当班区域处于并行 |
| `none` | 上述影响都不存在 |

* `proposed` 开关一律不产生暴露。
* 共享关系只取 `shares` 的有效班期（`start/end`），班期到期即解除，
  不能由实际转单向回推。
* `assigned=parallel, actual=serial` 单独打 `fallback` 标记（临时回落）；
  承接站不在本区域在岗站表内打 `cross_station` 标记（跨站接单）。
* 分组与标记是请求级的，同一区域可以同时存在三类请求。

## 2. 观察窗口与成熟口径（`windows.py`）

窗口严格按 `phase_plan` 登记的阶段、复看时点与 `horizon_days` 生成：

* 请求在 `opened + horizon_days <= look_date` 时才成熟，成熟只看日期，
  与履约回执是否到达无关。迟到的履约回执不会让未成熟区域自动达标。
* 同一阶段多次查看同一轮数据时窗口只扩大不缩小；证据按窗口快照固定，
  回落前的暴露不会被改写，也不会混入新窗口（窗口按 `opened` 与方案期固定）。
* 回执齐备情况（含迟到回执计数）随窗口报告输出，但不参与成熟判定。

## 3. 证据与门槛（`stats.py`、`review.py`）

每个窗口按登记的主要收益、不可退化项、复看时点与适用范围给结论：

* **主要收益**：同窗口 `direct` 组与 `none` 组到首次人工接纳的平均分钟差，
  Welch 标准误下检验改善是否超过登记的最小有意义改善量
  （`benefit_minutes=3`），以单侧置信下界判定。
* **不可退化项**：仅对 `cohort=protected` 的请求计算约定改期率
  （`displaced=1`）差，单侧置信上界必须低于保护线（`harm_limit=0.03`）。
* **误判预算**：每阶段复看次数在查看前已登记，`alpha` 按 Bonferroni
  均分到每个复看时点（0.05 / 2 = 0.025），约束多次查看同一轮数据的误判。
* **硬门槛**：收益与保护项同时通过才算通过。主要指标再好，只要
  protected 改期率点估计越过保护线（`observed_breach`），收益不得抵消；
  点估计未越线但置信区间未收敛到保护线内的，按证据不充分处理，可继续观察。
* 干净对照只取 `none` 组；`shared` 组单独呈现，不充当对照、也不直接作为
  扩展依据。
* 结果字段独立解释：首次答复分钟、接受后撤回 `withdrawn`、原预约被迫
  改约 `displaced`、最终按时完成 `met_promise` 互不覆盖；后来人工补接
  成功（`met_promise=1`）不会抹掉已经发生的 `displaced`。
* 区域结论只给窗口内有 direct 请求的区域；只在少数可隔离区域可解释的
  结果只支持对应范围的扩展。

## 4. 共享影响面（`impact.py`）

核准前可查看目标区域当班接单点的全部共享区域，并按当前已核准开关分为
已通过、仍在观察、未切换三组。例如 river 在 S4 的并行会经 M10 班期影响
east；west@S1 的 M9 班期 2026-09-07 到期后不再显示该影响。

## 5. 本地处置与审计（`decisions.py`）

`runtime/decisions.log.jsonl` 为逐条 SHA-256 哈希链日志，
`runtime/simulated_switches.json` 为本地模拟开关，任何篡改都会在读取时
被发现。

* 放量核准：引用的窗口中该区域至少有一个同时通过收益与保护项，且没有
  任何窗口出现 protected 点估计越线；证据不足的窗口不能作为依据。
* 回落：允许在保护项越线时使用，但必须引用已成熟窗口并写明理由；
  生效日必须晚于核准当日，开关只影响新生派单。
* 已确认预约按原承诺履约：日志记录处置时仍未履约的预约（如 B2、B3），
  回落不能取消这些承诺，也不能改写之前的暴露。

## 6. 命令行

```sh
# 全部观察窗口的证据（可加 --window 限定）
python3 rollout_review/cli.py review
python3 rollout_review/cli.py review --window phase2@2026-10-06

# 核准前共享影响面
python3 rollout_review/cli.py impact --area river --as-of 2026-09-27

# 本地模拟核准 / 回落（写入独立 --runtime 目录）
python3 rollout_review/cli.py --runtime runtime approve --area south \
  --effective 2026-09-28 --as-of 2026-09-27 \
  --window phase2@2026-09-16 phase2@2026-10-06 --reason expand
python3 rollout_review/cli.py --runtime runtime fallback --area river \
  --effective 2026-09-28 --as-of 2026-09-27 \
  --window phase2@2026-10-06 --reason 保护线越限

# 一次核准依据哪几个窗口、处置后回落区域、未清承诺与下一轮对照
python3 rollout_review/cli.py --runtime runtime trace --seq 1
python3 rollout_review/cli.py --runtime runtime status
```

## 7. 当前数据的可解释结论

* 四个窗口的总体保护项均被触发（phase1 的 north/river 改期率显著越线），
  整体放量结论始终是 `blocked_harm`，收益不能抵消。
* phase2 末窗口中 **south** 在可隔离范围内同时通过收益与保护项
  （改善下界 3.07 分钟、改期率差上界为负），可作为对应范围的扩展依据；
  **hill** 保护项干净通过但收益下界 2.80 分钟未达到登记的 3 分钟门槛，
  只能继续试行、不能据此扩展；north、river 的 protected 改期率点估计
  越线（river 收益虽达标也不得抵消），其中 north 已有登记回落
  （2026-09-07），river 的并行扩量应回落。
* west、east、park 仅存在 `shared` 暴露，下一轮继续作为共享观察组，
  不能直接宣布改善；central 等保持 `none`，继续提供干净对照。
