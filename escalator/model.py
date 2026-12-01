"""领域模型：人员、事故纪元、通知、确认记录与责任段。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Person:
    """值班人。在线状态随场景事件变化（离线 / 恢复）。"""

    name: str
    team: str
    online: bool = True


@dataclass
class Epoch:
    """一个归属纪元：incident 在某段时间内的当前目标人。

    seq 单调递增，每次升级或排班切换都会 +1。
    任何 ack 都必须带上它所应答通知的纪元号；纪元不匹配即为陈旧确认，直接拒绝。
    """

    seq: int
    target: str  # Person.name
    reason: str  # "open" | "escalate" | "shift_change"
    since: int  # 纪元开始时刻（秒）


@dataclass
class Notification:
    """一条事故通知。同一 (人, 纪元) 只投递一次，重试与恢复重发都复用该记录。"""

    incident_id: str
    person: str
    epoch: int
    attempts: int = 0
    delivered: bool = False
    delivered_at: Optional[int] = None
    next_retry_at: Optional[int] = None
    obsolete: bool = False  # 纪元已过期，不再投递，也不允许据此 ack


@dataclass
class AckRecord:
    """一次确认尝试的审计记录（含被拒绝的陈旧确认）。"""

    incident_id: str
    person: str
    at: int
    epoch_seen: int  # 应答人看到的通知纪元
    accepted: bool
    reason: str  # "accepted" | "stale_epoch" | "no_notification" | "offline_dropped"


@dataclass
class OwnerSegment:
    """责任时间线：[start, end) 内由 owner 负责。

    end=None 表示事故解决时由引擎收口。
    owner=None 表示该时段无人负责（只在固定计时策略下出现）。
    对 AckBoundaryPolicy，owner 始终非空，另用 pending=True 标记“已转交但未接手”。
    """

    start: int
    end: Optional[int]
    owner: Optional[str]
    target: Optional[str] = None
    pending: bool = False


@dataclass
class Incident:
    """一次事故的完整运行态。"""

    id: str
    opened_at: int
    chain: list[str]  # 升级链上的人名（含首位值班人）
    escalate_after: int  # 固定升级间隔（秒），两种策略共用同一个计时器
    epochs: list[Epoch] = field(default_factory=list)
    notifications: dict[tuple[str, int], Notification] = field(default_factory=dict)
    acks: list[AckRecord] = field(default_factory=list)
    owner_segments: list[OwnerSegment] = field(default_factory=list)
    acked_by: Optional[str] = None
    acked_at: Optional[int] = None
    acked_epoch: Optional[int] = None
    resolved_at: Optional[int] = None
    escalation_level: int = 0  # chain 下标

    # ---- 便捷查询 ----
    @property
    def current_epoch(self) -> Epoch:
        return self.epochs[-1]

    @property
    def resolved(self) -> bool:
        return self.resolved_at is not None

    def last_delivered_epoch(self, person: str) -> Optional[int]:
        """该人最近一次真正送达的通知所属纪元，用于校验 ack 的合法性。"""
        best: Optional[int] = None
        for n in self.notifications.values():
            if n.person == person and n.delivered and (best is None or n.epoch > best):
                best = n.epoch
        return best
