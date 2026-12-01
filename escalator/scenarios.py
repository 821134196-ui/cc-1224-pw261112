"""仿真场景。

时间单位为秒。事件元组形如 (t, kind, *args)：
- (t, "open",    incident_id)
- (t, "offline", person) / (t, "online", person)
- (t, "shift",   old_person, new_person[, incident_id])
- (t, "ack",     incident_id, person)
- (t, "resolve", incident_id)

注意：场景对象持有可变的 Person 运行态，仿真会就地修改在线状态。
模块不保存任何可变场景实例，外部一律通过 build_scenarios() 取全新对象，
绝不能跨仿真运行共享同一份场景。
"""

from .engine import Scenario
from .model import Person


# ---- 共用人员：两个团队，各两人（含接班人选）。每次调用都是全新实例 ----
def _people():
    return [
        Person("alice", "sre"),
        Person("bob", "sre"),
        Person("carol", "platform"),
        Person("dave", "platform"),
    ]


def _build_all() -> list[Scenario]:
    # 每次调用都经 _people() 取得全新 Person，杜绝跨仿真的运行态泄漏

    # S1：组合混沌 —— 离线、退避重发、恢复重发、跨团队升级、排班切换、陈旧确认全撞上
    s1 = Scenario(
        name="s1_chaos_combo",
        description=(
            "组合场景：值班人离线时的确认被丢弃 → 计时升级跨团队转交，升级通知撞上"
            "目标离线（退避重发+恢复重发）→ 原值班人的旧纪元确认被拒 → 排班切换新人，"
            "旧确认不得盖掉新归属 → 最终接手解决"
        ),
        people=_people(),
        incident_specs={"INC-1": (["alice", "carol", "dave"], 60)},
        events=[
            (0,   "open",    "INC-1"),                       # alice 在线，立即送达
            (20,  "offline", "alice"),
            (45,  "ack",     "INC-1", "alice"),              # 离线确认 -> 丢弃
            (50,  "offline", "carol"),                        # 升级目标提前离线
            (75,  "online",  "alice"),                        # alice 恢复（其通知早已送达）
            (85,  "online",  "carol"),                        # 升级通知重发成功（见送达统计）
            (90,  "ack",     "INC-1", "alice"),              # 纪元已到1(目标carol) -> 陈旧拒绝
            (100, "shift",   "carol", "dave"),               # 排班切换：carol -> dave（纪元2）
            (110, "ack",     "INC-1", "carol"),              # carol 对纪元1的确认 -> 陈旧拒绝
            (130, "ack",     "INC-1", "dave"),               # dave 明确接手纪元2
            (150, "resolve", "INC-1"),
        ],
    )

    # S2：离线 + 退避重发 + 恢复重发同时作用于同一通知
    s2 = Scenario(
        name="s2_offline_retry_recovery",
        description=(
            "通知发出后值班人立刻离线：退避重试持续失败，恢复瞬间立即重发成功；"
            "比较两种策略在“通知已送达但无人确认”阶段的责任空档"
        ),
        people=_people(),
        incident_specs={"INC-2": (["bob", "carol"], 120)},
        events=[
            (0,   "open",    "INC-2"),                        # bob 送达
            (5,   "offline", "bob"),                          # 后续无新通知（bob 已送达）
            (50,  "offline", "carol"),                        # 让升级目标提前离线
            (125, "online",  "carol"),                        # 升级通知在120失败，恢复立即重发
            (150, "ack",     "INC-2", "carol"),
            (180, "resolve", "INC-2"),
        ],
    )

    # S3：跨团队转交，对方迟迟不确认 —— 两策略差距最明显的场景
    s3 = Scenario(
        name="s3_cross_team_slow_ack",
        description=(
            "SRE alice 升级给 platform carol 后，carol 90 秒后才确认。"
            "固定计时策略下这 90 秒无人负责；确认边界策略下 alice 始终兜底"
        ),
        people=_people(),
        incident_specs={"INC-3": (["alice", "carol"], 60)},
        events=[
            # alice 忙于另一起事故未确认，60s 计时器到点自动升级给 carol
            (0,   "open",    "INC-3"),
            (150, "ack",     "INC-3", "carol"),              # 转交 90 秒后才接手
            (170, "resolve", "INC-3"),
        ],
    )

    # S4：排班切换点上的旧确认 —— 验证“旧确认盖不掉新归属”
    s4 = Scenario(
        name="s4_shift_race",
        description=(
            "升级目标 carol 已收到通知但未确认，排班切换到 dave；随后 carol 的确认"
            "与 dave 的确认竞争，只有 dave（当前纪元）的确认有效"
        ),
        people=_people(),
        incident_specs={"INC-4": (["alice", "carol", "dave"], 60)},
        events=[
            (0,   "open",    "INC-4"),
            (70,  "shift",   "carol", "dave"),               # -> dave（纪元2，送达）
            (75,  "ack",     "INC-4", "carol"),              # 纪元1确认 -> 拒绝
            (85,  "ack",     "INC-4", "dave"),               # 纪元2确认 -> 接手
            (110, "resolve", "INC-4"),
        ],
    )

    # S5：排班切换发生在离线窗口中，新接班人也离线 —— 重试链路连续接力
    s5 = Scenario(
        name="s5_shift_during_offline",
        description=(
            "alice 离线时升级到 carol（通知失败退避），紧接着排班切给同样离线的 dave；"
            "两人先后恢复，只有当前纪元 dave 的通知值得投递，旧纪元通知自动作废"
        ),
        people=_people(),
        incident_specs={"INC-5": (["alice", "carol", "dave"], 60)},
        events=[
            (0,   "open",    "INC-5"),                        # alice 送达
            (10,  "offline", "alice"),
            (40,  "offline", "carol"),
            (40,  "offline", "dave"),
            (70,  "shift",   "carol", "dave"),               # -> dave；carol 纪元1通知作废
            (100, "online",  "carol"),                        # carol 恢复：无有效通知可发
            (110, "online",  "dave"),                         # dave 恢复：纪元2立即重发成功
            (130, "ack",     "INC-5", "dave"),
            (150, "resolve", "INC-5"),
        ],
    )

    return [s1, s2, s3, s4, s5]


def build_scenarios() -> list[Scenario]:
    """每次调用从零构建全新场景（含全新 Person 实例），可安全地重复仿真。"""
    return _build_all()
