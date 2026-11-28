# -*- coding: utf-8 -*-
"""Agent 编排配置校验：把配错的成本从线上前移到上线前。

为什么这块比 badcase 归因更值钱：
badcase 是「已经答错了再补救」，编排校验是「根本不让它上线」。
一个客服 Agent 最常见的三种线上事故——工具名写错、该转人工没兜底、参数没处填——
全都能在配置层面静态查出来，不需要等真实对话。
"""
from typing import List

from model import AgentConfig, ConfigProblem, Severity

MAX_TOOL_TIMEOUT_MS = 8000
ALLOWED_OVERAGE = {"degrade", "block", "bill"}


def _p(cfg: AgentConfig, where: str, problem: str, sev: Severity) -> ConfigProblem:
    return ConfigProblem(agent_id=cfg.agent_id, where=where, problem=problem, severity=sev)


def check_tool_exists(cfg: AgentConfig) -> List[ConfigProblem]:
    out = []
    for name, intent in cfg.intents.items():
        for tool in intent.tools:
            if tool not in cfg.tools:
                out.append(_p(cfg, "意图 %s" % name,
                              "引用了不存在的工具 %s，线上的表现是「理解对了但答不出来」" % tool,
                              Severity.BLOCK))
    return out


def check_handoff(cfg: AgentConfig) -> List[ConfigProblem]:
    out = []
    for name, intent in cfg.intents.items():
        risky = [t for t in intent.tools if t in cfg.tools and cfg.tools[t].risky]
        if risky and not intent.handoff:
            out.append(_p(cfg, "意图 %s" % name,
                          "调用高风险工具 %s 却没有人工兜底，出错时用户只能等" % ",".join(risky),
                          Severity.BLOCK))
        if intent.handoff and cfg.handoff_threshold is None:
            out.append(_p(cfg, "意图 %s" % name,
                          "声明要转人工，但没设置信度阈值，等于全靠运气",
                          Severity.BLOCK))
    return out


def check_fallback(cfg: AgentConfig) -> List[ConfigProblem]:
    if cfg.fallback:
        return []
    missing = [n for n, i in cfg.intents.items() if not i.handoff]
    if missing:
        return [_p(cfg, "全局",
                   "以下意图既没有兜底意图也没有转人工：%s" % ",".join(missing),
                   Severity.BLOCK)]
    return []


def check_slots(cfg: AgentConfig) -> List[ConfigProblem]:
    """工具要求必填参数，但意图既没有澄清能力也没有人工兜底——参数只能靠猜。"""
    out = []
    for name, intent in cfg.intents.items():
        if intent.clarify or intent.handoff:
            continue
        for tool in intent.tools:
            t = cfg.tools.get(tool)
            if t and len(t.required) >= 2:
                out.append(_p(cfg, "意图 %s" % name,
                              "工具 %s 需要 %d 个必填参数（%s），但既不澄清也不转人工"
                              % (tool, len(t.required), ",".join(t.required)),
                              Severity.WARN))
    return out


def check_timeout(cfg: AgentConfig) -> List[ConfigProblem]:
    out = []
    for name, t in cfg.tools.items():
        if t.timeout_ms > MAX_TOOL_TIMEOUT_MS:
            out.append(_p(cfg, "工具 %s" % name,
                          "超时 %d ms 超过用户可感知阈值 %d ms" % (t.timeout_ms, MAX_TOOL_TIMEOUT_MS),
                          Severity.WARN))
    return out


def check_quota(cfg: AgentConfig) -> List[ConfigProblem]:
    action = cfg.quota.get("overage_action")
    if action is None:
        return []
    if action not in ALLOWED_OVERAGE:
        return [_p(cfg, "配额", "超限动作 %s 不在允许集合 %s 内"
                   % (action, "/".join(sorted(ALLOWED_OVERAGE))), Severity.BLOCK)]
    if action == "degrade" and not cfg.quota.get("degrade_to"):
        return [_p(cfg, "配额", "选择降级但没写降级到哪个模型，线上会直接报错", Severity.WARN)]
    return []


ALL_CHECKS = [check_tool_exists, check_handoff, check_fallback,
              check_slots, check_timeout, check_quota]


def validate(cfg: AgentConfig) -> List[ConfigProblem]:
    out = []
    for fn in ALL_CHECKS:
        out.extend(fn(cfg))
    order = {Severity.BLOCK: 0, Severity.WARN: 1, Severity.INFO: 2}
    out.sort(key=lambda p: order[p.severity])
    return out
