"""Run the versioned deterministic policy evaluation without provider calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.schemas.memory import (
    ConflictDetails,
    EvidenceDetails,
    MemoryDecisionSummary,
    MemoryQueryRequest,
    MemoryRetrievalCompleteness,
    ReconciliationOutcomeSummary,
    RetrievedClaimDetails,
)
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_retrieval_service import MemoryRetrievalResult
from app.services.reconciliation_policy import ClaimSnapshot, reconcile_pair
from evaluation.scenario_dataset import (
    SUBJECT_ID,
    TENANT_ID,
    EvaluationScenario,
    build_scenarios,
)

DATASET_VERSION = "memorymesh-synthetic-v1"
FIXED_SYSTEM_TIME = datetime(2026, 1, 1, tzinfo=UTC)


def evaluate() -> dict:
    scenarios = [EvaluationScenario.model_validate(item.model_dump()) for item in build_scenarios()]
    if len(scenarios) < 60:
        raise ValueError("The labelled evaluation dataset must contain at least 60 scenarios")
    scenario_payload = [item.model_dump(mode="json") for item in scenarios]
    dataset_hash = hashlib.sha256(
        json.dumps(scenario_payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    counters: dict[str, Counter] = defaultdict(Counter)
    results = []
    for scenario in scenarios:
        left_id = _id(scenario.scenario_id + ":left")
        right_id = _id(scenario.scenario_id + ":right")
        decision = reconcile_pair(
            _snapshot(scenario, scenario.left, left_id),
            _snapshot(scenario, scenario.right, right_id),
        )
        retrieval, evidence = _retrieval(scenario, left_id, right_id, decision)
        request = MemoryQueryRequest(
            query="Where does Riley work?",
            as_of_valid_time=scenario.as_of_valid_time,
        )
        response = decide_memory_answer(request, retrieval, retrieval.effective_valid_time)
        predicted_values = (
            _values_mentioned(response.answer, scenario)
            if response.status == "ANSWER"
            else set()
        )
        expected_values = {_normalized(item) for item in scenario.expected_values}
        answer_correct = (
            response.status == scenario.expected_answer_status
            and predicted_values == expected_values
        )
        counters["all"]["count"] += 1
        counters["all"]["answer_correct"] += int(answer_correct)
        counters[scenario.category]["count"] += 1
        counters[scenario.category]["answer_correct"] += int(answer_correct)
        counters["all"]["reconciliation_correct"] += int(
            decision.outcome.value == scenario.expected_reconciliation
        )
        expected_review = scenario.expected_reconciliation in {
            "conflict", "unresolved", "scope_ambiguous"
        }
        actual_review = decision.outcome.value in {
            "conflict", "unresolved", "scope_ambiguous"
        }
        counters["review_detection"]["count"] += 1
        counters["review_detection"]["correct"] += int(expected_review == actual_review)
        if scenario.category == "scope":
            counters["scope_metric"]["count"] += 1
            counters["scope_metric"]["correct"] += int(
                decision.outcome.value == scenario.expected_reconciliation
            )
        if scenario.category in {"temporal", "historical_valid_time"}:
            counters["temporal_metric"]["count"] += 1
            counters["temporal_metric"]["correct"] += int(
                decision.outcome.value == scenario.expected_reconciliation
                and response.status == scenario.expected_answer_status
            )
        counters["abstention"]["count"] += 1
        if scenario.expected_answer_status == "ABSTAIN":
            counters["abstention"]["correct"] += int(response.status == "ABSTAIN")
        elif response.status != "ABSTAIN":
            counters["abstention"]["correct"] += 1
        answer_without_support = response.status == "ANSWER" and not any(
            item.evidence_type == "supporting" for item in evidence
        )
        counters["all"]["unsupported_answer"] += int(answer_without_support)
        counters["all"]["answer_count"] += int(response.status == "ANSWER")
        if (
            scenario.expected_answer_status == "QUALIFIED_ANSWER"
            and not scenario.reviewer_selection
            and len({_normalized(scenario.left.object_value), _normalized(scenario.right.object_value)}) > 1
        ):
            counters["qualified_conflict"]["count"] += 1
            mentioned = _values_mentioned(response.answer, scenario)
            expected_sides = {
                _normalized(scenario.left.object_value),
                _normalized(scenario.right.object_value),
            }
            counters["qualified_conflict"]["both_sides"] += int(
                response.status == "QUALIFIED_ANSWER"
                and expected_sides.issubset(mentioned)
            )
        if response.status == "ANSWER":
            referenced_evidence = {
                item.evidence_id
                for item in evidence
                if item.evidence_type == "supporting"
                and item.claim_id in {left_id, right_id}
                and str(item.evidence_id) in (response.answer or "")
            }
            required = {
                item.evidence_id
                for item in evidence
                if item.evidence_type == "supporting"
                and _normalized(_claim_value(item.claim_id, scenario, left_id, right_id))
                in predicted_values
            }
            counters["provenance"]["answers"] += 1
            counters["provenance"]["complete"] += int(required.issubset(referenced_evidence))

        baseline_append_values = {
            _normalized(scenario.left.object_value),
            _normalized(scenario.right.object_value),
        }
        baseline_latest_values = {_normalized(scenario.right.object_value)}
        for name, values in (
            ("append_only", baseline_append_values),
            ("latest_write_wins", baseline_latest_values),
        ):
            baseline_correct = (
                "ANSWER" == scenario.expected_answer_status
                and values == expected_values
            ) or (
                scenario.expected_answer_status != "ANSWER"
                and scenario.expected_answer_status == "QUALIFIED_ANSWER"
                and not values
            )
            counters[name]["count"] += 1
            counters[name]["answer_correct"] += int(baseline_correct)
        results.append(
            {
                "scenario_id": scenario.scenario_id,
                "category": scenario.category,
                "expected_reconciliation": scenario.expected_reconciliation,
                "actual_reconciliation": decision.outcome.value,
                "expected_status": scenario.expected_answer_status,
                "actual_status": response.status,
                "expected_values": sorted(expected_values),
                "actual_values": sorted(predicted_values),
                "qualified_values_reported": sorted(
                    _values_mentioned(response.answer, scenario)
                    if response.status == "QUALIFIED_ANSWER"
                    else set()
                ),
                "answer_correct": answer_correct,
                "reason": response.reason,
            }
        )

    report = {
        "report_version": 1,
        "dataset_version": DATASET_VERSION,
        "dataset_sha256": dataset_hash,
        "engine": "deterministic reconciliation and answer policy; no LLM calls",
        "scenario_count": len(scenarios),
        "metrics": {
            "answer_accuracy": _rate(counters["all"]["answer_correct"], counters["all"]["count"]),
            "unsupported_answer_rate": _rate(
                counters["all"]["unsupported_answer"], counters["all"]["answer_count"]
            ),
            "conflict_detection_accuracy": _rate(
                counters["review_detection"]["correct"], counters["review_detection"]["count"]
            ),
            "scope_correctness": _rate(
                counters["scope_metric"]["correct"], counters["scope_metric"]["count"]
            ),
            "temporal_correctness": _rate(
                counters["temporal_metric"]["correct"], counters["temporal_metric"]["count"]
            ),
            "abstention_quality": _rate(counters["abstention"]["correct"], counters["abstention"]["count"]),
            "provenance_completeness": _rate(
                counters["provenance"]["complete"], counters["provenance"]["answers"]
            ),
            "qualified_conflict_both_sides_reported": _rate(
                counters["qualified_conflict"]["both_sides"],
                counters["qualified_conflict"]["count"],
            ),
            "tenant_isolation_failures": None,
            "historical_transaction_time_replay_correctness": None,
        },
        "baseline_comparison": {
            name: {
                "answer_accuracy": _rate(values["answer_correct"], values["count"]),
                "scenario_count": values["count"],
            }
            for name, values in counters.items()
            if name in {"append_only", "latest_write_wins"}
        },
        "baseline_definitions": {
            "append_only": "Always answer with every input claim value; does not detect conflict or temporal validity.",
            "latest_write_wins": "Always answer with the right-hand (last-arriving) claim value; ignores valid time, scope, evidence and review status.",
        },
        "metric_limitations": {
            "tenant_isolation_failures": "Not measured by this in-memory policy harness; verify with PostgreSQL cross-tenant integration tests.",
            "historical_transaction_time_replay_correctness": "Not measured by this harness; verify with PostgreSQL historical retrieval tests.",
            "dataset": "Synthetic labelled policy cases; not an external or production benchmark.",
        },
        "scenarios": results,
    }
    return report


def _retrieval(scenario, left_id, right_id, decision):
    claims = []
    evidence = []
    evidence_ids = []
    for side_name, claim_id, data in (
        ("left", left_id, scenario.left),
        ("right", right_id, scenario.right),
    ):
        claims.append(
            RetrievedClaimDetails(
                claim_id=claim_id,
                subject_entity_id=SUBJECT_ID,
                subject_entity_name="Riley",
                predicate="works_at",
                object_value=data.object_value.strip(),
                status=data.status,
                confidence=0.9,
                valid_from=data.valid_from,
                valid_to=data.valid_to,
                scope=data.scope,
                scope_normalization_version="scope-v1" if data.scope is not None else None,
                scope_state="unknown" if data.scope is None else "global" if not data.scope else "scoped",
            )
        )
        if data.supporting:
            item = _evidence(scenario.scenario_id, side_name, claim_id, "supporting", data.object_value)
            evidence.append(item)
            evidence_ids.append(item.evidence_id)
        if data.contradicting:
            item = _evidence(scenario.scenario_id, side_name + ":contradiction", claim_id, "contradicting", data.object_value)
            evidence.append(item)
            evidence_ids.append(item.evidence_id)

    conflict_cases = []
    if decision.outcome.value in {"conflict", "unresolved", "scope_ambiguous"}:
        conflict_type = "scope_ambiguity" if decision.outcome.value == "scope_ambiguous" else decision.outcome.value
        right_support = next(
            (
                item.evidence_id
                for item in evidence
                if item.claim_id == right_id and item.evidence_type == "supporting"
            ),
            None,
        )
        decisions = []
        case_status = "open"
        if scenario.reviewer_selection and right_support is not None:
            case_status = "resolved"
            decisions = [
                MemoryDecisionSummary(
                    decision_id=_id(scenario.scenario_id + ":decision"),
                    audit_event_id=_id(scenario.scenario_id + ":decision-audit"),
                    decision_type="accept",
                    selected_claim_id=right_id,
                    rationale="A labelled synthetic reviewer selected this stored claim.",
                    decision_method="manual_review",
                    decided_by="reviewer@example.test",
                    confidence=1.0,
                    evidence_ids=[right_support],
                    case_status_after="resolved",
                    decided_at=FIXED_SYSTEM_TIME,
                    created_at=FIXED_SYSTEM_TIME,
                )
            ]
        conflict_cases.append(
            ConflictDetails(
                conflict_id=_id(scenario.scenario_id + ":case"),
                conflict_type=conflict_type,
                status=case_status,
                severity="high",
                description=decision.reason,
                claim_ids=[left_id, right_id],
                decisions=decisions,
            )
        )
    summary = ReconciliationOutcomeSummary(
        audit_event_id=_id(scenario.scenario_id + ":audit"),
        outcome=decision.outcome.value,
        claim_ids=[left_id, right_id],
        evidence_ids=evidence_ids,
        tenant_revision=1,
        reason=decision.reason,
        object_comparison=decision.object_relation.value,
        temporal_comparison=decision.temporal_relation.value,
        conflict_case_id=conflict_cases[0].conflict_id if conflict_cases else None,
        created_at=FIXED_SYSTEM_TIME,
    )
    retrieval = MemoryRetrievalResult(
        tenant_id=TENANT_ID,
        effective_valid_time=scenario.as_of_valid_time,
        claims=claims,
        evidence=evidence,
        conflicts=conflict_cases,
        entity_matches=[],
        entity_ambiguous=scenario.entity_ambiguous,
        unsupported_claim_ids=[claim.claim_id for claim in claims if not any(item.claim_id == claim.claim_id and item.evidence_type == "supporting" for item in evidence)],
        reconciliation_outcomes=[summary],
        completeness=MemoryRetrievalCompleteness(),
    )
    return retrieval, evidence


def _evidence(scenario_id, side, claim_id, evidence_type, value):
    return EvidenceDetails(
        evidence_id=_id(f"{scenario_id}:{side}:{evidence_type}"),
        claim_id=claim_id,
        episode_id=_id(f"{scenario_id}:{side}:episode"),
        evidence_type=evidence_type,
        quote=f"Riley works at {value.strip()}.",
        confidence=0.9,
    )


def _snapshot(scenario, data, claim_id):
    return ClaimSnapshot(
        id=claim_id,
        tenant_id=TENANT_ID,
        subject_entity_id=SUBJECT_ID,
        predicate="works_at",
        object_entity_id=None,
        object_value=data.object_value,
        object_data=None,
        status=data.status,
        valid_from=data.valid_from,
        valid_to=data.valid_to,
        scope=data.scope,
    )


def _claim_value(claim_id, scenario, left_id, right_id):
    return scenario.left.object_value if claim_id == left_id else scenario.right.object_value


def _values_mentioned(answer, scenario):
    if not answer:
        return set()
    text = _normalized(answer)
    values: dict[str, str] = {}
    for claim in (scenario.left, scenario.right):
        value = claim.object_value.strip()
        values.setdefault(_normalized(value), value)
    return {normalized for normalized in values if normalized in text}


def _normalized(value):
    return " ".join(value.split()).casefold()


def _id(label):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"memorymesh-evaluation-v1:{label}")


def _rate(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = evaluate()
    rendered = json.dumps(report, indent=2, sort_keys=True)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
