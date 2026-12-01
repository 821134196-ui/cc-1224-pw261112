"""离散事件仿真引擎。

事件分为两类：
- 外部场景事件：open / offline / online / shift / ack / resolve
- 内部调度事件：escalate（固定升级计时器）、retry（离线通知退避重发）

不变量：
1. 通知与确认解耦 —— 送达只表示“收到”，只有合法 ack 才改变责任。
2. 纪元单调：每次升级 / 排班切换 epoch+1，旧纪元的待发通知标记 obsolete，
   旧纪元的 ack 一律以 stale_epoch 拒绝，旧确认永远盖不掉新归属。
3. 离线期间的 ack 尝试直接丢弃（人不在线无法操作），恢复后需重新确认。
"""

from __future__ import annotations

import copy
import heapq
from dataclasses import dataclass, field

from .model import Person, Incident, Epoch, Notification, AckRecord
from .policy import Policy


@dataclass
class Scenario:
    name: str
    description: str
    people: list[Person]
    # incident_id -> (升级链人名列表, 升级间隔秒)
    incident_specs: dict[str, tuple[list[str], int]]
    # (time, kind, *args)
    events: list[tuple]
    retry_base: int = 10
    retry_cap: int = 120


@dataclass
class SimResult:
    scenario: str
    policy: str
    incidents: dict[str, Incident]
    people: dict[str, Person]
    events: list[dict]
    deliveries: list[dict]
    end_time: int


class Simulation:
    def __init__(self, scenario: Scenario, policy: Policy):
        # 深拷贝场景：同一 Scenario 会被两种策略各跑一遍，
        # 人员在线状态等运行态绝不能跨运行泄漏
        self.scn = copy.deepcopy(scenario)
        self.policy = policy
        # 必须引用深拷贝后的人员，否则仿真会改到调用方的原始场景
        self.people: dict[str, Person] = {p.name: p for p in self.scn.people}
        self.incidents: dict[str, Incident] = {}
        self.heap: list[tuple] = []
        self._seq = 0
        self.event_log: list[dict] = []
        self.delivery_log: list[dict] = []
        self.clock = 0

    # ---------- 基础设施 ----------
    def _push(self, t: int, kind: str, **payload) -> None:
        self._seq += 1
        heapq.heappush(self.heap, (t, self._seq, kind, payload))

    def _log(self, t: int, kind: str, **payload) -> None:
        self.event_log.append({"t": t, "kind": kind, **payload})

    def run(self) -> SimResult:
        for ev in self.scn.events:
            t, kind, *args = ev
            self._push(t, kind, args=args)

        while self.heap:
            t, _, kind, payload = heapq.heappop(self.heap)
            self.clock = t
            handler = getattr(self, f"_on_{kind}", None)
            if handler is None:
                raise ValueError(f"未知事件类型: {kind}")
            handler(t, payload)

        end_time = self.clock
        for inc in self.incidents.values():
            if not inc.resolved:  # 防御：未显式解决也收口时间线
                self.policy.on_resolve(inc, end_time)
        return SimResult(
            scenario=self.scn.name,
            policy=self.policy.name,
            incidents=self.incidents,
            people=self.people,
            events=self.event_log,
            deliveries=self.delivery_log,
            end_time=end_time,
        )

    # ---------- 通知投递 ----------
    def _backoff(self, attempts: int) -> int:
        return min(self.scn.retry_base * (2 ** (attempts - 1)), self.scn.retry_cap)

    def _ensure_notification(self, inc: Incident, person: str, epoch_seq: int) -> Notification:
        key = (person, epoch_seq)
        notif = inc.notifications.get(key)
        if notif is None:
            notif = Notification(incident_id=inc.id, person=person, epoch=epoch_seq)
            inc.notifications[key] = notif
        return notif

    def _attempt_send(self, inc: Incident, notif: Notification, now: int) -> None:
        if notif.delivered or notif.obsolete:
            return
        notif.attempts += 1
        person = self.people[notif.person]
        if person.online:
            notif.delivered = True
            notif.delivered_at = now
            notif.next_retry_at = None
            self.delivery_log.append(
                {"t": now, "incident": inc.id, "person": notif.person,
                 "epoch": notif.epoch, "attempt": notif.attempts, "outcome": "delivered"}
            )
            self._log(now, "notify_delivered", incident=inc.id, person=notif.person,
                      epoch=notif.epoch, attempt=notif.attempts)
        else:
            next_retry = now + self._backoff(notif.attempts)
            notif.next_retry_at = next_retry
            self.delivery_log.append(
                {"t": now, "incident": inc.id, "person": notif.person,
                 "epoch": notif.epoch, "attempt": notif.attempts, "outcome": "failed"}
            )
            self._log(now, "notify_failed", incident=inc.id, person=notif.person,
                      epoch=notif.epoch, attempt=notif.attempts, next_retry=next_retry)
            self._push(next_retry, "retry", incident_id=inc.id,
                       person=notif.person, epoch=notif.epoch)

    def _mark_old_epochs_obsolete(self, inc: Incident, current_seq: int) -> None:
        for notif in inc.notifications.values():
            if notif.epoch < current_seq and not notif.delivered and not notif.obsolete:
                notif.obsolete = True
                self._log(self.clock, "notify_obsolete", incident=inc.id,
                          person=notif.person, epoch=notif.epoch)

    def _send_for_epoch(self, inc: Incident, epoch: Epoch) -> None:
        notif = self._ensure_notification(inc, epoch.target, epoch.seq)
        self._attempt_send(inc, notif, epoch.since)

    # ---------- 纪元推进（升级 / 排班切换共用） ----------
    def _arm_escalation(self, inc: Incident, epoch: Epoch) -> None:
        """为指定纪元安排一次升级；到期时若纪元已过期 / 已接手则自动失效。"""
        if inc.escalation_level >= len(inc.chain) - 1:
            return  # 已到升级链末端，无人可转
        self._push(epoch.since + inc.escalate_after, "escalate",
                   incident_id=inc.id, epoch_seq=epoch.seq)

    def _retarget(self, inc: Incident, new_target: str, now: int, reason: str) -> Epoch:
        previous_owner = inc.owner_segments[-1].owner
        epoch = Epoch(seq=inc.current_epoch.seq + 1, target=new_target,
                      reason=reason, since=now)
        inc.epochs.append(epoch)
        self._mark_old_epochs_obsolete(inc, epoch.seq)
        self.policy.on_retarget(inc, epoch, previous_owner)
        self._log(now, "retarget", incident=inc.id, epoch=epoch.seq,
                  target=new_target, reason=reason, previous_owner=previous_owner)
        self._send_for_epoch(inc, epoch)
        # 任何新纪元（含排班切换）都重新计时；旧纪元定时器到期会按 epoch_seq 失效
        self._arm_escalation(inc, epoch)
        return epoch

    # ---------- 外部事件 ----------
    def _on_open(self, t: int, payload) -> None:
        (incident_id,) = payload["args"]
        chain, escalate_after = self.scn.incident_specs[incident_id]
        inc = Incident(id=incident_id, opened_at=t, chain=list(chain),
                       escalate_after=escalate_after)
        self.incidents[incident_id] = inc
        epoch = Epoch(seq=0, target=chain[0], reason="open", since=t)
        inc.epochs.append(epoch)
        self.policy.on_open(inc)
        self._log(t, "open", incident=incident_id, chain=list(chain),
                  escalate_after=escalate_after)
        self._send_for_epoch(inc, epoch)
        self._arm_escalation(inc, epoch)

    def _on_offline(self, t: int, payload) -> None:
        (person_name,) = payload["args"]
        self.people[person_name].online = False
        self._log(t, "offline", person=person_name)

    def _on_online(self, t: int, payload) -> None:
        (person_name,) = payload["args"]
        person = self.people[person_name]
        person.online = True
        self._log(t, "online", person=person_name)
        # 恢复瞬间重发：所有属于此人、仍未送达且未失效的通知立即再试一次
        for inc in self.incidents.values():
            if inc.resolved:
                continue
            for notif in inc.notifications.values():
                if notif.person == person_name and not notif.delivered and not notif.obsolete:
                    self._attempt_send(inc, notif, t)

    def _on_shift(self, t: int, payload) -> None:
        args = payload["args"]
        old, new = args[0], args[1]
        only_incident = args[2] if len(args) > 2 else None
        targets = [only_incident] if only_incident else [
            iid for iid, inc in self.incidents.items()
            if not inc.resolved and inc.current_epoch.target == old
        ]
        for iid in targets:
            inc = self.incidents[iid]
            self._log(t, "shift_change", incident=iid, old=old, new=new)
            self._retarget(inc, new, t, reason="shift_change")

    def _on_ack(self, t: int, payload) -> None:
        incident_id, person_name = payload["args"]
        inc = self.incidents[incident_id]
        person = self.people[person_name]

        if not person.online:
            inc.acks.append(AckRecord(incident_id, person_name, t,
                                      epoch_seen=-1, accepted=False,
                                      reason="offline_dropped"))
            self._log(t, "ack_rejected", incident=incident_id, person=person_name,
                      reason="offline_dropped")
            return
        if inc.resolved:
            self._log(t, "ack_ignored_resolved", incident=incident_id, person=person_name)
            return

        seen_epoch = inc.last_delivered_epoch(person_name)
        if seen_epoch is None:
            inc.acks.append(AckRecord(incident_id, person_name, t, -1, False,
                                      "no_notification"))
            self._log(t, "ack_rejected", incident=incident_id, person=person_name,
                      reason="no_notification")
            return
        if seen_epoch != inc.current_epoch.seq:
            inc.acks.append(AckRecord(incident_id, person_name, t, seen_epoch, False,
                                      "stale_epoch"))
            self._log(t, "ack_rejected", incident=incident_id, person=person_name,
                      reason="stale_epoch", epoch_seen=seen_epoch,
                      epoch_current=inc.current_epoch.seq)
            return
        if inc.acked_by == person_name and inc.acked_epoch == seen_epoch:
            self._log(t, "ack_duplicate", incident=incident_id, person=person_name,
                      epoch=seen_epoch)
            return

        # 合法确认：按策略收口责任边界
        self.policy.on_valid_ack(inc, person_name, t)
        inc.acked_by = person_name
        inc.acked_at = t
        inc.acked_epoch = seen_epoch
        inc.acks.append(AckRecord(incident_id, person_name, t, seen_epoch, True,
                                  "accepted"))
        self._log(t, "ack_accepted", incident=incident_id, person=person_name,
                  epoch=seen_epoch)
        # 已接手：当前纪元其余待发通知作废（不再打扰升级链上的其他人）
        for notif in inc.notifications.values():
            if not notif.delivered and not notif.obsolete:
                notif.obsolete = True

    def _on_resolve(self, t: int, payload) -> None:
        (incident_id,) = payload["args"]
        inc = self.incidents[incident_id]
        inc.resolved_at = t
        self.policy.on_resolve(inc, t)
        for notif in inc.notifications.values():
            if not notif.delivered:
                notif.obsolete = True
        self._log(t, "resolve", incident=incident_id,
                  acked_by=inc.acked_by, acked_epoch=inc.acked_epoch)

    # ---------- 内部事件 ----------
    def _on_escalate(self, t: int, args) -> None:
        incident_id = args["incident_id"]
        epoch_seq = args["epoch_seq"]
        inc = self.incidents[incident_id]
        if inc.resolved:
            return
        if epoch_seq != inc.current_epoch.seq:
            return  # 排班切换等已产生新纪元，旧定时器作废
        if inc.acked_epoch == inc.current_epoch.seq:
            return  # 当前纪元已被接手，升级链停止推进
        if inc.escalation_level >= len(inc.chain) - 1:
            return  # 已到升级链末端，继续计时但无人可转

        inc.escalation_level += 1
        new_target = inc.chain[inc.escalation_level]
        self._retarget(inc, new_target, t, reason="escalate")

    def _on_retry(self, t: int, args) -> None:
        incident_id = args["incident_id"]
        person_name = args["person"]
        epoch_seq = args["epoch"]
        inc = self.incidents[incident_id]
        notif = inc.notifications.get((person_name, epoch_seq))
        if notif is None or notif.delivered or notif.obsolete or inc.resolved:
            return
        self._attempt_send(inc, notif, t)
