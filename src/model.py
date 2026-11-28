# -*- coding: utf-8 -*-
"""客服对话与 Agent 配置的数据结构。

为什么单独抽出这一层：
badcase 归因最容易失控的地方，是「判定规则」和「数据字段」搅在一起写，
最后没人说得清某条结论到底用了哪个字段。这里把字段定死，规则只读不改。
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Severity(str, Enum):
    """严重度按「还能不能事后补救」排，不按「看起来严重」排。"""
    BLOCK = "BLOCK"      # 上线/上线后不可补救：答复错、口径冲突、投诉没转人工
    WARN = "WARN"        # 可补救：多轮追问、时延偏高
    INFO = "INFO"        # 仅记录：单次未命中但有兜底


class Category(str, Enum):
    INTENT_MISS = "INTENT_MISS"          # 意图识别错或未识别
    TOOL_FAIL = "TOOL_FAIL"              # 工具调用失败 / 参数缺失
    NO_KNOWLEDGE = "NO_KNOWLEDGE"        # 知识未命中
    POLICY_CONFLICT = "POLICY_CONFLICT"  # 口径冲突：同一问题两个答案
    LOOP = "LOOP"                        # 重复追问、循环
    HANDOFF_LATE = "HANDOFF_LATE"        # 该转人工没转 / 转得太晚
    TONE = "TONE"                        # 语气与情绪升级
    LATENCY = "LATENCY"                  # 单轮时延超阈值


CATEGORY_LABEL = {
    Category.INTENT_MISS: "意图没识别对",
    Category.TOOL_FAIL: "工具没调通",
    Category.NO_KNOWLEDGE: "知识没命中",
    Category.POLICY_CONFLICT: "口径自相矛盾",
    Category.LOOP: "来回追问打转",
    Category.HANDOFF_LATE: "该转人工没转",
    Category.TONE: "语气把用户惹毛",
    Category.LATENCY: "单轮等太久",
}

# 每类问题的默认严重度与修复动作（修复动作是给运营/产品看的，不是给算法看的）
CATEGORY_META = {
    Category.POLICY_CONFLICT: (Severity.BLOCK, "先统一口径再放量，同一问题两个答案比答不出更伤"),
    Category.TOOL_FAIL: (Severity.BLOCK, "补参数校验与失败兜底文案，失败要让用户知道下一步"),
    Category.HANDOFF_LATE: (Severity.BLOCK, "按情绪与意图设转人工阈值，别等用户骂第三轮"),
    Category.INTENT_MISS: (Severity.WARN, "补同义说法进训练集，或加一轮澄清而不是硬猜"),
    Category.NO_KNOWLEDGE: (Severity.WARN, "把缺失的问答补进知识库，并标注生效范围"),
    Category.LOOP: (Severity.WARN, "同一问题第三次出现必须换策略或转人工"),
    Category.TONE: (Severity.WARN, "检查模板话术，避免「无法」「请您自行」这类硬词"),
    Category.LATENCY: (Severity.INFO, "先看是模型慢还是工具慢，别靠加机器糊过去"),
}


@dataclass
class Turn:
    role: str                 # user / agent / tool / system
    text: str = ""
    tool: Optional[str] = None
    tool_ok: Optional[bool] = None
    latency_ms: int = 0
    intent: Optional[str] = None
    confidence: Optional[float] = None
    ts: int = 0


@dataclass
class Dialog:
    dialog_id: str
    tenant: str
    channel: str              # online / phone
    skill: str                # 业务线
    turns: List[Turn] = field(default_factory=list)
    resolved: Optional[bool] = None
    transferred: bool = False
    csat: Optional[int] = None
    tokens_in: int = 0
    tokens_out: int = 0
    wait_ms: int = 0
    synthetic: bool = True    # 样本性质，False 表示真实数据

    # ---- 便捷读取 ----
    def user_turns(self) -> List[Turn]:
        return [t for t in self.turns if t.role == "user"]

    def agent_turns(self) -> List[Turn]:
        return [t for t in self.turns if t.role == "agent"]

    def tool_calls(self) -> List[Turn]:
        return [t for t in self.turns if t.role == "tool"]

    def intents(self) -> List[str]:
        return [t.intent for t in self.turns if t.intent]

    def max_latency(self) -> int:
        return max([t.latency_ms for t in self.turns] or [0])

    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out

    def tag(self) -> str:
        return "%s/%s" % (self.dialog_id, self.skill)


@dataclass
class Finding:
    category: Category
    severity: Severity
    dialog_tag: str
    evidence: str
    fix: str


@dataclass
class AgentTool:
    name: str
    required: List[str] = field(default_factory=list)
    optional: List[str] = field(default_factory=list)
    risky: bool = False       # 高风险工具：退款、改地址、取消订单
    timeout_ms: int = 3000


@dataclass
class Intent:
    name: str
    tools: List[str] = field(default_factory=list)
    handoff: bool = False     # 该意图是否必须有人工兜底
    clarify: bool = False     # 是否支持澄清追问


@dataclass
class AgentConfig:
    agent_id: str
    name: str
    intents: Dict[str, Intent] = field(default_factory=dict)
    tools: Dict[str, AgentTool] = field(default_factory=dict)
    handoff_threshold: Optional[float] = None   # 置信度低于此值转人工
    fallback: Optional[str] = None              # 兜底话术/兜底意图
    quota: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ConfigProblem:
    agent_id: str
    where: str
    problem: str
    severity: Severity


@dataclass
class TenantQuota:
    tenant: str
    sessions_limit: int
    tokens_limit: int
    overage_action: str = "degrade"   # degrade / block / bill
    unit_price: float = 0.0           # 每千 token 计价，仅用于估算


@dataclass
class Usage:
    tenant: str
    sessions: int
    tokens: int


def parse_dialog(raw: Dict[str, Any]) -> Dialog:
    """把一行 JSON 变成 Dialog。字段缺失一律给默认值，不让脏数据炸掉整批分析。"""
    turns = []
    for t in raw.get("turns", []):
        turns.append(Turn(
            role=t.get("role", "user"),
            text=t.get("text", ""),
            tool=t.get("tool"),
            tool_ok=t.get("tool_ok"),
            latency_ms=int(t.get("latency_ms", 0) or 0),
            intent=t.get("intent"),
            confidence=t.get("confidence"),
            ts=int(t.get("ts", 0) or 0),
        ))
    return Dialog(
        dialog_id=str(raw.get("dialog_id", "unknown")),
        tenant=str(raw.get("tenant", "default")),
        channel=str(raw.get("channel", "online")),
        skill=str(raw.get("skill", "general")),
        turns=turns,
        resolved=raw.get("resolved"),
        transferred=bool(raw.get("transferred", False)),
        csat=raw.get("csat"),
        tokens_in=int(raw.get("tokens_in", 0) or 0),
        tokens_out=int(raw.get("tokens_out", 0) or 0),
        wait_ms=int(raw.get("wait_ms", 0) or 0),
        synthetic=bool(raw.get("synthetic", True)),
    )
