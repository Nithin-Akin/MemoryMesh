import pytest
from app.services.scope_policy import (
    ScopeRelation,
    compare_scopes,
    normalize_scope,
)


def test_scope_normalization_is_case_and_unicode_normalized():
    assert normalize_scope(
        {" ENVIRONMENT ": " ＰＲＯＤＵＣＴＩＯＮ ", "custom:Team": "Core   Platform"}
    ) == {"environment": "production", "custom:team": "core platform"}


def test_unknown_scope_is_not_global():
    assert normalize_scope(None) is None
    assert normalize_scope({}) == {}
    assert compare_scopes(None, {}) is ScopeRelation.AMBIGUOUS


def test_scope_relations_are_conservative():
    assert compare_scopes(
        {"environment": "production"}, {"environment": "production"}
    ) is ScopeRelation.SAME
    assert compare_scopes(
        {"environment": "production"}, {"environment": "staging"}
    ) is ScopeRelation.DISJOINT
    assert compare_scopes({}, {"environment": "production"}) is ScopeRelation.OVERLAPPING
    assert compare_scopes(
        {"environment": "production"}, {"project": "billing"}
    ) is ScopeRelation.AMBIGUOUS


@pytest.mark.parametrize(
    "scope",
    [
        {"unknown_dimension": "value"},
        {"environment": " "},
        {"custom:": "value"},
        {"environment": ["production", "staging"]},
    ],
)
def test_scope_rejects_unsupported_or_ambiguous_values(scope):
    with pytest.raises(ValueError):
        normalize_scope(scope)


def test_scope_rejects_keys_that_collide_after_normalization():
    with pytest.raises(ValueError, match="duplicate"):
        normalize_scope({"environment": "production", " ENVIRONMENT ": "staging"})
