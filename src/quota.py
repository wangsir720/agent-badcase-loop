# -*- coding: utf-8 -*-
"""资源管控：客服 Agent 的成本不是「一句话多少钱」，而是「一次会话可能烧多少」。

做这块的原因：to B 客服 Agent 上线后最常见的一封客诉邮件是
「为什么这个月账单翻了三倍」。翻开日志通常是三个原因：
重复建会话、超长上下文原样复读、工具失败后无限重试。
"""
from typing import Dict, List, Tuple

from model import TenantQuota, Usage

# 一次会话的 token 上限参考位：超过就该怀疑上下文没做裁剪
SESSION_TOKEN_WARN = 20000
# 工具失败重试超过 2 次，基本可以判定是配置或依赖问题，不是偶发
RETRY_WARN = 2


def usage_ratio(q: TenantQuota, u: Usage) -> Tuple[float, float]:
    s = u.sessions / q.sessions_limit if q.sessions_limit else 0.0
    t = u.tokens / q.tokens_limit if q.tokens_limit else 0.0
    return s, t


def judge(q: TenantQuota, u: Usage) -> Dict[str, object]:
    s, t = usage_ratio(q, u)
    worst = max(s, t)
    if worst >= 1.0:
        state = "OVER"
    elif worst >= 0.8:
        state = "NEAR"
    else:
        state = "OK"
    # 超限动作决定用户体验：给钱继续（bill）最不容易掉客户，但账单会炸
    if state == "OVER":
        if q.overage_action == "degrade":
            advice = "已超限：降到小模型并缩短上下文，回复质量会掉但仍可用"
        elif q.overage_action == "block":
            advice = "已超限：直接拒答，最容易掉客户，只适合内部工具"
        else:
            advice = "已超限：继续按量计费，需提前和客户对齐预算，否则月底扯皮"
    elif state == "NEAR":
        advice = "接近上限：提前通知客户或预置降级开关"
    else:
        advice = "正常"
    return dict(state=state, sessions_ratio=s, tokens_ratio=t,
                overage_action=q.overage_action, advice=advice)


def estimate_cost(q: TenantQuota, u: Usage) -> float:
    """按千 token 单价估算，只用于量级判断，不作为对客报价。"""
    return round(u.tokens / 1000.0 * q.unit_price, 2)


def diagnose(rows: List[dict]) -> List[str]:
    """从会话级用量里挑出结构性浪费，返回给人看的结论。"""
    out = []
    heavy = [r for r in rows if r.get("tokens", 0) > SESSION_TOKEN_WARN]
    if heavy:
        out.append("%d 个会话 token 超过 %d，先看是不是把历史对话原样复读"
                   % (len(heavy), SESSION_TOKEN_WARN))

    dup = {}
    for r in rows:
        key = (r.get("tenant"), r.get("user_key") or r.get("dialog_id"))
        dup[key] = dup.get(key, 0) + 1
    repeated = [k for k, v in dup.items() if v > 1]
    if repeated:
        out.append("%d 个用户在同一租户下重复建会话，会话合并不做，账单会翻倍" % len(repeated))

    retry = [r for r in rows if r.get("tool_retry", 0) > RETRY_WARN]
    if retry:
        out.append("%d 个会话出现工具重试超过 %d 次，先查依赖和超时配置，不是加机器"
                   % (len(retry), RETRY_WARN))
    return out
