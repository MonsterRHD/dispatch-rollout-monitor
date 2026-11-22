# 上门派单软件的滚动放量与回落复核

居家服务派单软件的本地运行资料。业务日为北京时间。保护预约是新单开始前已确认时段的预约。分钟数是到首次人工接纳的时长；最终履约字段和改约字段独立。observed_at 是履约结果齐备时点。共享接单点以同期在岗关系决定，不能由实际转单向前重分组。

资料均为合成记录，采用 UTF-8 编码。交换字段、标识和状态见[资料说明](docs/data.md)。

项目使用 Python 3.11.2，资料查看与检测只依赖标准库。在项目目录运行以下命令，可查看各集合的记录数，并检查字段、重复键与跨表引用。

```sh
python3 inspect_records.py
python3 -m unittest discover -s tests -v
```

## 滚动放量复核

`rollout_review/` 在上述资料上实现按观察轮次的可解释复核：暴露三分
（直接放量/经共享站受影响/无影响）、按日期走满的结果窗口、登记门槛下的
收益与保护项检验、共享影响面、以及本地模拟的核准/回落与哈希链审计日志。
口径与命令见[复核说明](docs/review.md)。

```sh
python3 rollout_review/cli.py review
python3 rollout_review/cli.py impact --area river --as-of 2026-09-27
python3 rollout_review/cli.py status
```

处置只写本地 `runtime/`（已被 git 忽略），不修改登记资料，也不接真实派单系统。
