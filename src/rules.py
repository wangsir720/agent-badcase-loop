# -*- coding: utf-8 -*-
"""badcase 判定规则。

设计原则：
1. 每条规则只回答一个是非题，证据必须是对话里能翻到的那一句；
2. 判定顺序按「严重度」而不是「出现顺序」，让最贵的问题先被看到；
3. 同一个对话命中多条时全部保留——因为它们对应不同的修复方（算法/知识库/话术/流程）。
"""
import re
from typing import List

from model import (CATEGORY_LABEL, CATEGORY_META, Category, Dialog,
                   Finding, Severity)

# 用户表达不满的信号词。只用于归因，不参与回复生成。
NEGATIVE_HINTS = ["投诉", "垃圾", "什么玩意", "没用", "生气", "差评", "你们到底", "找人工"]
# 机器人自己承认答不上的表达
UNKNOWN_HINTS = ["不知道", "无法回答", "不太清楚", "建议您咨询", "查询不到"]
# 硬邦邦的模板话术
COLD_HINTS = ["无法为您", "请您自行", "不符合规定", "不能办理"]

LATENCY_WARN_MS = 8000       # 单轮超过 8 秒，用户会怀疑断线
LOOP_REPEAT = 3              # 同一问法重复到第 3 次就算打转


def _mk(category: Category, dialog: Dialog, evidence: str, fix: str = "") -> Finding:
    severity, default_fix = CATEGORY_META[category]
    return Finding(category=category, severity=severity, dialog_tag=dialog.tag(),
                   evidence=evidence, fix=fix or default_fix)


def check_tool_fail(d: Dialog) -> List[Finding]:
    """工具调用失败：模型说了「已经帮您查」但工具本身报错。"""
    out = []
    for t in d.tool_calls():
        if t.tool_ok is False:
            out.append(_mk(Category.TOOL_FAIL, d,
                           "工具 %s 调用失败（该轮对话仍继续生成回复）" % (t.tool or "unknown")))
    return out


def check_intent_miss(d: Dialog) -> List[Finding]:
    """意图置信度低且没有澄清：模型在硬猜。"""
    out = []
    for t in d.user_turns():
        if t.intent and t.confidence is not None and t.confidence < 0.6:
            out.append(_mk(Category.INTENT_MISS, d,
                           "「%s」被判为 %s，置信度 %.2f，且没有澄清追问"
                           % (t.text[:18], t.intent, t.confidence)))
    return out


def check_loop(d: Dialog) -> List[Finding]:
    """同一句话问了三遍：说明第一轮就没解决，且模型没有换策略。"""
    counts = {}
    for t in d.user_turns():
        key = t.text.strip()
        if not key:
            continue
        counts[key] = counts.get(key, 0) + 1
    out = []
    for text, n in counts.items():
        if n >= LOOP_REPEAT:
            out.append(_mk(Category.LOOP, d, "同一问法出现 %d 次：「%s」" % (n, text[:18])))
    return out


def check_no_knowledge(d: Dialog) -> List[Finding]:
    """机器人承认答不上来。"""
    out = []
    for t in d.agent_turns():
        if any(h in t.text for h in UNKNOWN_HINTS):
            hit = next(h for h in UNKNOWN_HINTS if h in t.text)
            out.append(_mk(Category.NO_KNOWLEDGE, d,
                           "回复里出现「%s」：%s" % (hit, t.text[:24])))
    return out


def check_handoff_late(d: Dialog) -> List[Finding]:
    """没解决又没转人工，或者用户明显炸了还在自动回复。"""
    out = []
    angry = any(any(h in t.text for h in NEGATIVE_HINTS) for t in d.user_turns())
    if d.resolved is False and not d.transferred:
        out.append(_mk(Category.HANDOFF_LATE, d,
                       "标记未解决，但全程未转人工，共 %d 轮" % len(d.turns)))
    elif angry and not d.transferred:
        out.append(_mk(Category.HANDOFF_LATE, d, "用户出现强烈不满表达，仍由机器人继续应答"))
    return out


def check_policy_conflict(d: Dialog) -> List[Finding]:
    """同一问题给了两套数字：比答不出更伤，因为用户会拿它当承诺。"""
    out = []
    # 只认「数字 + 单位」这种能被用户当作承诺的说法，泛泛的形容词不参与比较
    patterns = [
        (r"(\d+)\s*个?工作日", "工作日"),
        (r"(\d+)\s*天", "天"),
        (r"(\d+)\s*元", "元"),
        (r"(\d+)\s*%", "%"),
    ]
    unit_map = {}
    for t in d.agent_turns():
        for pat, unit in patterns:
            for m in re.finditer(pat, t.text):
                unit_map.setdefault(unit, set()).add(m.group(1) + unit)
    for unit, vals in unit_map.items():
        if len(vals) >= 2:
            out.append(_mk(Category.POLICY_CONFLICT, d,
                           "同一对话里出现多个%s口径：%s"
                           % (unit, " / ".join(sorted(vals)))))
    return out


def check_tone(d: Dialog) -> List[Finding]:
    """模板话术把用户顶回去。"""
    out = []
    for t in d.agent_turns():
        if any(h in t.text for h in COLD_HINTS):
            hit = next(h for h in COLD_HINTS if h in t.text)
            out.append(_mk(Category.TONE, d, "回复含硬话术「%s」：%s" % (hit, t.text[:24])))
    return out


def check_latency(d: Dialog) -> List[Finding]:
    """单轮时延超阈值。归为体验类，可补救。"""
    if d.max_latency() > LATENCY_WARN_MS:
        return [Finding(Category.LATENCY, Severity.INFO, d.tag(),
                        "单轮最大时延 %d ms，超过 %d ms" % (d.max_latency(), LATENCY_WARN_MS),
                        "先看是模型慢还是工具慢，别靠加机器糊过去")]
    return []


ALL_CHECKS = [
    check_policy_conflict,   # 先跑最贵的
    check_tool_fail,
    check_handoff_late,
    check_intent_miss,
    check_no_knowledge,
    check_loop,
    check_tone,
    check_latency,
]


def analyze(d: Dialog) -> List[Finding]:
    out = []
    for fn in ALL_CHECKS:
        out.extend(fn(d))
    return out


def analyze_all(dialogs) -> List[Finding]:
    out = []
    for d in dialogs:
        out.extend(analyze(d))
    return out


def summarize(findings: List[Finding]):
    """按类别计数 + 按严重度排序，给报告直接用。"""
    rows = []
    for cat in Category:
        hits = [f for f in findings if f.category == cat]
        if not hits:
            continue
        sev = CATEGORY_META[cat][0]
        rows.append(dict(category=cat, label=CATEGORY_LABEL[cat], severity=sev,
                         count=len(hits), dialogs=sorted({f.dialog_tag for f in hits}),
                         fix=CATEGORY_META[cat][1]))
    order = {Severity.BLOCK: 0, Severity.WARN: 1, Severity.INFO: 2}
    rows.sort(key=lambda r: (order[r["severity"]], -r["count"]))
    return rows
