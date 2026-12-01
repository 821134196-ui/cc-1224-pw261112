"""命令行入口：对同一场景分别跑两种策略并并排对比。

用法：
    python -m escalator.cli                 # 跑全部场景，文本报告
    python -m escalator.cli --scenario s3_cross_team_slow_ack
    python -m escalator.cli --json out.json # 同时导出机器可读结果
"""

from __future__ import annotations

import argparse
import copy
import json

from .analyze import summarize
from .engine import Simulation
from .policy import FixedTimerPolicy, AckBoundaryPolicy
from .scenarios import build_scenarios

POLICIES = [FixedTimerPolicy(), AckBoundaryPolicy()]


def _fmt_interval(start: int, end: int) -> str:
    return f"{start:>4}-{end:<4}({end - start:>3}s)"


def render_report(summaries: list[dict]) -> str:
    lines: list[str] = []
    by_name = {s["scenario"]: s for s in summaries}
    for scn in build_scenarios():
        lines.append("=" * 78)
        lines.append(f"场景 {scn.name}: {scn.description}")
        lines.append("=" * 78)
        pair = [by_name[f"{scn.name}:{p.name}"] for p in POLICIES]
        for s in pair:
            lines.append("")
            lines.append(f"── 策略: {s['policy']} " + "─" * 60)
            for iid, m in s["per_incident"].items():
                lines.append(f"  [{iid}] 生命周期 {m['lifecycle'][0]}s -> "
                             f"{m['lifecycle'][1]}s，最终接手: "
                             f"{m['resolved_by']} @ {m['resolved_ack_at']}s，"
                             f"纪元数: {m['epochs']}")
                lines.append("  责任时间线:")
                for row in m["timeline"]:
                    lines.append(
                        f"    {_fmt_interval(row.start, row.end)}  {row.state}"
                    )
                lines.append("  通知送达:")
                for key, n in m["notifications"].items():
                    flag = "作废" if n["obsolete"] else (
                        f"送达@{n['delivered_at']}s" if n["delivered"] else "未送达")
                    lines.append(
                        f"    {key:<14} 尝试 {n['attempts']} 次，{flag}"
                    )
                lines.append(f"  确认: 接受 {m['acks']['accepted']}，"
                             f"陈旧拒绝 {m['acks']['stale_epoch']}，"
                             f"无通知拒绝 {m['acks']['no_notification']}，"
                             f"离线丢弃 {m['acks']['offline_dropped']}")
                lines.append(f"  >> 无人接手间隔合计: {m['unowned_gap_s']}s；"
                             f"待接手(旧值班人兜底)合计: {m['pending_handoff_s']}s")
        # 并排对比
        fixed, ackb = pair
        lines.append("")
        lines.append("  对比汇总:")
        lines.append(f"    无人接手间隔:  固定计时 {fixed['total_unowned_gap_s']:>4}s "
                     f"vs 确认边界 {ackb['total_unowned_gap_s']:>4}s")
        lines.append(f"    待接手时长:    固定计时 {fixed['total_pending_handoff_s']:>4}s "
                     f"vs 确认边界 {ackb['total_pending_handoff_s']:>4}s")
        lines.append(f"    陈旧确认拒绝:  固定计时 {fixed['stale_acks_rejected']:>4}  "
                     f"vs 确认边界 {ackb['stale_acks_rejected']:>4}（两策略纪元规则一致）")
        lines.append(f"    投递尝试总数:  固定计时 {fixed['delivery_attempts']:>4}  "
                     f"vs 确认边界 {ackb['delivery_attempts']:>4}")
        lines.append("")
    return "\n".join(lines)


def _jsonable(summary: dict) -> dict:
    out = copy.deepcopy(summary)
    for m in out["per_incident"].values():
        m["timeline"] = [
            {"start": r.start, "end": r.end, "owner": r.owner,
             "target": r.target, "pending": r.pending, "state": r.state}
            for r in m["timeline"]
        ]
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地事故升级器仿真对比")
    parser.add_argument("--scenario", help="只跑指定场景（默认全部）")
    parser.add_argument("--json", dest="json_path", help="导出 JSON 结果")
    args = parser.parse_args(argv)

    scenarios = [s for s in build_scenarios()
                 if args.scenario is None or s.name == args.scenario]
    if not scenarios:
        parser.error(f"未知场景: {args.scenario}")

    summaries: list[dict] = []
    raw: list[dict] = []
    for scn in scenarios:
        for policy in POLICIES:
            result = Simulation(scn, policy).run()
            s = summarize(result)
            s["scenario"] = f"{scn.name}:{policy.name}"
            summaries.append(s)
            raw.append(_jsonable(s))

    print(render_report(summaries))
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
        print(f"JSON 已写入 {args.json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
