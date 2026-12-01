"""不变量测试。覆盖通知/确认解耦、纪元失效、陈旧确认拒绝、两策略责任语义。"""

import unittest

from escalator.engine import Scenario, Simulation
from escalator.model import Person
from escalator.policy import FixedTimerPolicy, AckBoundaryPolicy
from escalator.analyze import summarize


def run(events, chain=("alice", "carol", "dave"), interval=60,
        people=None, policy=None):
    scn = Scenario(
        name="t",
        description="test",
        people=people or [
            Person("alice", "sre"), Person("bob", "sre"),
            Person("carol", "platform"), Person("dave", "platform"),
        ],
        incident_specs={"I": (list(chain), interval)},
        events=list(events),
    )
    return Simulation(scn, policy or AckBoundaryPolicy()).run()


class TestNotificationAckDecoupling(unittest.TestCase):
    def test_delivery_does_not_change_owner(self):
        # 通知送达但无人确认：确认边界策略下 owner 一直是 alice
        r = run([(0, "open", "I"), (100, "resolve", "I")])
        inc = r.incidents["I"]
        self.assertTrue(inc.notifications[("alice", 0)].delivered)
        self.assertIsNone(inc.acked_by)
        owners = {seg.owner for seg in inc.owner_segments}
        self.assertEqual(owners, {"alice"})

    def test_fixed_timer_unowned_before_first_ack(self):
        r = run([(0, "open", "I"), (100, "resolve", "I")],
                policy=FixedTimerPolicy())
        inc = r.incidents["I"]
        # 固定计时策略：从未确认 => 全程无人负责
        self.assertTrue(all(seg.owner is None for seg in inc.owner_segments))


class TestEpochStaleness(unittest.TestCase):
    def test_stale_ack_after_escalation_rejected(self):
        r = run([
            (0, "open", "I"),
            (70, "ack", "I", "alice"),    # 60s 已升级到 carol（纪元1）
            (120, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        self.assertEqual(len(inc.epochs), 2)
        self.assertEqual(inc.acks[-1].accepted, False)
        self.assertEqual(inc.acks[-1].reason, "stale_epoch")
        self.assertIsNone(inc.acked_by)

    def test_shift_change_makes_old_target_ack_stale(self):
        r = run([
            (0, "open", "I"),
            # 60s 自动升级到 carol（纪元1，通知送达），70s 排班切给 dave（纪元2）
            (70, "shift", "carol", "dave", "I"),
            (80, "ack", "I", "carol"),    # carol 只拿到纪元1的通知
            (90, "ack", "I", "dave"),     # dave 拿到纪元2，接手
            (120, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        reasons = [a.reason for a in inc.acks]
        self.assertEqual(reasons, ["stale_epoch", "accepted"])
        self.assertEqual(inc.acked_by, "dave")
        self.assertEqual(inc.acked_epoch, 2)

    def test_old_ack_cannot_override_new_ownership(self):
        # 旧确认即使更晚到达，也不能把责任从新归属人手里抢回来
        r = run([
            (0, "open", "I"),
            (70, "shift", "carol", "dave", "I"),  # 60s 升级 carol 后再排班
            (90, "ack", "I", "dave"),
            (100, "ack", "I", "carol"),  # 迟到的旧纪元确认
            (130, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        self.assertEqual(inc.acked_by, "dave")
        self.assertEqual(inc.acked_epoch, 2)
        # 最后一段责任仍属于 dave
        self.assertEqual(inc.owner_segments[-1].owner, "dave")


class TestOfflineRetryRecovery(unittest.TestCase):
    def test_offline_ack_dropped(self):
        r = run([
            (0, "open", "I"),
            (10, "offline", "alice"),
            (20, "ack", "I", "alice"),
            (40, "resolve", "I"),
        ])
        self.assertEqual(r.incidents["I"].acks[-1].reason, "offline_dropped")

    def test_backoff_then_recovery_redelivery(self):
        r = run([
            (0, "open", "I"),
            (5, "offline", "carol"),
            (70, "online", "carol"),      # 升级在60s：首次失败 -> 退避到70s，恢复即送达
            (120, "resolve", "I"),
        ])
        notif = r.incidents["I"].notifications[("carol", 1)]
        self.assertTrue(notif.delivered)
        self.assertEqual(notif.delivered_at, 70)
        self.assertEqual(notif.attempts, 2)

    def test_obsolete_epoch_notification_never_delivered(self):
        r = run([
            (0, "open", "I"),
            (10, "offline", "carol"),
            (10, "offline", "dave"),
            # 60s 自动升级给 carol（纪元1，投递失败），70s 排班切给 dave（纪元2）
            (70, "shift", "carol", "dave", "I"),
            (80, "online", "carol"),
            (140, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        carol_n1 = inc.notifications[("carol", 1)]
        self.assertTrue(carol_n1.obsolete)
        self.assertFalse(carol_n1.delivered)

    def test_retry_stops_after_obsoletion(self):
        # 离线窗口中纪元被切换：旧重试事件到期必须空转，不再产生尝试
        r = run([
            (0, "open", "I"),
            (10, "offline", "carol"),
            (10, "offline", "dave"),
            (70, "shift", "carol", "dave", "I"),
            (200, "online", "carol"),
            (220, "resolve", "I"),
        ])
        carol_n1 = r.incidents["I"].notifications[("carol", 1)]
        self.assertEqual(carol_n1.attempts, 1)  # 只有60s那一次失败，重试不再计数


class TestPolicySemantics(unittest.TestCase):
    def test_ack_boundary_keeps_previous_owner_until_ack(self):
        r = run([
            (0, "open", "I"),
            (60, "shift", "carol", "dave", "I"),
            (90, "ack", "I", "dave"),
            (120, "resolve", "I"),
        ], policy=AckBoundaryPolicy())
        inc = r.incidents["I"]
        # 0-60 alice 负责；60-90 alice 兜底且 pending；90 起 dave 负责
        seg0, seg1, seg2 = inc.owner_segments
        self.assertEqual((seg0.owner, seg0.pending), ("alice", False))
        self.assertEqual((seg1.owner, seg1.target, seg1.pending),
                         ("alice", "dave", True))
        self.assertEqual((seg2.owner, seg2.pending), ("dave", False))

    def test_fixed_timer_has_gap_ack_boundary_has_none(self):
        events = [
            (0, "open", "I"),
            (60, "shift", "carol", "dave", "I"),
            (90, "ack", "I", "dave"),
            (120, "resolve", "I"),
        ]
        fixed = summarize(run(events, policy=FixedTimerPolicy()))
        boundary = summarize(run(events, policy=AckBoundaryPolicy()))
        self.assertEqual(fixed["total_unowned_gap_s"], 90)
        self.assertEqual(boundary["total_unowned_gap_s"], 0)
        self.assertEqual(boundary["total_pending_handoff_s"], 30)

    def test_notification_behavior_identical_between_policies(self):
        # 策略只决定责任语义，绝不影响通知投递次数与时刻
        events = [
            (0, "open", "I"),
            (10, "offline", "carol"),
            (70, "online", "carol"),
            (80, "ack", "I", "carol"),
            (120, "resolve", "I"),
        ]
        rf = run(events, policy=FixedTimerPolicy())
        rb = run(events, policy=AckBoundaryPolicy())
        self.assertEqual(
            [(k, n.attempts, n.delivered_at) for k, n in
             sorted(rf.incidents["I"].notifications.items())],
            [(k, n.attempts, n.delivered_at) for k, n in
             sorted(rb.incidents["I"].notifications.items())],
        )

    def test_repeated_runs_have_no_state_leakage(self):
        # 同一 Scenario 实例连续跑两个策略、再重跑一次：
        # 运行态（Person.online 等）绝不能跨运行泄漏，投递结果必须逐次一致
        from escalator.engine import Scenario as S
        scn = S(
            name="leak",
            description="leak check",
            people=[
                Person("alice", "sre"), Person("bob", "sre"),
                Person("carol", "platform"), Person("dave", "platform"),
            ],
            incident_specs={"I": (["bob", "carol"], 60)},
            events=[
                (0, "open", "I"),
                (5, "offline", "bob"),
                (10, "offline", "carol"),
                (70, "online", "carol"),
                (100, "resolve", "I"),
            ],
        )

        def signature():
            inc = Simulation(scn, AckBoundaryPolicy()).run().incidents["I"]
            return sorted((k, n.attempts, n.delivered_at, n.obsolete)
                          for k, n in inc.notifications.items())

        first = signature()
        Simulation(scn, FixedTimerPolicy()).run()  # 中间插一次别的策略
        self.assertEqual(signature(), first)


class TestEscalationLifecycle(unittest.TestCase):
    def test_escalation_stops_after_ack(self):
        r = run([
            (0, "open", "I"),
            (30, "ack", "I", "alice"),     # alice 在升级前接手
            (200, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        self.assertEqual(len(inc.epochs), 1)  # 60s 定时器到期但当前纪元已接手
        self.assertEqual(inc.escalation_level, 0)

    def test_chain_end_does_not_crash(self):
        r = run([
            (0, "open", "I"),               # 链长3，60s->carol, 120s->dave 后到末端
            (200, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        self.assertEqual(inc.escalation_level, 2)
        self.assertEqual(inc.current_epoch.target, "dave")
        # 时间线收口完整，无开放区间
        self.assertTrue(all(seg.end is not None for seg in inc.owner_segments))

    def test_stale_escalation_timer_after_shift_ignored(self):
        # 30s 排班切换产生新纪元并重新计时；纪元0遗留的 60s 定时器到期必须作废。
        # 若旧定时器仍生效，60s 会错误地再触发一次升级（纪元数 >=3）。
        r = run([
            (0, "open", "I"),
            (30, "shift", "alice", "carol", "I"),   # 纪元1，目标 carol
            (40, "ack", "I", "carol"),              # 接手纪元1，升级链停止
            (200, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        self.assertEqual([e.since for e in inc.epochs], [0, 30])
        self.assertEqual(inc.acked_epoch, 1)

    def test_shift_rearms_escalation_timer(self):
        # 新纪元的升级计时器从切换时刻重新起算：30s 切换 -> 90s 才升级
        r = run([
            (0, "open", "I"),
            (30, "shift", "alice", "carol", "I"),
            (200, "resolve", "I"),
        ])
        inc = r.incidents["I"]
        self.assertEqual([e.since for e in inc.epochs], [0, 30, 90, 150])
        self.assertEqual([e.reason for e in inc.epochs],
                         ["open", "shift_change", "escalate", "escalate"])
        self.assertEqual(inc.epochs[-1].target, "dave")  # 到达升级链末端


if __name__ == "__main__":
    unittest.main(verbosity=2)
