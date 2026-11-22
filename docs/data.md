# 资料说明

各集合保存在 `data/`，JSON 对象的 `fields` 为字段列表，`key` 为集合主键，`rows` 为记录数组。各记录值均为字符串，空串含义以各集合的说明为准。

## phase_plan

分批比较与复看的登记。收益取同时间到首接纳的平均分钟改善，保护项取约定改期率差额。保护上限、最小有意义改善量及误判预算均在查看前登记。

主键为 `id`，字段为 `id`、`phase`、`start`、`end`、`look_dates`、`horizon_days`、`benefit_minutes`、`harm_limit`、`alpha`。

## shares

在岗共享关系及可用日期。两个区共享同一接单点就可能相互影响。

主键为 `id`，字段为 `id`、`area`、`station`、`start`、`end`。

## requests

一笔服务的原入组、实际处理方式、结果承接站与保护范围。

主键为 `request`，字段为 `request`、`opened`、`area`、`phase`、`assigned`、`actual`、`station`、`cohort`。

## results

已完成回收的履约结果；0/1 为否或是。

主键为 `request`，字段为 `request`、`first_minutes`、`withdrawn`、`displaced`、`met_promise`、`observed_at`。

## switches

实际开关记录与提交的后续范围。signed 是先前核准，proposed 尚未核准。

主键为 `id`，字段为 `id`、`area`、`mode`、`state`、`effective`、`reason`。

## bookings

仍负有承诺的预约。作为 protected 受影响预约的后续复核对象。

主键为 `booking`，字段为 `booking`、`related_request`、`station`、`promised`、`fulfilled`。
