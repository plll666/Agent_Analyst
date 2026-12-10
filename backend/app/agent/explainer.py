"""Объяснение контрпримера на языке требований."""

import json
from dataclasses import dataclass

from app.agent.llm import LLMClient
from app.agent.prompts import EXPLANATION_PROMPT_VERSION, EXPLANATION_SYSTEM, explanation_user
from app.agent.reasoning import ReasoningPlan
from app.agent.schema_models import WireExplanation
from app.domain.behavioral_model import BehavioralModel
from app.domain.verification import (
    RelatedRequirement,
    VerificationExplanation,
    VerificationResult,
    VerificationStatus,
)


@dataclass(frozen=True, slots=True)
class AgentExplanation:
    """Объяснение агента вместе со ссылками на исходный текст."""

    explanation: VerificationExplanation
    related_requirements: tuple[RelatedRequirement, ...]


async def explain_result(
    client: LLMClient,
    *,
    requirement_text: str,
    model: BehavioralModel,
    result: VerificationResult,
    attempts: int,
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
) -> AgentExplanation:
    """Объяснить нарушение свойства по трассе контрпримера.

    Args:
        client: Клиент LLM.
        requirement_text: Текст, по которому построена модель.
        model: Модель, которую проверял движок.
        result: Результат проверки со статусом ``PROPERTY_VIOLATED``.
        attempts: Сколько попыток дать модели на исправление ответа.
        reasoning: Рассуждать ли модели до ответа; ``None`` — поведение
            провайдера по умолчанию.
        reasoning_plan: Явный план адаптера рассуждений для текущего прогона.

    Returns:
        Сценарий, гипотеза, класс причины, вопрос и цитаты из требования.

    Raises:
        ValueError: результат не является нарушением — объяснять нечего.
        ReasoningUnsupportedError: провайдер отклонил режим рассуждений.
        LLMResponseError: пригодный ответ не получился за отведённые попытки.
        LLMError: провайдер недоступен или отказал в запросе.
    """
    if result.status is not VerificationStatus.PROPERTY_VIOLATED:
        raise ValueError(f"объяснять контрпример можно только при нарушении, а не {result.status}")
    wire = await client.parse(
        WireExplanation,
        system=EXPLANATION_SYSTEM,
        user=explanation_user(
            requirement_text,
            json.dumps(model.model_dump(mode="json"), ensure_ascii=False, indent=2),
            _trace_json(result),
        ),
        prompt_version=EXPLANATION_PROMPT_VERSION,
        attempts=attempts,
        context={
            "requirement_text": requirement_text,
            "steps": _trace_steps(result),
            "transition_names": [transition.name for transition in model.transitions],
            "trace_transitions": _trace_transitions(result),
        },
        reasoning=reasoning,
        reasoning_plan=reasoning_plan,
    )
    explanation, related = wire.to_explanation()
    return AgentExplanation(explanation=explanation, related_requirements=related)


def _trace_json(result: VerificationResult) -> str:
    """Сериализовать только факт нарушения: свойство и шаги."""
    counterexample = (
        result.counterexample.model_dump(mode="json") if result.counterexample is not None else None
    )
    payload = {"property_id": result.property_id, "counterexample": counterexample}
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _trace_steps(result: VerificationResult) -> int:
    """Сколько шагов в трассе: по одному предложению сценария на шаг."""
    return len(result.counterexample.steps) if result.counterexample is not None else 0


def _trace_transitions(result: VerificationResult) -> list[str]:
    """Переходы, которые действительно есть в трассе."""
    if result.counterexample is None:
        return []
    return [step.transition for step in result.counterexample.steps if step.transition is not None]
