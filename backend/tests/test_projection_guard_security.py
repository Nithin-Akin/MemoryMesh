from app.db.session import SessionLocal
from sqlalchemy import text


def test_projection_version_guard_has_narrow_definer_access():
    with SessionLocal() as db:
        row = db.execute(
            text(
                """
                SELECT
                    function.prosecdef,
                    owner.rolname,
                    owner.rolcanlogin,
                    owner.rolsuper,
                    owner.rolcreatedb,
                    owner.rolcreaterole,
                    has_table_privilege(
                        'memorymesh_versioned_runtime',
                        'public.tenant_history_cutovers', 'SELECT'
                    ) AS runtime_can_read_cutover_directly,
                    has_column_privilege(
                        'memorymesh_projection_guard',
                        'public.tenant_history_cutovers', 'baseline_revision', 'SELECT'
                    ) AS guard_can_read_baseline,
                    has_column_privilege(
                        'memorymesh_projection_guard',
                        'public.claim_versions', 'system_revision_from', 'SELECT'
                    ) AS guard_can_read_claim_versions,
                    has_table_privilege(
                        'memorymesh_projection_guard',
                        'public.tenant_history_events', 'SELECT'
                    ) AS guard_can_check_current_transaction,
                    has_table_privilege(
                        'memorymesh_projection_guard',
                        'public.claim_versions', 'INSERT'
                    ) AS guard_can_write_claim_versions
                FROM pg_proc AS function
                JOIN pg_roles AS owner ON owner.oid = function.proowner
                WHERE function.oid =
                    'public.memorymesh_require_projection_version()'::regprocedure
                """
            )
        ).one()

    assert row.prosecdef is True
    assert row.rolname == "memorymesh_projection_guard"
    assert row.rolcanlogin is False
    assert row.rolsuper is False
    assert row.rolcreatedb is False
    assert row.rolcreaterole is False
    assert row.runtime_can_read_cutover_directly is False
    assert row.guard_can_read_baseline is True
    assert row.guard_can_read_claim_versions is True
    assert row.guard_can_check_current_transaction is True
    assert row.guard_can_write_claim_versions is False
