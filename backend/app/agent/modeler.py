"""Построение ``BehavioralModel`` из текста требования."""

from collections.abc import Sequence

from app.agent.llm import LLMClient
from app.agent.prompts import MODELING_PROMPT_VERSION, MODELING_SYSTEM, modeling_user
from app.agent.reasoning import ReasoningPlan
from app.agent.schema_models import WireModelDocument
from app.domain.behavioral_model import BehavioralModel


async def build_model(
    client: LLMClient,
    *,
    requirement_text: str,
    attempts: int,
    feedback: Sequence[str] = (),
    reasoning: bool | None = None,
    reasoning_plan: ReasoningPlan | None = None,
) -> BehavioralModel:
    """Превратить текст требования в проверяемую модель.

    Args:
        client: Клиент LLM.
        requirement_text: Исходное описание модуля.
        attempts: Сколько попыток дать модели на исправление документа.
        feedback: Замечания к прошлой модели, если модель строится заново.
        reasoning: Рассуждать ли модели до ответа; ``None`` — поведение
            провайдера по умолчанию.
        reasoning_plan: Явный план адаптера рассуждений для текущего прогона.

    Returns:
        Валидная модель; её домены конечны и все ссылки разрешены.

    Raises:
        ReasoningUnsupportedError: провайдер отклонил режим рассуждений.
        LLMResponseError: за отведённые попытки валидная модель не получилась.
        LLMError: провайдер недоступен или отказал в запросе.
    """
    document = await client.parse(
        WireModelDocument,
        system=MODELING_SYSTEM,
        user=modeling_user(requirement_text, feedback),
        prompt_version=MODELING_PROMPT_VERSION,
        attempts=attempts,
        reasoning=reasoning,
        reasoning_plan=reasoning_plan,
    )
    return document.to_domain()
