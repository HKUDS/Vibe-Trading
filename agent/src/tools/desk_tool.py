"""Start an isolated Desk playbook from the conversation's research request."""

from __future__ import annotations

import json
import re
from typing import Any

from src.agent.tools import BaseTool
from src.projects.session import current
from src.tools.redaction import RESULT_SINK, redact_payload, redact_text
from src.tools.desk_variables import build_variables as _build_variables
from src.tools.desk_variables import merge_variables as _merge_variables

# Preset matching: (preset_name, keyword_patterns, weight_boost). Patterns match user intent (EN + ZH).
_PRESET_KEYWORDS: list[tuple[str, list[str], float]] = [
    (
        "global_allocation_committee",
        [
            r"cross[- ]?market",
            r"global\s+alloc",
            "multi[- ]asset",
            "三市场",
            "全球配置",
            "资产配置",
            "港美.*A股",
            "A股.*加密",
            "加密.*A股",
            "多市场",
        ],
        1.0,
    ),
    (
        "risk_committee",
        [
            r"risk\s+audit",
            "drawdown",
            r"tail\s+risk",
            r"stress\s+test",
            r"\bVaR\b",
            "风控",
            "风险审计",
            "回撤",
            "尾部风险",
            "压力测试",
            "风险评估",
        ],
        1.0,
    ),
    (
        "quant_strategy_desk",
        [
            r"\bquant\b",
            "alpha",
            "factor",
            "backtest",
            "多因子",
            "量化策略",
            "因子",
            "选股",
            "策略.*回测",
        ],
        1.0,
    ),
    (
        "equity_research_team",
        [
            "equity research",
            "stock research",
            "研报",
            "研究报告",
            "行业分析",
            "个股分析",
            "投资分析",
            "macro.*sector",
            "投资机会",
        ],
        0.85,
    ),
    (
        "factor_research_committee",
        [
            r"factor\s+research",
            r"\bIC\b",
            "ICIR",
            "因子委员会",
            "因子研究",
        ],
        0.9,
    ),
    (
        "event_driven_task_force",
        [
            r"M&A",
            "merger",
            "insider",
            r"earnings\s+surprise",
            "事件驱动",
            "并购",
            "财报",
        ],
        0.9,
    ),
    (
        "etf_allocation_desk",
        [
            r"\bETF\b",
            r"index\s+fund",
            "指数基金",
            "ETF配置",
        ],
        0.9,
    ),
    (
        "derivatives_strategy_desk",
        [
            r"\boptions?\b",
            r"\bcall\s+options?\b",
            r"\bput\s+options?\b",
            r"\bGreeks?\b",
            r"implied\s+vol",
            r"\bIV\b",
            "期权",
            "衍生品",
        ],
        0.9,
    ),
    (
        "crypto_research_lab",
        [
            r"\bBTC\b",
            r"\bETH\b",
            r"\bSOL\b",
            r"\b(?:XRP|BNB|ADA|DOGE|AVAX|DOT|LINK|TON|LTC|MATIC)\b",
            "crypto",
            "bitcoin",
            "加密",
            "数字货币",
        ],
        0.95,
    ),
    (
        "credit_research_team",
        [
            r"credit\s+bond",
            "LGFV",
            r"\bYTM\b",
            "利差",
            "信用债",
            "城投",
        ],
        0.9,
    ),
    (
        "convertible_bond_team",
        [
            "convertible",
            "可转债",
            r"\bCB\b",
        ],
        0.9,
    ),
    (
        "fundamental_research_team",
        [
            "fundamental",
            r"deep\s+dive",
            "财务",
            "基本面",
        ],
        0.85,
    ),
    (
        "commodity_research_team",
        [
            "commodity",
            "crude",
            "gold",
            "copper",
            r"iron\s+ore",
            "商品",
            "原油",
            "黄金",
            "铜",
            "铁矿石",
            "白银",
            "天然气",
        ],
        0.9,
    ),
    (
        "fund_selection_panel",
        [
            r"\bFOF\b",
            r"mutual\s+fund",
            "基金筛选",
            "选基",
        ],
        0.85,
    ),
    (
        "social_alpha_team",
        [
            r"social\s+media",
            "twitter",
            "reddit",
            "社媒",
            "舆情",
        ],
        0.85,
    ),
    (
        "geopolitical_war_room",
        [
            "geopolitical",
            r"war\s+risk",
            "sanction",
            "地缘",
            "危机场景",
        ],
        0.9,
    ),
    (
        "pairs_research_lab",
        [
            r"pairs\s+trading",
            "cointegration",
            "配对",
            "统计套利",
        ],
        0.9,
    ),
    (
        "value_investing_committee",
        [
            r"value\s+investing",
            "价值投资",
            r"\bbuffett\b",
            "巴菲特",
            r"\bmunger\b",
            "芒格",
            "段永平",
            "李录",
            "四大师",
            r"four\s+master",
        ],
        0.9,
    ),
    (
        "investment_committee",
        [
            r"investment\s+committee",
            "投资委员会",
            "投委",
            "投资决策",
        ],
        0.85,
    ),
    (
        "macro_strategy_forum",
        [
            r"\bFed\b",
            r"\bCPI\b",
            r"\bPMI\b",
            "macro",
            "货币政策",
            "宏观",
        ],
        0.9,
    ),
    (
        "statistical_arbitrage_desk",
        [
            r"statistical\s+arbitrage",
            r"stat\s+arb",
            "统计套利",
        ],
        0.9,
    ),
    (
        "sentiment_intelligence_team",
        [
            "sentiment",
            r"fear\s+and\s+greed",
            "情绪",
            "恐慌",
        ],
        0.85,
    ),
    (
        "technical_analysis_panel",
        [
            r"technical\s+analysis",
            r"\bRSI\b",
            r"\bMACD\b",
            "技术分析",
            "K线",
        ],
        0.85,
    ),
    (
        "sector_rotation_team",
        [
            r"sector\s+rotation",
            "板块轮动",
            "行业轮动",
        ],
        0.85,
    ),
    (
        "portfolio_review_board",
        [
            r"portfolio\s+review",
            "组合复盘",
            "业绩归因",
        ],
        0.85,
    ),
    (
        "ml_quant_lab",
        [
            r"\bML\b",
            r"machine\s+learning",
            "LSTM",
            "XGBoost",
            "机器学习",
            "深度学习",
        ],
        0.9,
    ),
]

def _match_preset(prompt: str) -> str:
    """Match user prompt to best preset using keyword scoring.

    Args:
        prompt: User's natural language prompt.

    Returns:
        Best matching preset name.
    """
    normalized_prompt = re.sub(r"[\s-]+", "_", prompt.strip().lower())
    for preset_name, _, _ in _PRESET_KEYWORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(preset_name)}(?![a-z0-9])", normalized_prompt):
            return preset_name

    scores: dict[str, float] = {}
    for preset_name, keywords, boost in _PRESET_KEYWORDS:
        score = 0.0
        for kw in keywords:
            if re.search(kw, prompt, re.IGNORECASE):
                score += boost
        scores[preset_name] = score

    best = max(scores, key=scores.get)  # type: ignore[arg-type]
    if scores[best] > 0:
        return best

    return "equity_research_team"


_PRESET_NAMES = {preset_name for preset_name, _, _ in _PRESET_KEYWORDS}
_CONTINUATION_PATTERNS = (
    r"^\s*continue\b",
    r"^\s*resume\b",
    r"^\s*finish\b",
    r"\bcontinue\s+(?:and\s+)?finish\b",
    r"\bcontinue\s+from\b",
    r"\bfinish\s+(?:the\s+)?report\b",
    r"\bcomplete\s+(?:the\s+)?report\b",
    r"\bpick\s+up\s+from\b",
    r"^\s*继续",
    r"^\s*接着",
)


def _normalize_preset_name(value: str) -> str | None:
    """Normalize an explicit preset name and validate it resolves to a preset.

    Names in the static routing table are accepted as before. Names outside it
    are accepted only when they resolve to an actual preset file — which lets
    explicitly named user presets (``~/.vibe-trading/swarm/presets/``) run
    through this tool. Keyword ROUTING stays limited to the curated table: a
    user preset is reachable only by naming it, never by keyword match.
    """
    normalized = re.sub(r"[\s-]+", "_", value.strip().lower())
    if normalized in _PRESET_NAMES:
        return normalized
    from src.desk.presets import resolve_preset_path

    try:
        if resolve_preset_path(normalized) is not None:
            return normalized
    except ValueError:
        return None
    return None


def _has_preset_signal(prompt: str) -> bool:
    """Return whether prompt contains an explicit preset name or routing keyword."""
    normalized_prompt = re.sub(r"[\s-]+", "_", prompt.strip().lower())
    for preset_name, _, _ in _PRESET_KEYWORDS:
        if re.search(rf"(?<![a-z0-9]){re.escape(preset_name)}(?![a-z0-9])", normalized_prompt):
            return True
    for _, keywords, _ in _PRESET_KEYWORDS:
        for kw in keywords:
            if re.search(kw, prompt, re.IGNORECASE):
                return True
    return False


def _looks_like_continuation_prompt(prompt: str) -> bool:
    """Detect prompts that refer to prior work instead of a fresh Desk task."""
    return any(re.search(pattern, prompt, re.IGNORECASE) for pattern in _CONTINUATION_PATTERNS)


def _resolve_preset(prompt: str, explicit_preset: str | None = None) -> tuple[str | None, str | None]:
    """Resolve the preset to run, returning an error string when ambiguous."""
    if explicit_preset:
        preset = _normalize_preset_name(explicit_preset)
        if preset is None:
            available = ", ".join(sorted(_PRESET_NAMES))
            return None, (
                f"Unknown preset_name '{explicit_preset}'. Available presets: {available}. "
                "Use user/<id> for a saved Desk definition."
            )
        return preset, None

    if _looks_like_continuation_prompt(prompt) and not _has_preset_signal(prompt):
        return (
            None,
            "Ambiguous continuation request. Reuse the previous Desk result, "
            "or call run_desk with preset_name and the original full request. "
            "Refusing to auto-route this continuation to equity_research_team.",
        )

    return _match_preset(prompt), None


def start_desk_from_request(
    prompt: str = "",
    *,
    preset_name: str | None = None,
    variables: dict[str, str] | None = None,
    language: str | None = None,
    origin_session: str | None = None,
    user_authored: bool = True,
    identity_snapshot: dict[str, Any] | None = None,
) -> dict:
    """Compile a Desk authoring document and launch it in the current process.

    Args:
        prompt: Research request used for routing and extracting inputs.
        preset_name: Explicit preset name or namespaced definition ID.
        variables: Values that override inferred definition inputs.
        language: Report locale, inferred from the prompt when omitted.
        origin_session: Trusted hosting conversation ID, never a tool argument.
        user_authored: Whether the caller supplies direct user input that can seed identity.
        identity_snapshot: Trusted current-turn ledger export supplied by the host.

    Returns:
        A launch acknowledgment with the durable run ID and panel URL, or an error.
    """
    from src.desk.definitions import list_definition_ids
    from src.desk.entry import DeskVariableError, launch_desk

    try:
        if not isinstance(prompt, str) or (preset_name is not None and not isinstance(preset_name, str)):
            raise ValueError("Desk prompt and preset must be strings")
        if not prompt.strip() and not preset_name:
            raise ValueError("Provide a research request or Desk definition")
        if preset_name and "/" in preset_name:
            definition_id = preset_name.strip()
        else:
            requested = re.sub(r"[\s-]+", "_", preset_name.strip().lower()) if preset_name else None
            saved_id = f"user/{requested}"
            if requested and saved_id in list_definition_ids():
                definition_id = saved_id
            else:
                preset, error = _resolve_preset(prompt, preset_name)
                if error:
                    raise ValueError(error)
                definition_id = f"builtin/{preset}"

        values, error = _merge_variables({}, variables)
        if error:
            raise ValueError(error)
        extracted = _build_variables(definition_id.rsplit("/", 1)[-1], prompt) if prompt.strip() else {}
        run_id, playbook = launch_desk(
            definition_id, values, inferred=extracted, prompt=prompt, user_authored=user_authored,
            language=language or ("zh-CN" if re.search(r"[\u3400-\u9fff]", prompt) else "en"),
            session_id=origin_session, identity_snapshot=identity_snapshot,
        )
    except DeskVariableError as exc:
        label = "Undeclared Desk inputs" if exc.code == "desk_undeclared_user_vars" else "Missing Desk inputs"
        return {"status": "error", "error": redact_text(f"{label}: {', '.join(exc.fields)}")}
    except (OSError, ValueError) as exc:
        return {"status": "error", "error": redact_text(exc)}

    return redact_payload({
        "status": "pending", "kind": "desk", "implementation": "lead", "run_id": run_id,
        "preset": playbook.definition_id, "display_name": playbook.title, "revision": playbook.revision,
        "panel_url": f"/desk/runs/{run_id}",
    }, sink=RESULT_SINK)


class DeskTool(BaseTool):
    """Session and policy bindings shared by the Desk tools."""

    name = ""
    description = (
        "Start a background Desk research team from the original natural-language request. "
        "Returns its run ID and Desk link immediately. Use desk_runs for results and cancellation."
    )
    parameters = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "description": "Original research request in natural language."},
            "preset_name": {"type": "string", "description": "Optional preset name or builtin/<id> or user/<id>."},
            "variables": {
                "type": "object",
                "description": "Explicit definition inputs that override values extracted from the request.",
                "additionalProperties": {"type": "string"},
            },
            "language": {"type": "string", "description": "Optional report locale, e.g. zh-CN."},
        },
        "required": ["prompt"],
    }
    is_readonly = False
    repeatable = True

    def __init__(self, *, policy=None, session_id: str | None = None) -> None:
        """Bind the host session and the permissions used to compose workflows."""
        self._session_id = session_id
        self._policy = policy

    def origin_session(self) -> str | None:
        """Resolve the active turn or host's session binding.

        Returns:
            The originating session ID, if present.
        """
        project = current()
        return project.session_id if project is not None else self._session_id

    def execute(self, **kwargs: Any) -> str:
        """Start background research using the current session binding.

        Args:
            **kwargs: The research request and definition inputs from the tool schema.

        Returns:
            JSON acknowledgment containing the run ID and panel link.
        """
        if kwargs.get("resume_run_id"):
            return json.dumps({"status": "error", "error": "Use desk_runs with action=resume and the saved run ID."})
        project = current()
        return json.dumps(start_desk_from_request(
            kwargs.get("prompt", ""), preset_name=kwargs.get("preset_name"),
            variables=kwargs.get("variables"), language=kwargs.get("language"), origin_session=self.origin_session(),
            user_authored=False, identity_snapshot=project.identity_snapshot if project is not None else None,
        ), ensure_ascii=False)


class RunDeskTool(DeskTool):
    """Expose the Desk launcher under its current name."""

    name = "run_desk"
    catalog_summary = "Choose personas, compose an editable Desk workflow or launch background team research."
    description = (
        "Use roles to list personas, modes, lenses and the configured public model ID. "
        "Use that exact ID for execution.model_name or omit it to inherit configuration. "
        "For a custom team, use roles then compose with the original request. "
        "Compose saves an editable workflow without running it. Share the editor_url and stop for design-only requests. "
        "Provide a proposal to choose the team yourself or omit it for automatic planning. "
        "Run the saved preset_name for research. Return the run ID and panel link. Use desk_runs for results. "
        "Execution is asynchronous: a running status is a snapshot, not a wait operation. "
        "Do not spend repeated turns polling an unchanged run; report pending work and use its "
        "completion notification or the user's later continuation before reading the final result."
        " For a source-controlled document comparison, resolve the official source URLs once with the "
        "appropriate source tools before composing the arms. Pass their exact returned URLs to every arm; "
        "do not invent a PDF link or substitute another reporting period. Inspect role reader capabilities "
        "and preserve unavailable originals as gaps. "
        "For a user's own real research question, compose task-specific workflows from that request; "
        "no past session is needed. The separate desk-comparison/v1 evaluator accepts only its fixed "
        "catalog tasks, so never relabel an arbitrary real question as one of those tasks. "
        "Seat execution limits apply per seat; they are not a common whole-team budget."
    )
    parameters = {
        **DeskTool.parameters,
        "properties": {
            **DeskTool.parameters["properties"],
            "action": {"type": "string", "enum": ["roles", "compose", "run"], "description": "Defaults to run."},
            "proposal": {
                "type": "object",
                "description": (
                    "For compose only. Supply title, seats, sections (heading strings), optional decision heading. "
                    "deliver_by names the author. synthesis_only skips that terminal seat's research. "
                    "supplied_only uses task facts without external tools. adaptive enables invitations, peer "
                    "consultation and rewiring (default true). locked contains protected seat IDs. "
                    "Each seat has unique id, role (catalog key), optional mode, after (earlier seat IDs, "
                    "omit for parallel), required (boolean), lenses (names), opponent (parallel role ID), "
                    "rounds (1 blind or 2 rebuttal for a pair or bull_bear_debate), "
                    "execution (model_name, max_iterations, timeout_seconds, max_retries) and "
                    "handoffs (list of source seat in after, path, copy_to, execution boolean for receipt)."
                ),
            },
        },
        "required": [],
    }

    def execute(self, **kwargs: Any) -> str:
        """Inspect, compose or run a Desk.

        Args:
            **kwargs: Action, task, optional proposal or existing definition inputs.

        Returns:
            JSON catalog, editable workflow receipt, launch acknowledgment or error.
        """
        action = kwargs.get("action", "run")
        if action == "run" and "proposal" not in kwargs:
            return super().execute(**kwargs)
        from src.desk.compose import _SELECTION, _catalog, _library, compose_desk

        if action == "roles":
            from src.config.accessor import get_env_config

            config = get_env_config()
            configured = config.llm
            tuning = config.agent_tuning
            return json.dumps({
                **_catalog(_library()),
                "configured_execution": {
                    "provider": configured.langchain_provider,
                    "model_name": configured.langchain_model_name,
                },
                "model_instructions": "execution.model_name is an exact provider model ID, not a display name. "
                                      "Omit it to inherit this configured model. No endpoint permission is "
                                      "verified by this local configuration read.",
                "comparison_scope": {
                    "real_questions": "Compose workflows from the user's current question and retain their raw run receipts; no past session is required.",
                    "fixed_evaluator": "desk-comparison/v1 accepts only its fixed catalog tasks. Do not substitute a real question or invent a score.",
                    "worker_timeout_cap_seconds": tuning.subagent_timeout if tuning.subagent_timeout > 0 else None,
                    "worker_default_iterations": tuning.subagent_max_iter,
                    "execution_limits": (
                        "A seat may override its default iterations. A worker gets the minimum of its "
                        "requested timeout, positive host cap, allocation and remaining run deadline. "
                        "A saved request is not an effective timeout. Report the separate shared token ceiling "
                        "from the run receipt, not a sum of seat limits."
                    ),
                },
                "instructions": (
                    "Each key in roles is a role, its list contains modes. Use only listed lens names. "
                    "Omit rounds except on debates and pairs. Choose your own seats and dependencies. "
                    + _SELECTION
                ),
                "example_seat": {"id": "risk", "role": "portfolio_risk", "mode": "drawdown"},
            }, ensure_ascii=False)
        if action != "compose" or any(kwargs.get(key) for key in ("preset_name", "variables", "resume_run_id")):
            return json.dumps({"status": "error", "error": "Use compose for a new team or run for a saved one."})
        try:
            result = compose_desk(kwargs.get("prompt", ""), proposal=kwargs.get("proposal"), policy=self._policy)
        except OSError:
            return json.dumps({"status": "error", "error": "Could not save Desk workflow. Check Desk storage."})
        except ValueError as exc:
            return json.dumps({"status": "error", "error": redact_text(exc)})
        document = result.pop("definition")
        usage = result.pop("usage")
        if usage is not None:
            result["token_usage"] = {key.removesuffix("_tokens"): value for key, value in usage.items()}
        return json.dumps(redact_payload({
            "status": "saved", "preset_name": document["definition_id"], "revision": document["revision"],
            "display_name": document["display_name"], "nodes": document["nodes"], "edges": document["edges"],
            "playbook": document["playbook"], **result,
        }, sink=RESULT_SINK), ensure_ascii=False)
