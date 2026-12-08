from evaluation.scenario_dataset import EvaluationScenario, build_scenarios
from scripts.evaluate_scenarios import DATASET_VERSION, evaluate


def test_evaluation_dataset_has_sixty_or_more_validated_labelled_scenarios():
    scenarios = [EvaluationScenario.model_validate(item.model_dump()) for item in build_scenarios()]
    assert len(scenarios) == 72
    assert len({item.scenario_id for item in scenarios}) == len(scenarios)
    assert {
        "conflict",
        "temporal",
        "scope",
        "duplicate",
        "evidence",
        "reviewer_decision",
        "entity_ambiguity",
        "historical_valid_time",
    }.issubset({item.category for item in scenarios})


def test_deterministic_evaluation_report_and_baseline_comparisons():
    first = evaluate()
    second = evaluate()
    assert first == second
    assert first["dataset_version"] == DATASET_VERSION
    assert first["scenario_count"] >= 60
    assert first["metrics"]["tenant_isolation_failures"] is None
    assert first["metrics"]["historical_transaction_time_replay_correctness"] is None
    assert set(first["baseline_comparison"]) == {"append_only", "latest_write_wins"}
    assert len(first["scenarios"]) == first["scenario_count"]
