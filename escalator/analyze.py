"""指标计算与时间线渲染。

对每次仿真输出三类视图：
1. 逐时段责任时间线：每个区间谁在负责 / 谁是待接手目标 / 是否无人负责。
2. 送达统计：每人的投递尝试、成功送达次数、首次送达延迟。
3. 关键间隔：无人接手总时长（仅固定计时策略可能 >0）、待接手时长、陈旧确认数。
"""

from __future__ import annotations

from dataclasses import dataclass

from .engine import SimResult
from .model import Incident


@dataclass
class TimelineRow:
    start: int
    end: int
    owner: str | None
    target: str | None
    pending: bool

    @property
    def duration(self) -> int:
        return self.end - self.start

    @property
    def state(self) -> str:
        if self.owner is None:
            return "UNOWNED"
        if self.pending:
            return f"PENDING({self.owner}->{self.target})"
        return f"OWNED({self.owner})"


def timeline(inc: Incident) -> list[TimelineRow]:
    rows = []
    for seg in inc.owner_segments:
        rows.append(TimelineRow(seg.start, seg.end or inc.resolved_at or 0,
                                seg.owner, seg.target, seg.pending))
    return rows


def unowned_gap_seconds(inc: Incident) -> int:
    """无人接手间隔：owner 为空的区间总长（固定计时策略的核心痛点）。"""
    return sum(
        (seg.end - seg.start) for seg in inc.owner_segments if seg.owner is None
    )


def pending_seconds(inc: Incident) -> int:
    """待接手时长：责任在旧值班人、等待新目标确认的区间总长。"""
    return sum(
        (seg.end - seg.start) for seg in inc.owner_segments if seg.pending
    )


def delivery_stats(result: SimResult) -> dict[str, dict]:
    stats: dict[str, dict] = {}
    for d in result.deliveries:
        s = stats.setdefault(d["person"], {
            "attempts": 0, "delivered": 0, "failures": 0,
            "first_delivered_at": None, "epochs": set()
        })
        s["attempts"] += 1
        s["epochs"].add(d["epoch"])
        if d["outcome"] == "delivered":
            s["delivered"] += 1
            if s["first_delivered_at"] is None:
                s["first_delivered_at"] = d["t"]
        else:
            s["failures"] += 1
    for s in stats.values():
        s["epochs"] = sorted(s["epochs"])
    return stats


def ack_stats(inc: Incident) -> dict[str, int]:
    out = {"accepted": 0, "stale_epoch": 0, "no_notification": 0,
           "offline_dropped": 0}
    for a in inc.acks:
        out[a.reason] = out.get(a.reason, 0) + 1
    return out


def incident_metrics(result: SimResult, inc: Incident) -> dict:
    tl = timeline(inc)
    return {
        "incident": inc.id,
        "lifecycle": (inc.opened_at, inc.resolved_at),
        "resolved_by": inc.acked_by,
        "resolved_ack_at": inc.acked_at,
        "epochs": len(inc.epochs),
        "unowned_gap_s": unowned_gap_seconds(inc),
        "pending_handoff_s": pending_seconds(inc),
        "timeline": tl,
        "acks": ack_stats(inc),
        "notifications": {
            f"{n.person}@e{n.epoch}": {
                "attempts": n.attempts,
                "delivered": n.delivered,
                "delivered_at": n.delivered_at,
                "obsolete": n.obsolete,
            }
            for n in inc.notifications.values()
        },
    }


def summarize(result: SimResult) -> dict:
    per_incident = {
        iid: incident_metrics(result, inc)
        for iid, inc in result.incidents.items()
    }
    total_gap = sum(m["unowned_gap_s"] for m in per_incident.values())
    total_pending = sum(m["pending_handoff_s"] for m in per_incident.values())
    total_stale = sum(m["acks"]["stale_epoch"] for m in per_incident.values())
    total_offline_drop = sum(
        m["acks"]["offline_dropped"] for m in per_incident.values()
    )
    total_attempts = sum(
        s["attempts"] for s in delivery_stats(result).values()
    )
    return {
        "scenario": result.scenario,
        "policy": result.policy,
        "total_unowned_gap_s": total_gap,
        "total_pending_handoff_s": total_pending,
        "stale_acks_rejected": total_stale,
        "offline_acks_dropped": total_offline_drop,
        "delivery_attempts": total_attempts,
        "per_incident": per_incident,
        "deliveries": delivery_stats(result),
    }
