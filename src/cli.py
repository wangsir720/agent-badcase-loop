# -*- coding: utf-8 -*-
"""命令行入口。

一条命令跑完：读对话日志 + 读 Agent 配置 → badcase 归因 → 配置校验 → 成本体检 → 出报告。
有阻断项时退出码 1，可以直接挂在发布流水线或周会前的定时任务上。
"""
import argparse
import json
import os
import sys
from typing import Dict, List

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "src"))

import quota as Q          # noqa: E402
import report as RP        # noqa: E402
import rules as R          # noqa: E402
from model import (AgentConfig, AgentTool, Intent, Severity, TenantQuota,  # noqa: E402
                   Usage, parse_dialog)

DEFAULT_DIALOGS = os.path.join(HERE, "data", "dialogs.json")
DEFAULT_CONFIG = os.path.join(HERE, "data", "agent-config.json")
DEFAULT_OUT = os.path.join(HERE, "output", "report.txt")


def load_dialogs(path: str) -> List:
    """同时支持 JSON 数组与 JSONL：真实环境里两种都常见，不该因为格式不同写两遍分析。"""
    with open(path, encoding="utf-8") as f:
        raw = f.read().strip()
    if raw.startswith("["):
        rows = json.loads(raw)
    else:
        dec = json.JSONDecoder()
        rows, i = [], 0
        while True:
            while i < len(raw) and raw[i] in " \r\n\t":
                i += 1
            if i >= len(raw):
                break
            obj, i = dec.raw_decode(raw, i)
            rows.append(obj)
    return [parse_dialog(r) for r in rows]


def load_config(path: str) -> AgentConfig:
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    cfg = AgentConfig(agent_id=raw["agent_id"], name=raw.get("name", raw["agent_id"]),
                      handoff_threshold=raw.get("handoff_threshold"),
                      fallback=raw.get("fallback"),
                      quota=raw.get("quota", {}))
    for t in raw.get("tools", []):
        cfg.tools[t["name"]] = AgentTool(
            name=t["name"], required=t.get("required", []),
            optional=t.get("optional", []), risky=bool(t.get("risky", False)),
            timeout_ms=int(t.get("timeout_ms", 3000)))
    for i in raw.get("intents", []):
        cfg.intents[i["name"]] = Intent(
            name=i["name"], tools=i.get("tools", []),
            handoff=bool(i.get("handoff", False)),
            clarify=bool(i.get("clarify", False)))
    return cfg


def load_quota(path: str) -> Dict[str, TenantQuota]:
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    out = {}
    for q in raw.get("tenants", []):
        out[q["tenant"]] = TenantQuota(
            tenant=q["tenant"], sessions_limit=int(q["sessions_limit"]),
            tokens_limit=int(q["tokens_limit"]),
            overage_action=q.get("overage_action", "degrade"),
            unit_price=float(q.get("unit_price", 0.0)))
    return out


def aggregate_usage(dialogs) -> Dict[str, Usage]:
    agg: Dict[str, Usage] = {}
    for d in dialogs:
        u = agg.setdefault(d.tenant, Usage(tenant=d.tenant, sessions=0, tokens=0))
        u.sessions += 1
        u.tokens += d.tokens()
    return agg


def quota_block(dialogs, quotas: Dict[str, TenantQuota]) -> List[dict]:
    rows = []
    usage = aggregate_usage(dialogs)
    for tenant, u in usage.items():
        q = quotas.get(tenant)
        if not q:
            continue
        verdict = Q.judge(q, u)
        verdict["cost"] = Q.estimate_cost(q, u)
        verdict["tenant"] = tenant
        rows.append(verdict)
    return rows


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="客服 Agent 上线体检")
    ap.add_argument("--dialogs", default=DEFAULT_DIALOGS)
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--quota", default=None, help="租户配额 JSON，缺省时跳过成本体检")
    ap.add_argument("--out", default=DEFAULT_OUT)
    ap.add_argument("--json", action="store_true", help="输出 JSON 而不是文本报告")
    ap.add_argument("--check-only", action="store_true", help="只返回退出码，不打印报告")
    args = ap.parse_args(argv)

    dialogs = load_dialogs(args.dialogs)
    cfg = load_config(args.config)
    findings = R.analyze_all(dialogs)
    problems = [dict(agent_id=p.agent_id, where=p.where, problem=p.problem,
                     severity=p.severity) for p in __import__("orchestrator").validate(cfg)]

    qb = []
    if args.quota:
        qb = quota_block(dialogs, load_quota(args.quota))

    if not args.check_only:
        text = (RP.to_json(dialogs, findings, problems, qb) if args.json
                else RP.render(dialogs, findings, problems, qb))
        print(text)
        if args.out:
            os.makedirs(os.path.dirname(args.out), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
            print("\n已写入 %s" % args.out, file=sys.stderr)

    return 1 if RP.has_blocking(findings, problems) else 0


if __name__ == "__main__":
    sys.exit(main())
