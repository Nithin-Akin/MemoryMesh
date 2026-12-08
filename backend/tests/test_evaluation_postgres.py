import hashlib
import json
import os
from pathlib import Path

from evaluation.database_scenarios import build_database_scenarios
from evaluation.postgres_runner import evaluate_postgres_scenarios
from scripts.evaluate_scenarios import evaluate as evaluate_policy_scenarios


def test_postgres_evaluation_measures_isolation_replay_merge_and_retraction():
    policy_report = evaluate_policy_scenarios()
    database_report = evaluate_postgres_scenarios()
    labels = build_database_scenarios()
    combined_labels = {
        "policy_dataset_sha256": policy_report["dataset_sha256"],
        "postgres_scenarios": [item.model_dump(mode="json") for item in labels],
    }
    combined_hash = hashlib.sha256(
        json.dumps(combined_labels, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    report = {
        "report_version": 2,
        "dataset_version": "memorymesh-deterministic-v2",
        "dataset_sha256": combined_hash,
        "scenario_count": policy_report["scenario_count"] + database_report["scenario_count"],
        "policy_scenario_count": policy_report["scenario_count"],
        "postgres_scenario_count": database_report["scenario_count"],
        "engine": "deterministic Python policies and PostgreSQL integration services; no LLM calls",
        "metrics": {
            **policy_report["metrics"],
            **database_report["metrics"],
        },
        "baseline_comparison": policy_report["baseline_comparison"],
        "baseline_definitions": policy_report["baseline_definitions"],
        "metric_limitations": {
            "dataset": "Synthetic labelled scenarios; not an external or production benchmark.",
            "historical_replay": "Measures the exact tenant revision cursor, not commit-time wall-clock visibility.",
            "tenant_isolation": "Measures actual tenant-scoped retrieval and associated evidence/conflict expansion in PostgreSQL.",
        },
        "policy_scenarios": policy_report["scenarios"],
        "postgres_scenarios": database_report["scenarios"],
        "category_metrics": database_report["category_metrics"],
    }
    assert report["scenario_count"] >= 60
    assert report["metrics"]["tenant_isolation_failures"] == 0, database_report["scenarios"][:6]
    assert report["metrics"]["historical_transaction_time_replay_correctness"] == 1.0
    assert report["metrics"]["duplicate_merge_accuracy"] == 1.0
    assert report["metrics"]["retraction_accuracy"] == 1.0
    if path := os.environ.get("MEMORYMESH_EVALUATION_REPORT_PATH"):
        report_path = Path(path)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
