"""Versioned, deterministic synthetic scenarios for core policy evaluation."""

import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ScenarioClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    object_value: str
    valid_from: datetime | None
    valid_to: datetime | None
    scope: dict[str, Any] | None
    supporting: bool = True
    contradicting: bool = False


class EvaluationScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    left: ScenarioClaim
    right: ScenarioClaim
    as_of_valid_time: datetime
    expected_reconciliation: str
    expected_answer_status: str
    expected_values: list[str]
    entity_ambiguous: bool = False
    reviewer_selection: bool = False


TENANT_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
SUBJECT_ID = uuid.UUID("00000000-0000-4000-8000-000000000002")
START = datetime(2024, 1, 1, tzinfo=UTC)
MID = datetime(2024, 6, 1, tzinfo=UTC)
END = datetime(2025, 1, 1, tzinfo=UTC)
AFTER = datetime(2026, 1, 1, tzinfo=UTC)


def build_scenarios() -> list[EvaluationScenario]:
    scenarios: list[EvaluationScenario] = []
    for index in range(6):
        suffix = f"{index + 1:02}"
        duplicate_value = f"Acme {suffix}"
        scenarios.extend(
            [
                _scenario(
                    f"duplicate-{suffix}",
                    "duplicate",
                    _claim("accepted", duplicate_value, START, END, {}, supporting=True),
                    _claim("accepted", f" ACME   {suffix} ", START, END, {}, supporting=True),
                    MID,
                    "duplicate",
                    "ANSWER",
                    [duplicate_value],
                ),
                _scenario(
                    f"overlap-conflict-{suffix}",
                    "conflict",
                    _claim("disputed", f"Acme {suffix}", START, END, {}, supporting=True),
                    _claim("disputed", f"Globex {suffix}", MID, AFTER, {}, supporting=True),
                    datetime(2024, 8, 1, tzinfo=UTC),
                    "conflict",
                    "QUALIFIED_ANSWER",
                    [],
                ),
                _scenario(
                    f"sequential-{suffix}",
                    "temporal",
                    _claim("superseded", f"Acme {suffix}", datetime(2022, 1, 1, tzinfo=UTC), MID, {}, supporting=True),
                    _claim("accepted", f"Globex {suffix}", MID, AFTER, {}, supporting=True),
                    datetime(2025, 1, 1, tzinfo=UTC),
                    "sequential_change",
                    "ANSWER",
                    [f"Globex {suffix}"],
                ),
                _scenario(
                    f"unknown-validity-{suffix}",
                    "temporal",
                    _claim("disputed", f"Acme {suffix}", START, None, {}, supporting=True),
                    _claim("disputed", f"Globex {suffix}", MID, AFTER, {}, supporting=True),
                    datetime(2024, 8, 1, tzinfo=UTC),
                    "unresolved",
                    "QUALIFIED_ANSWER",
                    [],
                ),
                _scenario(
                    f"different-scope-{suffix}",
                    "scope",
                    _claim("accepted", f"Prod {suffix}", START, AFTER, {"environment": "production"}),
                    _claim("accepted", f"Stage {suffix}", START, AFTER, {"environment": "staging"}),
                    MID,
                    "coexist",
                    "QUALIFIED_ANSWER",
                    [],
                ),
                _scenario(
                    f"unsupported-{suffix}",
                    "evidence",
                    _claim("accepted", duplicate_value, START, END, {}, supporting=False),
                    _claim("accepted", duplicate_value, START, END, {}, supporting=False),
                    MID,
                    "duplicate",
                    "ABSTAIN",
                    [],
                ),
                _scenario(
                    f"pending-{suffix}",
                    "status",
                    _claim("pending", duplicate_value, START, END, {}, supporting=True),
                    _claim("pending", f" ACME   {suffix} ", START, END, {}, supporting=True),
                    MID,
                    "duplicate",
                    "QUALIFIED_ANSWER",
                    [],
                ),
                _scenario(
                    f"contradicting-evidence-{suffix}",
                    "evidence",
                    _claim("accepted", duplicate_value, START, END, {}, supporting=True, contradicting=True),
                    _claim("accepted", f" ACME   {suffix} ", START, END, {}, supporting=True),
                    MID,
                    "duplicate",
                    "QUALIFIED_ANSWER",
                    [],
                ),
                _scenario(
                    f"unknown-scope-{suffix}",
                    "scope",
                    _claim("disputed", f"Acme {suffix}", START, AFTER, None),
                    _claim("disputed", f"Globex {suffix}", START, AFTER, {"environment": "production"}),
                    MID,
                    "scope_ambiguous",
                    "QUALIFIED_ANSWER",
                    [],
                ),
                _scenario(
                    f"historical-superseded-{suffix}",
                    "historical_valid_time",
                    _claim("superseded", f"Acme {suffix}", datetime(2022, 1, 1, tzinfo=UTC), MID, {}, supporting=True),
                    _claim("accepted", f"Globex {suffix}", MID, AFTER, {}, supporting=True),
                    datetime(2023, 6, 1, tzinfo=UTC),
                    "sequential_change",
                    "ANSWER",
                    [f"Acme {suffix}"],
                ),
                _scenario(
                    f"ambiguous-entity-{suffix}",
                    "entity_ambiguity",
                    _claim("accepted", duplicate_value, START, END, {}, supporting=True),
                    _claim("accepted", f" ACME   {suffix} ", START, END, {}, supporting=True),
                    MID,
                    "duplicate",
                    "CLARIFY",
                    [],
                    entity_ambiguous=True,
                ),
                _scenario(
                    f"reviewer-selection-{suffix}",
                    "reviewer_decision",
                    _claim("disputed", f"Acme {suffix}", START, END, {}, supporting=True),
                    _claim("accepted", f"Globex {suffix}", START, END, {}, supporting=True),
                    MID,
                    "conflict",
                    "QUALIFIED_ANSWER",
                    [],
                    reviewer_selection=True,
                ),
            ]
        )
    return scenarios


def _claim(
    status: str,
    value: str,
    valid_from: datetime | None,
    valid_to: datetime | None,
    scope: dict[str, Any] | None,
    *,
    supporting: bool = True,
    contradicting: bool = False,
) -> ScenarioClaim:
    return ScenarioClaim(
        status=status,
        object_value=value,
        valid_from=valid_from,
        valid_to=valid_to,
        scope=scope,
        supporting=supporting,
        contradicting=contradicting,
    )


def _scenario(
    scenario_id: str,
    category: str,
    left: ScenarioClaim,
    right: ScenarioClaim,
    as_of: datetime,
    expected_reconciliation: str,
    expected_answer_status: str,
    expected_values: list[str],
    *,
    entity_ambiguous: bool = False,
    reviewer_selection: bool = False,
) -> EvaluationScenario:
    return EvaluationScenario(
        scenario_id=scenario_id,
        category=category,
        left=left,
        right=right,
        as_of_valid_time=as_of,
        expected_reconciliation=expected_reconciliation,
        expected_answer_status=expected_answer_status,
        expected_values=expected_values,
        entity_ambiguous=entity_ambiguous,
        reviewer_selection=reviewer_selection,
    )
