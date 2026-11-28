# -*- coding: utf-8 -*-
"""报告拼装：把三块结论压成一张能开会用的纸。

一张好的 badcase 周报只需要回答四个问题：
1. 自助率是多少，转人工率是多少（业务健康度）；
2. 哪一类问题最贵（先修哪个）；
3. 修它要动谁（算法/知识库/话术/流程/配置）；
4. 成本有没有异常（账单会不会炸）。
"""
import json
from typing import Dict, List

import quota as Q
import rules as R
from model import (CATEGORY_LABEL, Category, Dialog, Finding, Severity,
                   TenantQuota, Usage)


def headline(dialogs: List[Dialog]) -> Dict[str, float]:
    n = len(dialogs)
    if not n:
        return dict(total=0, resolved=0.0, transfer=0.0, avg_turns=0.0, csat=0.0)
    resolved = sum(1 for d in dialogs if d.resolved is True)
    transferred = sum(1 for d in dialogs if d.transferred)
    turns = sum(len(d.user_turns()) for d in dialogs)
    csats = [d.csat for d in dialogs if isinstance(d.csat, int)]
    return dict(
        total=n,
        resolved=resolved / n,
        transfer=transferred / n,
        avg_turns=round(turns / n, 2),
        csat=round(sum(csats) / len(csats), 2) if csats else 0.0,
    )


def priced_findings(findings: List[Finding], dialogs: List[Dialog]) -> List[dict]:
    """按「严重度 → 波及对话数」排优先级，并把修复方写清楚。"""
    owner = {
        Category.INTENT_MISS: "算法 / 训练集",
        Category.TOOL_FAIL: "研发 / 接口",
        Category.NO_KNOWLEDGE: "知识库运营",
        Category.POLICY_CONFLICT: "业务口径",
        Category.LOOP: "对话策略",
        Category.HANDOFF_LATE: "流程 / 阈值",
        Category.TONE: "话术模板",
        Category.LATENCY: "研发 / 性能",
    }
    rows = R.summarize(findings)
    for r in rows:
        r["owner"] = owner[r["category"]]
    return rows


def render(dialogs: List[Dialog], findings: List[Finding],
           problems: List[dict], quota_block: List[dict]) -> str:
    h = headline(dialogs)
    L = []
    L.append("客服 Agent 上线体检")
    L.append("=" * 60)
    L.append("样本：%d 通对话（合成样本，仅验证口径与算法）" % h["total"])
    L.append("自助解决率 %.1f%% ｜ 转人工率 %.1f%% ｜ 平均用户轮次 %.2f ｜ 平均满意度 %.2f"
             % (h["resolved"] * 100, h["transfer"] * 100, h["avg_turns"], h["csat"]))
    L.append("")

    L.append("一、badcase 归因（按「能不能事后补救」排序）")
    L.append("-" * 60)
    rows = priced_findings(findings, dialogs)
    if not rows:
        L.append("  未发现 badcase")
    for r in rows:
        flag = {Severity.BLOCK: "阻断", Severity.WARN: "警告", Severity.INFO: "提示"}[r["severity"]]
        L.append("  [%s] %-8s %2d 条 ｜ 修复方：%s"
                 % (flag, r["label"], r["count"], r["owner"]))
        L.append("        动作：%s" % r["fix"])
        L.append("        涉及：%s" % ", ".join(r["dialogs"][:4])
                 + ("…" if len(r["dialogs"]) > 4 else ""))
    L.append("")

    L.append("二、Agent 编排配置校验（上线前可静态查出）")
    L.append("-" * 60)
    if not problems:
        L.append("  未发现配置问题")
    for p in problems:
        flag = {Severity.BLOCK: "阻断", Severity.WARN: "警告", Severity.INFO: "提示"}[p["severity"]]
        L.append("  [%s] %s / %s" % (flag, p["agent_id"], p["where"]))
        L.append("        %s" % p["problem"])
    L.append("")

    L.append("三、资源与成本")
    L.append("-" * 60)
    for q in quota_block:
        L.append("  %-10s 会话 %5.1f%% / token %5.1f%% → %s"
                 % (q["tenant"], q["sessions_ratio"] * 100,
                    q["tokens_ratio"] * 100, q["state"]))
        L.append("        %s ｜ 预估费用 %.2f" % (q["advice"], q["cost"]))
        for line in q.get("diagnose", []):
            L.append("        · %s" % line)
    L.append("")
    blocks = (sum(1 for f in findings if f.severity == Severity.BLOCK)
              + sum(1 for p in problems if p["severity"] == Severity.BLOCK))
    L.append("结论：阻断 %d 项先修（对话侧 %d / 配置侧 %d），其余按波及对话数排期。"
             % (blocks,
                sum(1 for f in findings if f.severity == Severity.BLOCK),
                sum(1 for p in problems if p["severity"] == Severity.BLOCK)))
    return "\n".join(L)


def to_json(dialogs: List[Dialog], findings: List[Finding],
            problems: List[dict], quota_block: List[dict]) -> str:
    payload = dict(
        headline=headline(dialogs),
        findings=[dict(category=f.category.value, severity=f.severity.value,
                       dialog=f.dialog_tag, evidence=f.evidence, fix=f.fix)
                  for f in findings],
        config_problems=problems,
        quota=quota_block,
    )
    return json.dumps(payload, ensure_ascii=False, indent=2)


def has_blocking(findings: List[Finding], problems: List[dict]) -> bool:
    return (any(f.severity == Severity.BLOCK for f in findings)
            or any(p["severity"] == Severity.BLOCK for p in problems))
