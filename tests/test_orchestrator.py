# -*- coding: utf-8 -*-
"""编排校验 / 配额 / 报告三块测试。

编排校验的价值全在「能不能在配置阶段就把线上事故堵住」，
所以每个用例都按「配错了→必须报阻断、配对了→不许误报」来写。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "src"))

import orchestrator as O  # noqa: E402
import quota as Q  # noqa: E402
import report as RP  # noqa: E402
from model import (AgentConfig, AgentTool, Dialog, Intent, Severity,  # noqa: E402
                   TenantQuota, Turn, Usage)


def cfg(**kw):
    c = AgentConfig(agent_id="a1", name="测试 Agent")
    c.tools = {
        "order_query": AgentTool("order_query", required=["order_id"]),
        "refund_create": AgentTool("refund_create", required=["order_id", "amount"], risky=True),
    }
    c.intents = {
        "order_status": Intent("order_status", tools=["order_query"], clarify=True),
        "refund": Intent("refund", tools=["refund_create"], handoff=True),
    }
    c.handoff_threshold = 0.5
    c.fallback = "fallback_intent"
    for k, v in kw.items():
        setattr(c, k, v)
    return c


class TestToolExists(unittest.TestCase):
    def test_ghost_tool_blocks(self):
        c = cfg()
        c.intents["faq"] = Intent("faq", tools=["kb_search"])
        problems = O.check_tool_exists(c)
        self.assertEqual(len(problems), 1)
        self.assertIs(problems[0].severity, Severity.BLOCK)

    def test_all_tools_declared(self):
        self.assertEqual(O.check_tool_exists(cfg()), [])


class TestHandoffRules(unittest.TestCase):
    def test_risky_tool_without_handoff(self):
        c = cfg()
        c.intents["refund"] = Intent("refund", tools=["refund_create"], handoff=False)
        problems = O.check_handoff(c)
        self.assertTrue(any("高风险工具" in p.problem for p in problems))

    def test_handoff_without_threshold(self):
        c = cfg(handoff_threshold=None)
        problems = O.check_handoff(c)
        self.assertTrue(any("没设置信度阈值" in p.problem for p in problems))

    def test_proper_config_clean(self):
        self.assertEqual(O.check_handoff(cfg()), [])


class TestFallback(unittest.TestCase):
    def test_missing_fallback_lists_intents(self):
        c = cfg(fallback="")
        problems = O.check_fallback(c)
        self.assertEqual(len(problems), 1)
        self.assertIn("order_status", problems[0].problem)

    def test_fallback_present(self):
        self.assertEqual(O.check_fallback(cfg()), [])


class TestSlots(unittest.TestCase):
    def test_two_required_without_clarify(self):
        c = cfg()
        c.intents["refund"] = Intent("refund", tools=["refund_create"],
                                     handoff=False, clarify=False)
        problems = O.check_slots(c)
        self.assertEqual(len(problems), 1)
        self.assertIs(problems[0].severity, Severity.WARN)

    def test_clarify_solves_it(self):
        c = cfg()
        c.intents["refund"] = Intent("refund", tools=["refund_create"],
                                     handoff=False, clarify=True)
        self.assertEqual(O.check_slots(c), [])


class TestTimeout(unittest.TestCase):
    def test_slow_tool_warns(self):
        c = cfg()
        c.tools["refund_create"].timeout_ms = 9000
        self.assertEqual(len(O.check_timeout(c)), 1)

    def test_normal_timeout_clean(self):
        self.assertEqual(O.check_timeout(cfg()), [])


class TestQuotaConfig(unittest.TestCase):
    def test_illegal_action_blocks(self):
        c = cfg(quota={"overage_action": "shutdown"})
        self.assertIs(O.check_quota(c)[0].severity, Severity.BLOCK)

    def test_degrade_without_target_warns(self):
        c = cfg(quota={"overage_action": "degrade"})
        self.assertIs(O.check_quota(c)[0].severity, Severity.WARN)

    def test_degrade_with_target_clean(self):
        c = cfg(quota={"overage_action": "degrade", "degrade_to": "small-model"})
        self.assertEqual(O.check_quota(c), [])


class TestValidateOrder(unittest.TestCase):
    def test_blocks_come_first(self):
        c = cfg(fallback="")
        c.quota = {"overage_action": "shutdown"}
        problems = O.validate(c)
        self.assertIs(problems[0].severity, Severity.BLOCK)


class TestQuotaMath(unittest.TestCase):
    def q(self, **kw):
        base = dict(tenant="t", sessions_limit=100, tokens_limit=10000,
                    overage_action="degrade", unit_price=0.01)
        base.update(kw)
        return TenantQuota(**base)

    def test_ok_state(self):
        self.assertEqual(Q.judge(self.q(), Usage("t", 10, 1000))["state"], "OK")

    def test_near_state(self):
        self.assertEqual(Q.judge(self.q(), Usage("t", 85, 1000))["state"], "NEAR")

    def test_over_state_and_advice(self):
        v = Q.judge(self.q(), Usage("t", 120, 1000))
        self.assertEqual(v["state"], "OVER")
        self.assertIn("降", v["advice"])

    def test_cost_estimate(self):
        self.assertAlmostEqual(Q.estimate_cost(self.q(), Usage("t", 1, 50000)), 0.5)

    def test_zero_limit_does_not_crash(self):
        v = Q.judge(self.q(sessions_limit=0), Usage("t", 1, 10))
        self.assertEqual(v["sessions_ratio"], 0.0)


class TestQuotaDiagnose(unittest.TestCase):
    def test_heavy_session(self):
        lines = Q.diagnose([{"tenant": "t", "tokens": 30000}])
        self.assertTrue(any("原样复读" in l for l in lines))

    def test_repeated_sessions(self):
        lines = Q.diagnose([{"tenant": "t", "user_key": "u1"}, {"tenant": "t", "user_key": "u1"}])
        self.assertTrue(any("重复建会话" in l for l in lines))

    def test_retry_storm(self):
        lines = Q.diagnose([{"tenant": "t", "tool_retry": 3}])
        self.assertTrue(any("重试" in l for l in lines))

    def test_clean_rows(self):
        self.assertEqual(Q.diagnose([{"tenant": "t", "tokens": 100}]), [])


class TestReport(unittest.TestCase):
    def dialogs(self):
        mk = lambda i, res, tr: Dialog(dialog_id="D%d" % i, tenant="t", channel="online",
                                       skill="售后", turns=[Turn(role="user", text="退款多久")],
                                       resolved=res, transferred=tr, csat=4 if res else 2)
        return [mk(1, True, False), mk(2, False, False), mk(3, True, True), mk(4, False, False)]

    def test_headline_rates(self):
        h = RP.headline(self.dialogs())
        self.assertEqual(h["total"], 4)
        self.assertAlmostEqual(h["resolved"], 0.5)
        self.assertAlmostEqual(h["transfer"], 0.25)

    def test_headline_empty(self):
        self.assertEqual(RP.headline([])["total"], 0)

    def test_render_contains_three_sections(self):
        ds = self.dialogs()
        findings = [f for d in ds for f in __import__("rules").analyze(d)]
        text = RP.render(ds, findings, [], [])
        for key in ("badcase 归因", "配置校验", "资源与成本"):
            self.assertIn(key, text)

    def test_to_json_roundtrip(self):
        import json
        ds = self.dialogs()
        payload = json.loads(RP.to_json(ds, [], [], []))
        self.assertEqual(payload["headline"]["total"], 4)

    def test_has_blocking(self):
        ds = self.dialogs()
        findings = [f for d in ds for f in __import__("rules").analyze(d)]
        self.assertTrue(RP.has_blocking(findings, []))
        self.assertFalse(RP.has_blocking([], []))


if __name__ == "__main__":
    unittest.main()
