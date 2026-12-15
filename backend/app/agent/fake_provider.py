"""Детерминированный тестовый HTTP-провайдер LLM для E2E и проверки повторов.

Модуль предназначен **только для тестов и E2E-стенда** (контракт §14):

- Не включается автоматически в production-конфигурацию и не требует API-ключа.
- Отвечает по OpenAI ``/v1/chat/completions`` детерминированно по смыслу запроса
  (без расходуемой очереди ответов), поэтому транспортные повторы, обрывы и
  повторная доставка задач не сбивают и не исчерпывают сценарий E2E.
- Умеет инжектировать управляемые задержки, 429/500/503, таймауты, битый JSON
  и отказ режима рассуждений (400), а также запускается как ASGI HTTP-сервер.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.agent.citations import MIN_QUOTE_LENGTH, MIN_QUOTE_WORDS, normalize
from app.agent.llm import LLMSettings, OpenAILLMClient

FakeProviderMode = Literal["supported", "always_on", "unsupported", "unknown"]
FakeStage = Literal["probe", "build", "audit", "explain", "fix_proposal", "intent_review"]

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass(frozen=True, slots=True)
class FaultRule:
    """Правило инжекции сбоя или задержки для конкретной стадии и номера вызова."""

    stage: FakeStage
    on_call: int | None = None
    delay_seconds: float = 0.0
    http_status: int | None = None
    error_message: str = "injected fault"
    timeout: bool = False
    connect_error: bool = False
    malformed_json: bool = False
    invalid_schema: bool = False
    reasoning_rejected: bool = False


@dataclass(frozen=True, slots=True)
class ScenarioOverride:
    """Пользовательский детерминированный сценарий для конкретного текста требования."""

    keyword: str
    model_document: dict[str, Any]
    audit_report: dict[str, Any] | None = None
    explanation: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    """Зафиксированный HTTP-запрос к провайдеру без секретных заголовков."""

    stage: FakeStage
    call_index: int
    model: str
    body: dict[str, Any]


@dataclass(slots=True)
class DeterministicFakeProvider:
    """Управляемый OpenAI-совместимый провайдер, устойчивый к транспортным повторам."""

    mode: FakeProviderMode = "supported"
    reject_disable_when_always_on: bool = True
    reject_first_audit: bool = False
    faults: list[FaultRule] = field(default_factory=list)
    scenarios: list[ScenarioOverride] = field(default_factory=list)
    requests: list[RecordedRequest] = field(default_factory=list)
    _stage_counts: dict[FakeStage, int] = field(default_factory=lambda: defaultdict(int))

    def reset_counters(self) -> None:
        """Сбросить журнал запросов и счётчики вызовов по стадиям."""
        self.requests.clear()
        self._stage_counts.clear()

    def add_fault(self, rule: FaultRule) -> None:
        """Добавить правило инжекции сбоя или задержки."""
        self.faults.append(rule)

    def register_scenario(self, scenario: ScenarioOverride) -> None:
        """Зарегистрировать детерминированный сценарий по ключевой фразе в ТЗ."""
        self.scenarios.append(scenario)

    def transport(self) -> httpx.MockTransport:
        """Создать ``httpx.MockTransport`` для модульных и интеграционных тестов."""
        return httpx.MockTransport(self.handle_httpx)

    def http_client(self, *, timeout_seconds: float = 10.0) -> httpx.AsyncClient:
        """Создать ``httpx.AsyncClient``, направленный в этот провайдер."""
        return httpx.AsyncClient(transport=self.transport(), timeout=timeout_seconds)

    def llm_client(
        self,
        *,
        settings: LLMSettings | None = None,
        timeout_seconds: float = 10.0,
    ) -> OpenAILLMClient:
        """Создать ``OpenAILLMClient`` поверх детерминированного транспорта."""
        cfg = settings or LLMSettings(
            base_url="https://fake-llm.local/v1",
            api_key="fake-e2e-key",
            model="fake-analyst-1",
            timeout_seconds=timeout_seconds,
            max_attempts=3,
            transport_retries=2,
            transport_backoff_seconds=0.0,
        )
        return OpenAILLMClient(cfg, http_client=self.http_client(timeout_seconds=timeout_seconds))

    async def handle_httpx(self, request: httpx.Request) -> httpx.Response:
        """Обработать запрос ``httpx.AsyncClient`` (включая инжекцию сетевых ошибок)."""
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"status": "ok", "provider": "fake"})

        body = json.loads(request.content or b"{}")
        stage = classify_request(body)
        self._stage_counts[stage] += 1
        call_index = self._stage_counts[stage]
        self.requests.append(
            RecordedRequest(
                stage=stage,
                call_index=call_index,
                model=str(body.get("model", "fake-model")),
                body=body,
            )
        )

        fault = self._matching_fault(stage, call_index)
        if fault is not None:
            if fault.delay_seconds > 0:
                await asyncio.sleep(fault.delay_seconds)
            if fault.connect_error:
                raise httpx.ConnectError(fault.error_message, request=request)
            if fault.timeout:
                raise httpx.ReadTimeout(fault.error_message, request=request)
            if fault.reasoning_rejected:
                return _reasoning_rejected_response()
            if fault.http_status is not None:
                return httpx.Response(
                    fault.http_status,
                    json={"error": {"message": fault.error_message, "type": "fake_fault"}},
                )

        status_code, response_payload = self._build_response(stage, body, fault)
        return httpx.Response(status_code, json=response_payload)

    def asgi_app(
        self,
    ) -> Callable[
        [
            MutableMapping[str, Any],
            Callable[[], Awaitable[MutableMapping[str, Any]]],
            Callable[[MutableMapping[str, Any]], Awaitable[None]],
        ],
        Awaitable[None],
    ]:
        """Создать ASGI 3.0 приложение для запуска по локальному HTTP в E2E-стенде."""

        async def app(
            scope: MutableMapping[str, Any],
            receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
            send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
        ) -> None:
            if scope.get("type") != "http":
                return
            chunks: list[bytes] = []
            while True:
                event = await receive()
                chunks.append(bytes(event.get("body", b"")))
                if not event.get("more_body", False):
                    break
            raw_path = str(scope.get("path", "/"))
            method = str(scope.get("method", "GET")).upper()
            req = httpx.Request(
                method,
                f"http://fake-llm.local{raw_path}",
                content=b"".join(chunks),
            )
            try:
                resp = await self.handle_httpx(req)
                status = resp.status_code
                body_bytes = resp.content
            except (httpx.ConnectError, httpx.ReadTimeout) as error:
                status = 504
                body_bytes = json.dumps({"error": {"message": str(error)}}).encode("utf-8")

            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [(b"content-type", b"application/json; charset=utf-8")],
                }
            )
            await send({"type": "http.response.body", "body": body_bytes})

        return app

    def _matching_fault(self, stage: FakeStage, call_index: int) -> FaultRule | None:
        for rule in self.faults:
            if rule.stage == stage and (rule.on_call is None or rule.on_call == call_index):
                return rule
        return None

    def _build_response(
        self,
        stage: FakeStage,
        body: Mapping[str, Any],
        fault: FaultRule | None,
    ) -> tuple[int, dict[str, Any]]:
        has_param, wants_reasoning = _inspect_reasoning_request(body)

        if stage == "probe":
            return self._handle_probe(has_param=has_param, wants_reasoning=wants_reasoning)

        if self.mode == "unsupported" and has_param:
            return 400, {"error": {"message": "unknown parameter reasoning_effort"}}
        if (
            self.mode == "always_on"
            and self.reject_disable_when_always_on
            and has_param
            and not wants_reasoning
        ):
            return 400, {"error": {"message": "cannot disable reasoning_effort on this model"}}

        if fault is not None and fault.malformed_json:
            return 200, _chat_envelope(body, "{not valid json", reasoning_tokens=0)
        if fault is not None and fault.invalid_schema:
            return 200, _chat_envelope(
                body, json.dumps({"invalid": "schema"}, ensure_ascii=False), reasoning_tokens=0
            )

        payload = self._stage_payload(stage, body)
        reasoning_tokens = self._reasoning_tokens_for(
            has_param=has_param, wants_reasoning=wants_reasoning
        )
        content = json.dumps(payload, ensure_ascii=False)
        return 200, _chat_envelope(body, content, reasoning_tokens=reasoning_tokens)

    def _handle_probe(
        self, *, has_param: bool, wants_reasoning: bool
    ) -> tuple[int, dict[str, Any]]:
        if self.mode == "unknown":
            return 503, {"error": {"message": "probe temporarily unavailable"}}
        if self.mode == "unsupported":
            return 400, {"error": {"message": "unknown parameter reasoning_effort"}}
        if self.mode == "always_on":
            if self.reject_disable_when_always_on and has_param and not wants_reasoning:
                return 400, {"error": {"message": "reasoning_effort cannot be disabled"}}
            return 200, _probe_envelope(reasoning_tokens=16)
        # supported
        tokens = 12 if wants_reasoning else 0
        return 200, _probe_envelope(reasoning_tokens=tokens)

    def _reasoning_tokens_for(self, *, has_param: bool, wants_reasoning: bool) -> int:
        if self.mode == "always_on":
            return 18
        if self.mode == "supported" and has_param and wants_reasoning:
            return 14
        return 0

    def _stage_payload(self, stage: FakeStage, body: Mapping[str, Any]) -> dict[str, Any]:
        user_msg = _user_message(body)
        req_text = _extract_requirement(user_msg)
        feedback = _extract_feedback(user_msg)
        has_audit_feedback = "[UNCOVERED_RULE]" in feedback or "[MISSING_PROPERTY]" in feedback

        for custom in self.scenarios:
            if custom.keyword in req_text:
                if stage == "build":
                    return dict(custom.model_document)
                if stage == "audit":
                    if custom.audit_report is not None:
                        return dict(custom.audit_report)
                    model_doc = _extract_json_block(user_msg, "Модель для аудита:")
                    return _default_audit(req_text, model_doc, reject=False)
                model_doc = _extract_json_block(user_msg, "Модель:")
                trace_doc = _extract_json_block(
                    user_msg, "Трасса контрпримера (факт от движка, не переписывай её):"
                )
                if custom.explanation is not None:
                    return dict(custom.explanation)
                return _default_explanation(req_text, model_doc, trace_doc)

        if stage == "build":
            return _orders_or_generic_model(req_text, has_audit_feedback=has_audit_feedback)
        if stage == "audit":
            model_doc = _extract_json_block(user_msg, "Модель для аудита:")
            should_reject = self.reject_first_audit and not _has_fixed_cancel(model_doc)
            return _default_audit(req_text, model_doc, reject=should_reject)
        if stage == "fix_proposal":
            return _default_fix_proposal(user_msg)
        if stage == "intent_review":
            return _default_intent_review(user_msg)
        model_doc = _extract_json_block(user_msg, "Модель:")
        trace_doc = _extract_json_block(
            user_msg, "Трасса контрпримера (факт от движка, не переписывай её):"
        )
        return _default_explanation(req_text, model_doc, trace_doc)


def classify_request(body: Mapping[str, Any]) -> FakeStage:
    """Детерминированно определить стадию агента по содержимому запроса."""
    user = _user_message(body)
    system = _system_message(body)
    if "17 умножить на 23" in user:
        return "probe"
    if "Свойства модели кандидата:" in user or "сравниваешь смысл проверяемого" in system:
        return "intent_review"
    if "Исходный текст требования:" in user or "предлагаешь точечное исправление" in system:
        return "fix_proposal"
    if "Модель для аудита:" in user or "аудитор формальной модели" in system:
        return "audit"
    if "Трасса контрпримера" in user or "объясняешь контрпример" in system:
        return "explain"
    return "build"


def diagnostic_fault_cases() -> dict[str, FaultRule]:
    """Набор диагностических кейсов AG-05.5 P1: таймаут, 429, битый JSON и 503."""
    return {
        "timeout": FaultRule(stage="build", on_call=1, timeout=True, error_message="read timeout"),
        "rate_limit": FaultRule(
            stage="build", on_call=1, http_status=429, error_message="rate limit exceeded"
        ),
        "malformed_json": FaultRule(stage="build", on_call=1, malformed_json=True),
        "provider_unavailable": FaultRule(
            stage="build", on_call=1, http_status=503, error_message="upstream unavailable"
        ),
    }


def _system_message(body: Mapping[str, Any]) -> str:
    for msg in body.get("messages") or ():
        if isinstance(msg, Mapping) and msg.get("role") == "system":
            return str(msg.get("content", ""))
    return ""


def _user_message(body: Mapping[str, Any]) -> str:
    for msg in body.get("messages") or ():
        if isinstance(msg, Mapping) and msg.get("role") == "user":
            return str(msg.get("content", ""))
    return ""


def _extract_requirement(user_msg: str) -> str:
    marker = "Текст требования:\n\n"
    if marker not in user_msg:
        return user_msg.strip()
    rest = user_msg.split(marker, 1)[1]
    for stop in (
        "\n\nМодель для аудита:",
        "\n\nМодель:",
        "\n\nК прошлой модели есть замечания.",
    ):
        if stop in rest:
            rest = rest.split(stop, 1)[0]
    return rest


def _extract_feedback(user_msg: str) -> str:
    marker = "\n\nК прошлой модели есть замечания."
    if marker not in user_msg:
        return ""
    return user_msg.split(marker, 1)[1]


def _extract_json_block(user_msg: str, heading: str) -> dict[str, Any]:
    if heading not in user_msg:
        return {}
    part = user_msg.split(heading, 1)[1].lstrip()
    for stop in ("\n\nТрасса контрпримера",):
        if stop in part:
            part = part.split(stop, 1)[0]
    try:
        parsed = json.loads(part)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _inspect_reasoning_request(body: Mapping[str, Any]) -> tuple[bool, bool]:
    if "reasoning_effort" in body:
        effort = str(body["reasoning_effort"]).strip().lower()
        return True, effort != "none"
    if isinstance(body.get("thinking"), Mapping):
        thinking_type = str(body["thinking"].get("type", "")).strip().lower()
        return True, thinking_type != "disabled"
    return False, False


def _reasoning_rejected_response() -> httpx.Response:
    return httpx.Response(400, json={"error": {"message": "unknown parameter reasoning_effort"}})


def _probe_envelope(*, reasoning_tokens: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-fake-probe",
        "object": "chat.completion",
        "created": 0,
        "model": "fake-analyst-1",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "391"},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": reasoning_tokens + 4,
            "total_tokens": reasoning_tokens + 16,
            "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
        },
    }


def _chat_envelope(
    body: Mapping[str, Any], content: str, *, reasoning_tokens: int
) -> dict[str, Any]:
    tools = body.get("tools")
    if isinstance(tools, Sequence) and tools:
        fn = tools[0].get("function", {}) if isinstance(tools[0], Mapping) else {}
        fn_name = str(fn.get("name", "Answer"))
        message: dict[str, Any] = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call-fake-1",
                    "type": "function",
                    "function": {"name": fn_name, "arguments": content},
                }
            ],
        }
        finish_reason = "tool_calls"
    else:
        message = {"role": "assistant", "content": content}
        if reasoning_tokens > 0:
            message["reasoning_content"] = "internal synthetic check passed"
        finish_reason = "stop"

    return {
        "id": "chatcmpl-fake-1",
        "object": "chat.completion",
        "created": 0,
        "model": str(body.get("model", "fake-analyst-1")),
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": 80,
            "completion_tokens": 45 + reasoning_tokens,
            "total_tokens": 125 + reasoning_tokens,
            "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
        },
    }


def _pick_quotes(requirement_text: str) -> list[str]:
    """Извлечь валидные дословные цитаты из реального текста требования."""
    quotes: list[str] = []
    for raw in _SENTENCE_SPLIT_RE.split(requirement_text):
        cleaned = normalize(raw.strip())
        if len(cleaned) >= MIN_QUOTE_LENGTH and len(cleaned.split()) >= MIN_QUOTE_WORDS:
            quotes.append(cleaned)
    if quotes:
        return quotes
    fallback = normalize(requirement_text)
    if len(fallback) >= MIN_QUOTE_LENGTH and len(fallback.split()) >= MIN_QUOTE_WORDS:
        return [fallback]
    return [requirement_text.strip()]


def _match_quote(quotes: list[str], *keywords: str) -> str:
    for kw in keywords:
        for quote in quotes:
            if kw in quote.lower():
                return quote
    return quotes[0]


def _is_clarified_orders(requirement_text: str) -> bool:
    lowered = requirement_text.lower()
    return any(
        cue in lowered
        for cue in (
            "сбрасывать соглас",
            "отменённая заявка не может",
            "отмененная заявка не может",
            "нельзя исполн",
            "запрещено исполн",
            "уточнение пользователя",
            "при отмене согласование снимается",
            "выключенным признаком отмены",
        )
    )


def _orders_or_generic_model(requirement_text: str, *, has_audit_feedback: bool) -> dict[str, Any]:
    quotes = _pick_quotes(requirement_text)
    lowered = requirement_text.lower()
    if "заяв" in lowered or "approve" in lowered or "соглас" in lowered:
        fixed = _is_clarified_orders(requirement_text) or has_audit_feedback
        q_approve = _match_quote(quotes, "соглас", "approve")
        q_cancel = _match_quote(quotes, "отмен", "cancel")
        q_exec = _match_quote(quotes, "исполн", "execute")

        cancel_effects = [
            {"variable": "status", "value": "Cancelled"},
            {"variable": "cancelled", "value": True},
        ]
        execute_guard: dict[str, Any] = {
            "op": "eq",
            "args": [{"op": "var", "name": "approved"}, True],
        }
        if fixed:
            cancel_effects.append({"variable": "approved", "value": False})
            execute_guard = {
                "op": "and",
                "args": [
                    {"op": "eq", "args": [{"op": "var", "name": "status"}, "Approved"]},
                    {"op": "eq", "args": [{"op": "var", "name": "approved"}, True]},
                ],
            }

        return {
            "variables": [
                {
                    "name": "status",
                    "type": "enum",
                    "values": ["Created", "Approved", "Cancelled", "Executed"],
                    "min": None,
                    "max": None,
                    "description": "Текущий статус заявки",
                    "source_reference": q_approve,
                },
                {
                    "name": "approved",
                    "type": "boolean",
                    "values": None,
                    "min": None,
                    "max": None,
                    "description": "Признак согласования",
                    "source_reference": None,
                },
                {
                    "name": "cancelled",
                    "type": "boolean",
                    "values": None,
                    "min": None,
                    "max": None,
                    "description": "Признак отмены",
                    "source_reference": None,
                },
            ],
            "initial": {"status": "Created", "approved": False, "cancelled": False},
            "transitions": [
                {
                    "name": "Approve",
                    "guard": {"op": "eq", "args": [{"op": "var", "name": "status"}, "Created"]},
                    "effects": [
                        {"variable": "status", "value": "Approved"},
                        {"variable": "approved", "value": True},
                    ],
                    "description": "Согласование новой заявки",
                    "source_reference": q_approve,
                },
                {
                    "name": "Cancel",
                    "guard": {
                        "op": "in",
                        "value": {"op": "var", "name": "status"},
                        "members": ["Created", "Approved"],
                    },
                    "effects": cancel_effects,
                    "description": "Отмена заявки до исполнения",
                    "source_reference": q_cancel,
                },
                {
                    "name": "Execute",
                    "guard": execute_guard,
                    "effects": [{"variable": "status", "value": "Executed"}],
                    "description": "Исполнение согласованной заявки",
                    "source_reference": q_exec,
                },
            ],
            "properties": [
                {
                    "id": "P1",
                    "type": "forbidden_state",
                    "expression": {
                        "op": "and",
                        "args": [
                            {"op": "eq", "args": [{"op": "var", "name": "status"}, "Executed"]},
                            {"op": "eq", "args": [{"op": "var", "name": "cancelled"}, True]},
                        ],
                    },
                    "description": "Отменённая заявка не должна быть исполнена",
                    "source_reference": q_cancel,
                }
            ],
        }

    # Обобщённая модель для произвольного текста (включая импортированные PDF).
    q_main = quotes[0]
    return {
        "variables": [
            {
                "name": "status",
                "type": "enum",
                "values": ["Initial", "Completed"],
                "min": None,
                "max": None,
                "description": "Состояние процесса",
                "source_reference": q_main,
            }
        ],
        "initial": {"status": "Initial"},
        "transitions": [
            {
                "name": "Proceed",
                "guard": {"op": "eq", "args": [{"op": "var", "name": "status"}, "Initial"]},
                "effects": [{"variable": "status", "value": "Completed"}],
                "description": "Выполнение основного шага",
                "source_reference": q_main,
            }
        ],
        "properties": [
            {
                "id": "P1",
                "type": "reachable",
                "expression": {"op": "eq", "args": [{"op": "var", "name": "status"}, "Completed"]},
                "description": "Целевое состояние достижимо",
                "source_reference": q_main,
            }
        ],
    }


def _has_fixed_cancel(model_doc: Mapping[str, Any]) -> bool:
    for transition in model_doc.get("transitions") or ():
        if isinstance(transition, Mapping) and transition.get("name") == "Cancel":
            for eff in transition.get("effects") or ():
                if isinstance(eff, Mapping) and eff.get("set") == ["approved", False]:
                    return True
    return False


def _default_audit(
    requirement_text: str, model_doc: Mapping[str, Any], *, reject: bool
) -> dict[str, Any]:
    quotes = _pick_quotes(requirement_text)
    transitions = [
        str(t["name"])
        for t in (model_doc.get("transitions") or ())
        if isinstance(t, Mapping) and t.get("name")
    ]
    props = [
        str(p["id"])
        for p in (model_doc.get("properties") or ())
        if isinstance(p, Mapping) and p.get("id")
    ]
    coverage = []
    if transitions or props:
        coverage.append(
            {
                "quote": quotes[0],
                "transition_names": transitions[:2],
                "property_ids": props[:1],
            }
        )
    if reject:
        return {
            "status": "REJECTED",
            "coverage": coverage,
            "findings": [
                {
                    "kind": "UNCOVERED_RULE",
                    "quote": _match_quote(quotes, "отмен", "cancel"),
                    "message": "Отмена заявки не снимает признак согласования approved.",
                }
            ],
            "assumptions": [],
            "limitations": [],
        }
    return {
        "status": "PASSED",
        "coverage": coverage,
        "findings": [],
        "assumptions": ["Моделируются только явно указанные состояния и правила."],
        "limitations": [],
    }


def _default_explanation(
    requirement_text: str,
    model_doc: Mapping[str, Any],
    trace_doc: Mapping[str, Any],
) -> dict[str, Any]:
    _ = model_doc
    quotes = _pick_quotes(requirement_text)
    steps: list[Mapping[str, Any]] = []
    ce = trace_doc.get("counterexample")
    if isinstance(ce, Mapping) and isinstance(ce.get("steps"), list):
        steps = [s for s in ce["steps"] if isinstance(s, Mapping)]

    scenario: list[str] = []
    for idx, step in enumerate(steps):
        transition = step.get("transition")
        if idx == 0 or not transition:
            scenario.append("Процесс стартует в начальном состоянии.")
        else:
            scenario.append(f"Срабатывает событие {transition}.")
    if not scenario:
        scenario = ["Начальное состояние нарушает проверяемое условие."]

    return {
        "scenario": scenario,
        "hypothesis": "После отмены заявки сохраняется разрешение на её исполнение.",
        "root_cause": "REQUIREMENT_ERROR",
        "question": "Должна ли отмена заявки сбрасывать признак согласования перед исполнением?",
        "related_requirements": [
            {"paragraph_ref": None, "quote": _match_quote(quotes, "отмен", "исполн")}
        ],
    }


def _default_fix_proposal(user_msg: str) -> dict[str, Any]:
    marker = "Исходный текст требования:\n\n"
    raw = user_msg.split(marker, 1)[1].split("\n\nНарушенное свойство:", 1)[0]
    target = "Пользователь может отменить заявку до исполнения."
    if target in raw:
        return {
            "outcome": "PROPOSED",
            "edits": [
                {
                    "original_text": target,
                    "replacement_text": (
                        "Пользователь может отменить заявку до исполнения; "
                        "при отмене заявки необходимо сбрасывать согласование, "
                        "и отменённая заявка не может быть исполнена."
                    ),
                    "anchor_before": None,
                    "start": None,
                    "end": None,
                }
            ],
            "explanation": (
                "Уточнение закрепляет сброс согласования при отмене "
                "и запрет исполнения после отмены."
            ),
            "behavioral_change": "Отменённая заявка теряет признак согласования и не исполняется.",
            "assumptions": ["Повторное согласование после отмены не требуется."],
            "question": None,
        }
    return {
        "outcome": "BUSINESS_DECISION_REQUIRED",
        "edits": [],
        "explanation": "Недостаточно однозначного правила в тексте для автоматической правки.",
        "behavioral_change": None,
        "assumptions": [],
        "question": (
            "Какое ограничение должно действовать для предотвращения конфликтного перехода?"
        ),
    }


def _default_intent_review(user_msg: str) -> dict[str, Any]:
    props_block = ""
    if "Свойства модели кандидата:" in user_msg:
        props_block = user_msg.split("Свойства модели кандидата:", 1)[1].split(
            "\n\nИсходный результат проверки:", 1
        )[0]
    try:
        props = json.loads(props_block.strip())
    except json.JSONDecodeError:
        props = []
    has_guard = isinstance(props, list) and any(
        isinstance(item, Mapping) and item.get("type") in {"forbidden_state", "invariant"}
        for item in props
    )
    if has_guard:
        return {
            "status": "PRESERVED",
            "explanation": "Исходный запрет сохранён в свойствах модели кандидата.",
        }
    return {
        "status": "CHANGED",
        "explanation": "В модели кандидата отсутствует эквивалентный запрет или инвариант.",
    }
