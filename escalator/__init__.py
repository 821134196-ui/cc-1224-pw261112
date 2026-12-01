"""本地事故升级器（离散事件仿真）。

核心概念：
- 通知（notification）与接手（ack）是两个独立状态：送达不等于有人负责。
- 每次改派目标（升级 / 排班切换）都会产生一个新的 *归属纪元(epoch)*，
  旧纪元的确认永远无法覆盖新归属。
- 两种策略：
  - FixedTimerPolicy：计时到点即转移责任，新目标未确认前计入无人接手间隔。
  - AckBoundaryPolicy：跨团队 / 排班转交后原值班人继续负责，
    直到新目标明确确认，期间只计“待接手(pending)”不计“无人负责(gap)”。
"""

from .model import Person, Incident, Epoch, Notification, AckRecord, OwnerSegment
from .policy import FixedTimerPolicy, AckBoundaryPolicy
from .engine import Simulation, Scenario, SimResult
from .scenarios import build_scenarios

__all__ = [
    "Person",
    "Incident",
    "Epoch",
    "Notification",
    "AckRecord",
    "OwnerSegment",
    "FixedTimerPolicy",
    "AckBoundaryPolicy",
    "Simulation",
    "Scenario",
    "SimResult",
    "build_scenarios",
]
