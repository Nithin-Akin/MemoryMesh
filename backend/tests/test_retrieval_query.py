from datetime import UTC, datetime

import pytest

from app.services.retrieval_query import infer_as_of_valid_time


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "Where did Avery Quinn work in October 2024?",
            datetime(2024, 10, 15, 12, tzinfo=UTC),
        ),
        (
            "Where did Morgan Vale work during Jul 2022?",
            datetime(2022, 7, 15, 12, tzinfo=UTC),
        ),
        (
            "What was true as of Sept. 2025?",
            datetime(2025, 9, 15, 12, tzinfo=UTC),
        ),
    ],
)
def test_infers_representative_date_for_month_and_year(query, expected):
    assert infer_as_of_valid_time(query) == expected


@pytest.mark.parametrize(
    "query",
    [
        "Where did Morgan Vale work?",
        "What changed in October 2024 and July 2025?",
        "Where did Morgan work in 1899?",
    ],
)
def test_does_not_guess_missing_ambiguous_or_out_of_range_time(query):
    assert infer_as_of_valid_time(query) is None
