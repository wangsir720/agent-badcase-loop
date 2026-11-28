# -*- coding: utf-8 -*-
"""判定规则测试：每条规则都要有「命中」和「不该命中」两类用例。

只测命中是自欺——一个永远返回 True 的规则也能全绿。
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "src"))

import rules  # noqa: E402
from model import Category, Dialog, Severity, Turn, parse_dialog  # noqa: E402


def dlg(turns, resolved=True, transferred=False, csat=5, did="T1", skill="售后"):
    return Dialog(dialog_id=did, tenant="t", channel="online", skill=skill,
                  turns=turns, resolved=resolved, transferred=transferred, csat=csat)


def u(text, intent=None, conf=None):
    return Turn(role="user", text=text, intent=intent, confidence=conf)


def a(text, latency=800):
    return Turn(role="agent", text=text, latency_ms=latency)


def tool(name, ok, latency=500):
    return Turn(role="tool", text="call " + name, tool=name, tool_ok=ok, latency_ms=latency)


class TestToolFail(unittest.TestCase):
    def test_hit(self):
        f = rules.check_tool_fail(dlg([u("查单"), tool("logi_trace", False), a("已查到")]))
        self.assertEqual([x.category for x in f], [Category.TOOL_FAIL])
        self.assertIs(f[0].severity, Severity.BLOCK)

    def test_ok_call_not_flagged(self):
        self.assertEqual(rules.check_tool_fail(dlg([u("查单"), tool("order_query", True)])), [])

    def test_no_tool_at_all(self):
        self.assertEqual(rules.check_tool_fail(dlg([u("在吗"), a("在的")])), [])


class TestIntentMiss(unittest.TestCase):
    def test_low_confidence(self):
        f = rules.check_intent_miss(dlg([u("那个能连几个", "product_spec", 0.41)]))
        self.assertEqual(len(f), 1)

    def test_high_confidence_clean(self):
        self.assertEqual(rules.check_intent_miss(dlg([u("退款多久", "refund", 0.93)])), [])

    def test_missing_confidence_is_not_guessed(self):
        self.assertEqual(rules.check_intent_miss(dlg([u("随便问问", "faq", None)])), [])


class TestLoop(unittest.TestCase):
    def test_three_times_kicks_in(self):
        d = dlg([u("改地址"), u("改地址"), u("改地址")])
        self.assertEqual(len(rules.check_loop(d)), 1)

    def test_two_times_not_enough(self):
        self.assertEqual(rules.check_loop(dlg([u("改地址"), u("改地址")])), [])

    def test_different_questions_clean(self):
        self.assertEqual(rules.check_loop(dlg([u("改地址"), u("改电话")])), [])


class TestHandoff(unittest.TestCase):
    def test_unresolved_without_handoff(self):
        f = rules.check_handoff_late(dlg([u("连不上"), a("请重启")], resolved=False))
        self.assertEqual(len(f), 1)

    def test_angry_user_still_no_handoff(self):
        f = rules.check_handoff_late(dlg([u("我要投诉"), a("请描述问题")], resolved=None))
        self.assertEqual(len(f), 1)

    def test_transferred_is_fine(self):
        self.assertEqual(
            rules.check_handoff_late(dlg([u("连不上")], resolved=False, transferred=True)), [])

    def test_resolved_no_handoff(self):
        self.assertEqual(rules.check_handoff_late(dlg([u("保修几年"), a("一年")])), [])


class TestPolicyConflict(unittest.TestCase):
    def test_same_unit_two_numbers(self):
        d = dlg([u("几天到账"), a("7 个工作日内退回"), u("客服说 15 天"), a("以 15 个工作日为准")])
        f = rules.check_policy_conflict(d)
        self.assertEqual(len(f), 1)
        self.assertIs(f[0].severity, Severity.BLOCK)

    def test_different_units_do_not_conflict(self):
        d = dlg([u("多少钱"), a("299 元，3 天到")])
        self.assertEqual(rules.check_policy_conflict(d), [])

    def test_single_number_clean(self):
        self.assertEqual(rules.check_policy_conflict(dlg([a("7 个工作日")])), [])


class TestKnowledgeAndTone(unittest.TestCase):
    def test_no_knowledge(self):
        self.assertEqual(len(rules.check_no_knowledge(dlg([a("这个我不太清楚")]))), 1)

    def test_cold_wording(self):
        self.assertEqual(len(rules.check_tone(dlg([a("不符合规定，无法为您办理")]))), 1)

    def test_normal_wording_clean(self):
        self.assertEqual(rules.check_tone(dlg([a("已为您登记，两点前回复")])), [])


class TestLatency(unittest.TestCase):
    def test_slow_turn(self):
        f = rules.check_latency(dlg([a("处理中", latency=9200)]))
        self.assertEqual(f[0].category, Category.LATENCY)
        self.assertIs(f[0].severity, Severity.INFO)

    def test_fast_turn_clean(self):
        self.assertEqual(rules.check_latency(dlg([a("好的", latency=600)])), [])


class TestSummarize(unittest.TestCase):
    def test_block_first(self):
        findings = rules.analyze_all([
            dlg([u("改地址")] * 3, did="L1"),
            dlg([u("几天"), a("7 个工作日"), u("客服说 15 天"), a("15 个工作日")], did="P1"),
        ])
        rows = rules.summarize(findings)
        self.assertEqual(rows[0]["severity"], Severity.BLOCK)
        self.assertEqual(rows[0]["category"], Category.POLICY_CONFLICT)

    def test_labels_present(self):
        rows = rules.summarize(rules.analyze_all([dlg([a("这个我不太清楚")])]))
        self.assertTrue(rows and rows[0]["label"])


class TestRealSample(unittest.TestCase):
    """真实样本必须能跑通，且四类阻断都能被找出来。"""

    def test_sample_file(self):
        import json
        path = os.path.join(HERE, "data", "dialogs.json")
        with open(path, encoding="utf-8") as f:/n            rows = json.load(f)
        dialogs = [parse_dialog(r) for r in rows]
        self.assertEqual(len(dialogs), 14)
        cats = {f.category for f in rules.analyze_all(dialogs)}
        for expected in (Category.POLICY_CONFLICT, Category.TOOL_FAIL,
                         Category.HANDOFF_LATE, Category.LOOP):
            self.assertIn(expected, cats)


if __name__ == "__main__":
    unittest.main()
