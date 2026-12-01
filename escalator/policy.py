"""两种升级 / 交接策略。

两策略共用同一套固定计时器（每隔 escalate_after 秒把通知目标推进到升级链
下一环），差别只在 *责任(owner)* 如何随纪元移动：

- FixedTimerPolicy：责任随计时器立刻转移。新目标在明确确认之前，事故处于
  无人负责状态，计入 unowned gap。
- AckBoundaryPolicy：纪元推进只改通知目标，责任留在原值班人身上；
  只有新目标对当前纪元明确确认，责任才在该确认时刻交接。因此永远没有
  无人负责的空档，跨团队转交期间记录为 pending handoff。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from .model import Incident, Epoch, OwnerSegment


class Policy(ABC):
    name: str = "policy"

    @abstractmethod
    def on_open(self, inc: Incident) -> None:
        """事故建立，生成纪元 0 与初始责任段。"""

    @abstractmethod
    def on_retarget(self, inc: Incident, epoch: Epoch, previous_owner: str | None) -> None:
        """新纪元产生（升级或排班切换）时如何维护责任时间线。"""

    @abstractmethod
    def on_valid_ack(self, inc: Incident, person: str, at: int) -> None:
        """收到针对当前纪元的合法确认时如何收口责任段。"""

    # ---- 共用工具 ----
    @staticmethod
    def _close_last_segment(inc: Incident, at: int) -> OwnerSegment | None:
        seg = inc.owner_segments[-1]
        if seg.end is None:
            seg.end = at
        return seg

    @staticmethod
    def on_resolve(inc: Incident, at: int) -> None:
        """解决时刻收口最后一个责任段（两策略一致）。"""
        if inc.owner_segments and inc.owner_segments[-1].end is None:
            inc.owner_segments[-1].end = at


class FixedTimerPolicy(Policy):
    """固定计时升级：计时到点，责任立即归属新目标。"""

    name = "fixed_timer"

    def on_open(self, inc: Incident) -> None:
        first = inc.epochs[-1]
        # 目标即负责人，但还没人确认 -> 从一开始就是无人负责空档
        inc.owner_segments.append(
            OwnerSegment(start=first.since, end=None, owner=None, target=first.target)
        )

    def on_retarget(self, inc: Incident, epoch: Epoch, previous_owner: str | None) -> None:
        self._close_last_segment(inc, epoch.since)
        # 责任立即切到新目标；在其确认前 owner 为空（无人接手）
        inc.owner_segments.append(
            OwnerSegment(start=epoch.since, end=None, owner=None, target=epoch.target)
        )

    def on_valid_ack(self, inc: Incident, person: str, at: int) -> None:
        self._close_last_segment(inc, at)
        inc.owner_segments.append(
            OwnerSegment(start=at, end=None, owner=person, target=person, pending=False)
        )


class AckBoundaryPolicy(Policy):
    """按确认边界交接：旧负责人负责到新目标明确接下为止。"""

    name = "ack_boundary"

    def on_open(self, inc: Incident) -> None:
        first = inc.epochs[-1]
        # 首位值班人从事故建立起就负责（即便其通知尚未送达 / 尚未确认）
        inc.owner_segments.append(
            OwnerSegment(
                start=first.since,
                end=None,
                owner=first.target,
                target=first.target,
                pending=False,
            )
        )

    def on_retarget(self, inc: Incident, epoch: Epoch, previous_owner: str | None) -> None:
        self._close_last_segment(inc, epoch.since)
        # 责任不转移：previous_owner 继续兜底，新目标只是“待接手”
        inc.owner_segments.append(
            OwnerSegment(
                start=epoch.since,
                end=None,
                owner=previous_owner,
                target=epoch.target,
                pending=previous_owner != epoch.target,
            )
        )

    def on_valid_ack(self, inc: Incident, person: str, at: int) -> None:
        self._close_last_segment(inc, at)
        # 确认边界：此刻责任才真正交到确认人手里
        inc.owner_segments.append(
            OwnerSegment(start=at, end=None, owner=person, target=person, pending=False)
        )
