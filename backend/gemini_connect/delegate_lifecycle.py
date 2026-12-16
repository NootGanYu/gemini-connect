"""业务委派的只读准入与观察。观察结果不是总线写入指令。"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from .connector_store import project_connection_id
from .delegation import ACTIVE, TERMINAL, DelegationError


@dataclass(frozen=True)
class Target:
    root: Path
    project: str
    host: str
    required: str = 'read'
    browser: str = 'ego'

    @property
    def cid(self):
        return project_connection_id(self.project)

    def check(self, readiness):
        if not self.project or not self.host or self.required not in ('read', 'write') or self.browser not in ('ego', 'cdp'):
            raise DelegationError('invalid_target', '需要明确的项目、宿主、浏览器和任务能力。')
        if not isinstance(readiness, dict):
            raise DelegationError('readiness_unavailable', '无法确认工作区就绪状态。')
        if readiness.get('ok') is not True or readiness.get('status') != 'ready' or readiness.get('blockers') != []:
            raise DelegationError('workspace_not_ready', '请先检查初始化阻塞项，不自动派发。')
        expected = dict(root=str(self.root.resolve(strict=True)), project=self.project, cid=self.cid,
                        host=self.host, required=self.required, browser=self.browser)
        if any(readiness.get(key) != value for key, value in expected.items()):
            raise DelegationError('workspace_mismatch', '工作区、项目、专属身份或宿主不匹配。')
        rights, proof = readiness.get('effective'), readiness.get('verified')
        if (readiness.get('workspaceReady') is not True or readiness.get('hostResumeVerified') is not True
                or not isinstance(rights, dict) or not isinstance(proof, dict)
                or rights.get('read') != 'allow' or proof.get('read') != 'passed'
                or proof.get(self.required) != 'passed'
                or self.required == 'write' and rights.get('write') not in ('allow', 'ask')):
            raise DelegationError('unverified_capability', '当前宿主或所需能力尚未验证。')


@dataclass(frozen=True)
class Budget:
    total: float = 900
    prepare: float = 60
    # One Ego process covers navigation (45s), editor (45s), mode and
    # mention selection (12+8+8s), chat confirmation (60s) and startup/IPC.
    send: float = 210
    claim: float = 90
    execute: float = 900
    grace: float = 30
    acceptance: float = 240

    def __post_init__(self):
        if any(not isfinite(value) or value <= 0 for value in vars(self).values()):
            raise ValueError('等待预算必须是有限的正数。')


@dataclass(frozen=True)
class Identity:
    instance: str
    project: str
    cid: str
    task_id: str


@dataclass(frozen=True)
class Observation:
    stage: str
    reason: str = ''
    next_action: str = 'wait'
    remaining: float = 0


class Watch:
    """单次后台观察。调用方使用同一单调时钟；恢复只取快照，不重启等待。"""

    def __init__(self, identity: Identity, started: float, budget: Budget = Budget()):
        self.identity = identity
        self.started = started
        self.budget = budget
        self.sending = self.sent = self.claimed = self.ended = self.accepting = None
        self.attempts = 0

    def _until(self, stage, now, start, allowance):
        total = self.started + self.budget.total
        deadline = min(total, start + allowance)
        if now >= deadline:
            return Observation(stage, 'total_timeout' if deadline == total else stage + '_timeout', 'recover')
        return Observation(stage, remaining=deadline - now)

    def prepare(self, now):
        return self._until('prepare', now, self.started, self.budget.prepare)

    def begin_send(self, now):
        if self.sending is not None or self.prepare(now).reason:
            raise DelegationError('send_not_allowed', '准备超时或已开始派发。')
        self.sending = now

    def reset_page_end(self):
        self.ended = None

    def observe(self, task, now, *, confirmed=False, page_ended=False, lost=False,
                denied: Identity | None = None, accepting=False):
        # denied 只能来自已认证的任务级拒绝事件，不接受网页文本或项目级审计猜测。
        key = self.identity
        status = task.get('status')
        if (task.get('project') != key.project or task.get('task_id') != key.task_id
                or status not in ACTIVE | TERMINAL
                or task.get('claimed_by') not in (None, key.cid)):
            raise DelegationError('task_mismatch', '任务或领取身份不匹配。')
        if status in TERMINAL:
            return Observation('terminal', next_action='retrieve')
        if denied == key:
            return Observation('blocked', 'permission_denied', 'recover')
        if self.sending is None:
            return self.prepare(now)
        if confirmed and self.sent is None:
            self.sent = now
        if status in ('claimed', 'running'):
            if task.get('claimed_by') != key.cid:
                raise DelegationError('identity_mismatch', '领取缺少专属身份。')
            if self.claimed is None:
                self.claimed = now
            if task.get('acceptance_attempts', 0) > self.attempts:
                self.attempts = task['acceptance_attempts']
                self.accepting = self.ended = None
            if accepting:
                if self.accepting is None:
                    self.accepting = now
                return self._until('acceptance', now, self.accepting, self.budget.acceptance)
            if self.accepting is not None or self.attempts:
                # 验收重试仍属原任务，不用上一次网页结束信号提前终止。
                return self._until('retry', now, self.claimed, self.budget.execute)
            if page_ended and self.ended is None:
                self.ended = now
            execution = self._until('report', now, self.claimed, self.budget.execute)
            if self.ended is not None:
                grace = self._until('grace', now, self.ended, self.budget.grace)
                if grace.remaining <= execution.remaining:
                    return grace
            return execution
        if lost and self.sent is None:
            return Observation('send', 'send_uncertain', 'recover')
        if self.sent is None:
            return self._until('send', now, self.sending, self.budget.send)
        return self._until('claim', now, self.sent, self.budget.claim)
