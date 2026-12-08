"""Labels for integration scenarios evaluated against PostgreSQL services."""

from pydantic import BaseModel, ConfigDict, Field


class DatabaseEvaluationScenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario_id: str = Field(min_length=1)
    category: str = Field(
        pattern="^(tenant_isolation|historical_transaction_time|duplicate_merge|retraction)$"
    )
    expected: str = Field(min_length=1)


def build_database_scenarios() -> list[DatabaseEvaluationScenario]:
    labels = []
    for index in range(1, 7):
        suffix = f"{index:02}"
        labels.extend(
            [
                DatabaseEvaluationScenario(
                    scenario_id=f"tenant-isolation-{suffix}",
                    category="tenant_isolation",
                    expected="only authenticated tenant records and associations returned",
                ),
                DatabaseEvaluationScenario(
                    scenario_id=f"transaction-time-replay-{suffix}",
                    category="historical_transaction_time",
                    expected="revision cursor reproduces the exact earlier claim snapshot",
                ),
                DatabaseEvaluationScenario(
                    scenario_id=f"duplicate-merge-{suffix}",
                    category="duplicate_merge",
                    expected="exact identity merge preserves source and canonical provenance",
                ),
                DatabaseEvaluationScenario(
                    scenario_id=f"claim-retraction-{suffix}",
                    category="retraction",
                    expected="retraction is versioned, auditable, and retry-idempotent",
                ),
            ]
        )
    return labels
