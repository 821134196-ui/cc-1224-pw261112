# 本地事故升级器（Local Incident Escalator）

一个零依赖的离散事件仿真，对比两种事故交接语义在**离线 / 退避重发 / 恢复重发
同时发生**时的表现：

| 策略 | 责任如何移动 | 无人接手空档 |
| --- | --- | --- |
| `fixed_timer`（固定计时升级） | 计时器到点，责任立即归新目标；对方确认前无人负责 | 有，计入 `unowned_gap_s` |
| `ack_boundary`（按确认边界交接） | 纪元推进只改通知目标，原值班人继续兜底，直到新目标明确确认 | 无；等待期计入 `pending_handoff_s` |

## 核心不变量

1. **通知 ≠ 接手**：`Notification.delivered` 只表示送达，只有合法 `AckRecord`
   才会改变责任时间线。
2. **纪元（epoch）单调**：每次升级或排班切换 `epoch.seq += 1`。
   - 旧纪元未送达的通知标记 `obsolete`，重试事件到期空转；
   - 旧纪元的确认一律以 `stale_epoch` 拒绝——**旧确认永远盖不掉新归属**；
   - 旧纪元遗留的升级定时器到期按 `epoch_seq` 校验后作废，新纪元重新计时。
3. **离线语义**：离线期间的 ack 直接丢弃（`offline_dropped`）；离线通知按
   指数退避重发（10s 起，封顶 120s），恢复瞬间立即重发一次。
4. **策略与投递解耦**：两种策略跑出的通知尝试次数、送达时刻完全一致，
   差别只在责任时间线（有测试锁定）。

## 目录结构

```
escalator/
  model.py      # Person / Incident / Epoch / Notification / AckRecord / OwnerSegment
  policy.py     # FixedTimerPolicy 与 AckBoundaryPolicy
  engine.py     # 事件堆、通知重试、纪元失效、确认校验
  scenarios.py  # 5 个场景（含离线+重发+恢复的组合混沌场景）
  analyze.py    # 责任时间线、送达统计、无人接手 / 待接手间隔
  cli.py        # 文本报告 + JSON 导出
tests/
  test_escalator.py  # 16 个不变量测试
```

## 运行

```bash
# 全部场景，两策略并排对比
python3 -m escalator.cli

# 单场景
python3 -m escalator.cli --scenario s3_cross_team_slow_ack

# 导出机器可读结果
python3 -m escalator.cli --json result.json

# 测试
python3 -m unittest discover -s tests -v
```

## 场景一览

| 场景 | 看点 |
| --- | --- |
| `s1_chaos_combo` | 离线确认丢弃、升级通知撞离线（退避+恢复重发）、两次陈旧确认被拒、排班切换 |
| `s2_offline_retry_recovery` | 同一通知的退避重发与恢复重发接力 |
| `s3_cross_team_slow_ack` | 跨团队转交后 90s 才确认：90s 无人负责 vs 90s 旧值班人兜底 |
| `s4_shift_race` | 排班切换点上新旧确认竞争，只有当前纪元的确认有效 |
| `s5_shift_during_offline` | 离线窗口中连续改派，旧纪元通知自动作废、重试链路接力 |

## 关键结论

在所有场景中 `ack_boundary` 的 `unowned_gap_s` 恒为 0，代价是等待期责任挂在
原值班人名下（`pending_handoff_s`）；`fixed_timer` 在每个未确认纪元都累积
无人负责时长。两者的陈旧确认拒绝数与投递尝试数一致——纪元机制是策略无关的
公共底座。
