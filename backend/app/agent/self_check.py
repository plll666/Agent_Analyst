"""Ворота перед вызовом аудита и движка: модель готова к проверке?

Проверяются объективные критерии честности и полноты без LLM:

1. **Правила модели должны быть из текста.** У каждого перехода и каждого
   свойства есть дословная цитата из требования; выдуманных цитат нет и у
   переменных.
2. **Свойство должно зависеть от поведения.** Константные тавтологии
   отсекаются до дорогостоящего перебора.
3. **Заявленные статусы (enum) реально используются (AG-02.4).** Мёртвые
   значения enum, не участвующие ни в начальном состоянии/переходах, ни в
   свойствах, говорят о потере логики статусов или слиянии ветвей; явно
   перечисленные в тексте латинские/закавыченные статусы не должны молча
   отбрасываться.

Примечание (AG-02.5): ворота **не** навязывают терминальность по названию
статуса (например, ``Closed`` / ``Cancelled`` / ``Закрыта``) — если текст
разрешает возобновление или последующее действие, исходящие переходы законны.
"""

from __future__ import annotations

import re

from app.agent.citations import quote_issue
from app.domain.behavioral_model import BehavioralModel, Variable
from app.domain.expressions import AndExpr, Effect, EqExpr, Expression, InExpr, Scalar, VarExpr

_EXPRESSION_NODES = (VarExpr, AndExpr, EqExpr, InExpr)

_STATUS_ENUMERATION_RE = re.compile(
    r"(?:статусы|статус(?:ах|ов)?|состояния|statuses|states)"
    r"(?:\s+[а-яёa-z0-9_-]+){0,2}\s*[:—-]\s*([^\n.;]+)",
    re.IGNORECASE,
)
_EXPLICIT_LATIN_STATUS_RE = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\b")
_RESUMPTION_CUE_RE = re.compile(
    r"(?:возобнов|переоткр|повторн|после\s+закрыт|после\s+отмен|апелляц|reopen|resume)",
    re.IGNORECASE,
)


def check(model: BehavioralModel, requirement_text: str) -> list[str]:
    """Перечислить, что мешает передать модель дальше на аудит и движку.

    Args:
        model: Построенная агентом модель.
        requirement_text: Текст требования, по которому она построена.

    Returns:
        Список замечаний; пустой означает, что модель прошла ворота.
    """
    problems: list[str] = []
    problems.extend(_rule_citation_problems(model, requirement_text))
    problems.extend(_variable_citation_problems(model, requirement_text))
    problems.extend(_trivial_property_problems(model))
    problems.extend(_unused_enum_value_problems(model))
    problems.extend(_explicit_status_preservation_problems(model, requirement_text))
    return problems


def allows_resumption_from_state(requirement_text: str) -> bool:
    """Указывает ли текст требования на возможность возобновления или повторного открытия."""
    return bool(_RESUMPTION_CUE_RE.search(requirement_text))


def _rule_citation_problems(model: BehavioralModel, requirement_text: str) -> list[str]:
    """У перехода и у свойства цитата обязательна и должна быть из текста."""
    problems: list[str] = []
    for transition in model.transitions:
        problems.extend(
            _citation_problem(
                transition.source_reference, requirement_text, f"переход {transition.name!r}"
            )
        )
    for prop in model.properties:
        problems.extend(
            _citation_problem(prop.source_reference, requirement_text, f"свойство {prop.id!r}")
        )
    return problems


def _variable_citation_problems(model: BehavioralModel, requirement_text: str) -> list[str]:
    """У переменной цитата необязательна, но выдуманной быть не может."""
    problems: list[str] = []
    for variable in model.variables:
        if variable.source_reference is None:
            continue
        problems.extend(
            _citation_problem(
                variable.source_reference,
                requirement_text,
                f"переменная {variable.name!r}",
            )
        )
    return problems


def _citation_problem(citation: str | None, requirement_text: str, subject: str) -> list[str]:
    """Проверить одну ссылку на требование."""
    if citation is None or not citation.strip():
        return [
            f"{subject} не ссылается на текст требования: "
            "укажи дословную цитату, из которой правило взято"
        ]
    issue = quote_issue(requirement_text, citation)
    if issue is not None:
        return [
            f"{subject}: {issue}; цитата {citation.strip()!r}. "
            "Нужна дословная цитата из текста требования"
        ]
    return []


def _trivial_property_problems(model: BehavioralModel) -> list[str]:
    """Свойство должно зависеть от того, что меняется в модели."""
    changed = _changed_variables(model)
    problems: list[str] = []
    for prop in model.properties:
        if prop.expression is None:
            continue
        referenced = _variables_in_expression(prop.expression)
        if not referenced & changed:
            problems.append(
                f"свойство {prop.id!r} не зависит от поведения: "
                "оно истинно при любом состоянии, проверять в нём нечего"
            )
    return problems


def _unused_enum_value_problems(model: BehavioralModel) -> list[str]:
    """Каждое значение enum обязано использоваться в правилах или свойствах (AG-02.4)."""
    enum_vars = [var for var in model.variables if var.type == "enum" and var.values]
    if not enum_vars:
        return []
    used = _collect_enum_uses(model, enum_vars)
    problems: list[str] = []
    for var in enum_vars:
        assert var.values is not None
        unused = [val for val in var.values if val not in used[var.name]]
        if unused:
            joined = ", ".join(repr(v) for v in unused)
            problems.append(
                f"переменная {var.name!r} объявляет неиспользуемые значения {joined}: "
                "используй все явно перечисленные статусы в переходах и свойствах"
            )
    return problems


def _explicit_status_preservation_problems(
    model: BehavioralModel, requirement_text: str
) -> list[str]:
    """Явно перечисленные в тексте латинские статусы не должны бесследно исчезать."""
    enumerated_statuses = _extract_explicit_latin_statuses(requirement_text)
    if len(enumerated_statuses) < 2:
        return []

    model_tokens: set[str] = set()
    for var in model.variables:
        model_tokens.add(var.name.lower())
        if var.values:
            model_tokens.update(v.lower() for v in var.values)

    missing = [status for status in enumerated_statuses if status.lower() not in model_tokens]
    if not missing:
        return []
    return [
        "в тексте явно названы статусы "
        + ", ".join(repr(s) for s in missing)
        + ", которых нет в модели: сохраняй разные статусы отдельно"
    ]


def _extract_explicit_latin_statuses(requirement_text: str) -> list[str]:
    """Достать явно перечисленные латинские имена статусов из списков вида ``статусы: A, B``."""
    found: list[str] = []
    seen: set[str] = set()
    for match in _STATUS_ENUMERATION_RE.finditer(requirement_text):
        tail = match.group(1)
        if "," not in tail and "/" not in tail:
            continue
        for token_match in _EXPLICIT_LATIN_STATUS_RE.finditer(tail):
            token = token_match.group(1)
            lowered = token.lower()
            if lowered not in seen:
                seen.add(lowered)
                found.append(token)
    return found


def _collect_enum_uses(model: BehavioralModel, enum_vars: list[Variable]) -> dict[str, set[str]]:
    """Собрать все значения enum, встречающиеся в initial, guards, effects и properties."""
    enum_names = {var.name for var in enum_vars}
    used: dict[str, set[str]] = {name: set() for name in enum_names}

    for name in enum_names:
        initial_val = model.initial.get(name)
        if isinstance(initial_val, str):
            used[name].add(initial_val)

    for transition in model.transitions:
        _collect_expression_enum_values(transition.guard, enum_names, used)
        for effect in transition.effects:
            var_name, value = effect.set
            if var_name in used and isinstance(value, str):
                used[var_name].add(value)

    for prop in model.properties:
        if prop.expression is not None:
            _collect_expression_enum_values(prop.expression, enum_names, used)

    return used


def _collect_expression_enum_values(
    expr: Expression, enum_names: set[str], used: dict[str, set[str]]
) -> None:
    if isinstance(expr, AndExpr):
        for arg in expr.args:
            _collect_expression_enum_values(arg, enum_names, used)
        return
    if isinstance(expr, EqExpr):
        left, right = expr.args
        _record_eq_pair(left, right, enum_names, used)
        _record_eq_pair(right, left, enum_names, used)
        for operand in expr.args:
            if isinstance(operand, _EXPRESSION_NODES):
                _collect_expression_enum_values(operand, enum_names, used)
        return
    if isinstance(expr, InExpr):
        if isinstance(expr.value, VarExpr) and expr.value.name in enum_names:
            for member in expr.members:
                if isinstance(member, str):
                    used[expr.value.name].add(member)
        elif isinstance(expr.value, _EXPRESSION_NODES):
            _collect_expression_enum_values(expr.value, enum_names, used)


def _record_eq_pair(
    var_side: Expression | Scalar,
    val_side: Expression | Scalar,
    enum_names: set[str],
    used: dict[str, set[str]],
) -> None:
    if isinstance(var_side, VarExpr) and var_side.name in enum_names and isinstance(val_side, str):
        used[var_side.name].add(val_side)


def _changed_variables(model: BehavioralModel) -> set[str]:
    """Какие переменные вообще могут измениться."""
    changed: set[str] = set()
    for transition in model.transitions:
        for effect in transition.effects:
            changed.add(_effect_variable(effect))
    return changed


def _effect_variable(effect: Effect) -> str:
    """Имя переменной, которой присваивает эффект."""
    return effect.set[0]


def _variables_in_expression(expression: Expression) -> set[str]:
    """Какие переменные упоминает выражение."""
    if isinstance(expression, VarExpr):
        return {expression.name}
    if isinstance(expression, AndExpr):
        return set().union(*(_variables_in_expression(arg) for arg in expression.args))
    if isinstance(expression, EqExpr):
        return set().union(
            *(
                _variables_in_expression(arg)
                for arg in expression.args
                if isinstance(arg, _EXPRESSION_NODES)
            )
        )
    value = expression.value
    if isinstance(value, _EXPRESSION_NODES):
        return _variables_in_expression(value)
    return set()
