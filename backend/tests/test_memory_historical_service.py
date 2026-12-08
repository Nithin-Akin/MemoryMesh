import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Event
from time import monotonic

import pytest
from app.api.deps import get_current_tenant, require_tenant_history_writes_enabled
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import ClaimVersion, MemoryDecisionVersion, TenantHistoryClock
from app.models.history_cutover import TenantHistoryCutover
from app.models.tenant import Tenant
from app.schemas.conflicts import ConflictDecisionRequest
from app.schemas.memory import MemoryQueryRequest
from app.services.conflict_resolution_service import record_conflict_decision
from app.services.history_cutover_service import begin_tenant_history_cutover
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_historical_service import (
    HistoricalRevisionError,
    retrieve_historical_memories,
)
from app.services.memory_retrieval_service import retrieve_memories
from app.services.reconciliation_service import reconcile_new_claims
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import (
    stage_claim_version,
    stage_conflict_case_version,
)
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


def _request(**values):
    return MemoryQueryRequest(
        query="Where does Casey work?",
        entity_name="Casey Historical Subject",
        entity_type="person",
        predicate="works at",
        **values,
    )


def _retrieve(tenant_id, request):
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        Session(bind=conn, expire_on_commit=False) as db,
        db.begin(),
    ):
        return retrieve_historical_memories(db, tenant_id, request)


def _runtime_role_exists() -> bool:
    with engine.connect() as db:
        return bool(
            db.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_roles "
                    "WHERE rolname = 'memorymesh_versioned_runtime')"
                )
            )
        )


def test_historical_read_works_as_restricted_runtime_role():
    if not _runtime_role_exists():
        pytest.skip("isolated PostgreSQL cluster has no restricted runtime role")

    tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Restricted history", slug=f"restricted-{tenant_id.hex}"))

    with engine.connect() as connection:
        privileges = connection.execute(
            text(
                "SELECT has_table_privilege('memorymesh_versioned_runtime', "
                "'tenant_history_cutovers', 'SELECT'), "
                "has_table_privilege('memorymesh_versioned_runtime', "
                "'tenant_history_cutovers', 'UPDATE'), "
                "has_function_privilege('memorymesh_versioned_runtime', "
                "'public.memorymesh_lock_history_cutover_for_read(uuid)', 'EXECUTE')"
            )
        ).one()
    assert privileges == (False, False, True)

    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        conn.begin(),
    ):
        conn.execute(text("SET SESSION AUTHORIZATION memorymesh_versioned_runtime"))
        with Session(bind=conn, expire_on_commit=False) as db, db.begin():
            result = retrieve_historical_memories(
                db, tenant_id, _request(known_as_of_revision=0)
            )
            require_tenant_history_writes_enabled(db, Tenant(id=tenant_id))
        conn.execute(text("RESET SESSION AUTHORIZATION"))
    assert result.known_as_of_revision == 0
    assert result.claims == []
    assert result.historical_coverage_complete


def test_history_gate_owner_is_dedicated_and_runtime_cannot_assume_it():
    owner_name = "memorymesh_history_gate_owner"
    with engine.connect() as connection:
        state = connection.execute(
            text(
                """
                SELECT owner.rolcanlogin, owner.rolsuper, owner.rolcreatedb,
                       owner.rolcreaterole, NOT owner.rolinherit,
                       pg_has_role('memorymesh_versioned_runtime', owner.oid, 'MEMBER'),
                       pg_has_role('memorymesh_versioned_runtime', owner.oid, 'USAGE'),
                       EXISTS (SELECT 1 FROM pg_database d WHERE d.datdba = owner.oid),
                       EXISTS (
                           SELECT 1 FROM pg_class c
                           WHERE c.relowner = owner.oid
                             AND c.relnamespace = 'public'::regnamespace
                       ),
                       has_table_privilege(owner.oid,
                           'public.tenant_history_cutovers', 'UPDATE'),
                       has_column_privilege(owner.oid,
                           'public.tenant_history_cutovers', 'tenant_id', 'UPDATE'),
                       has_column_privilege(owner.oid,
                           'public.tenant_history_cutovers', 'status', 'UPDATE'),
                       has_column_privilege(owner.oid,
                           'public.tenant_history_cutovers', 'tenant_id', 'SELECT'),
                       has_column_privilege(owner.oid,
                           'public.tenant_history_cutovers', 'status', 'SELECT'),
                       has_function_privilege(
                           'memorymesh_versioned_runtime',
                           'public.memorymesh_lock_history_cutover_for_read(uuid)',
                           'EXECUTE'
                       ),
                       has_table_privilege('memorymesh_versioned_runtime',
                           'public.tenant_history_cutovers', 'UPDATE')
                FROM pg_roles owner
                WHERE owner.rolname = :owner_name
                """
            ),
            {"owner_name": owner_name},
        ).one()
    assert state == (
        False, False, False, False, True,
        False, False, False, False,
        False, False, True, True, True,
        True, False,
    )

    with engine.connect() as connection, connection.begin():
        connection.execute(text("SET SESSION AUTHORIZATION memorymesh_versioned_runtime"))
        savepoint = connection.begin_nested()
        with pytest.raises(DBAPIError):
            connection.execute(text(f"SET ROLE {owner_name}"))
        savepoint.rollback()
        savepoint = connection.begin_nested()
        with pytest.raises(DBAPIError):
            connection.execute(
                text(
                    "UPDATE public.tenant_history_cutovers SET status = status "
                    "WHERE false"
                )
            )
        savepoint.rollback()
        connection.execute(text("RESET SESSION AUTHORIZATION"))


def test_restricted_historical_read_holds_gate_against_concurrent_cutover():
    if not _runtime_role_exists():
        pytest.skip("isolated PostgreSQL cluster has no restricted runtime role")

    tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Concurrent history", slug=f"concurrent-{tenant_id.hex}"))

    reader_ready = Event()
    release_reader = Event()
    writer_started = Event()
    writer_done = Event()
    worker_errors: list[BaseException] = []
    backend_ids: dict[str, int] = {}

    def reader() -> None:
        try:
            with (
                engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
                conn.begin(),
            ):
                conn.execute(text("SET LOCAL ROLE memorymesh_versioned_runtime"))
                with Session(bind=conn, expire_on_commit=False) as db:
                    with db.begin():
                        retrieve_historical_memories(
                            db, tenant_id, _request(known_as_of_revision=0)
                        )
                    backend_ids["reader"] = db.scalar(text("SELECT pg_backend_pid()"))
                    reader_ready.set()
                    if not release_reader.wait(10):
                        raise TimeoutError("test did not release the historical reader")
        except BaseException as error:  # noqa: BLE001 - propagate worker assertion failures
            worker_errors.append(error)
            reader_ready.set()

    def cutover_writer() -> None:
        try:
            with SessionLocal.begin() as db:
                backend_ids["writer"] = db.scalar(text("SELECT pg_backend_pid()"))
                writer_started.set()
                begin_tenant_history_cutover(db, tenant_id)
            writer_done.set()
        except BaseException as error:  # noqa: BLE001 - propagate worker assertion failures
            worker_errors.append(error)
            writer_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        reader_future = pool.submit(reader)
        assert reader_ready.wait(5)
        writer_future = pool.submit(cutover_writer)
        try:
            assert writer_started.wait(5)
            deadline = monotonic() + 5
            observed_blocker = False
            while monotonic() < deadline and not writer_done.is_set():
                with engine.connect() as observer:
                    blockers = observer.scalar(
                        text("SELECT pg_blocking_pids(:pid)"),
                        {"pid": backend_ids["writer"]},
                    )
                if backend_ids.get("reader") in blockers:
                    observed_blocker = True
                    break
                Event().wait(0.01)
            assert observed_blocker, (
                "cutover writer was not blocked by the read gate; "
                f"writer_done={writer_done.is_set()}, errors={worker_errors}"
            )
            assert not writer_done.is_set()
        finally:
            release_reader.set()
        assert writer_done.wait(5)
        reader_future.result(timeout=5)
        writer_future.result(timeout=5)

    assert not worker_errors
    with SessionLocal() as db:
        gate = db.get(TenantHistoryCutover, tenant_id)
        assert gate is not None and gate.status == "fenced"


def test_revision_cursor_replays_claim_status_and_evidence_version():
    tenant_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    evidence_id = uuid.uuid4()
    valid_from = datetime(2020, 1, 1, tzinfo=UTC)
    valid_to = datetime(2030, 1, 1, tzinfo=UTC)

    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Historical query", slug=f"hist-{tenant_id.hex}"))
        db.flush()
        first_assignment = allocate_tenant_revision(db, tenant_id, "claim_created")
        db.add(
            Entity(
                id=subject_id,
                tenant_id=tenant_id,
                name="Casey Historical Subject",
                normalized_name="casey historical subject",
                entity_type="person",
                metadata_json={},
            )
        )
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="test",
                content="Casey Historical Subject works at Acme.",
                metadata_json={},
            )
        )
        db.flush()
        claim = Claim(
            id=claim_id,
            tenant_id=tenant_id,
            subject_entity_id=subject_id,
            predicate="works_at",
            object_value="Acme",
            status="pending",
            confidence=0.9,
            valid_from=valid_from,
            valid_to=valid_to,
            scope={},
            scope_normalization_version="scope-v1",
        )
        db.add(claim)
        db.flush()
        db.add(
            Evidence(
                id=evidence_id,
                tenant_id=tenant_id,
                claim_id=claim_id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote="Casey Historical Subject works at Acme.",
                confidence=0.9,
                extraction_metadata={},
            )
        )
        stage_claim_version(db, claim)

    with SessionLocal.begin() as db:
        claim = db.scalar(
            select(Claim).where(Claim.tenant_id == tenant_id, Claim.id == claim_id)
        )
        assert claim is not None
        claim.status = "accepted"
        second_assignment = allocate_tenant_revision(db, tenant_id, "claim_accepted")
        stage_claim_version(db, claim)

    before = _retrieve(
        tenant_id,
        _request(known_as_of_revision=first_assignment.revision),
    )
    after = _retrieve(
        tenant_id,
        _request(known_as_of_revision=second_assignment.revision),
    )
    timestamp_result = _retrieve(
        tenant_id,
        _request(known_as_of=second_assignment.system_timestamp),
    )

    assert before.known_as_of_revision == first_assignment.revision
    assert before.resolved_system_timestamp == first_assignment.system_timestamp
    assert before.claims[0].status == "pending"
    assert before.evidence[0].evidence_id == evidence_id
    assert after.claims[0].status == "accepted"
    assert after.known_as_of_revision == second_assignment.revision
    assert timestamp_result.known_as_of_revision == second_assignment.revision
    assert after.historical_coverage_complete
    assert not after.completeness.historical_coverage_incomplete

    request = _request(known_as_of_revision=first_assignment.revision)
    answer = decide_memory_answer(request, before, before.effective_valid_time)
    assert answer.status == "QUALIFIED_ANSWER", answer.reason
    assert answer.known_as_of_revision == first_assignment.revision

    tenant = Tenant(
        id=tenant_id, name="Historical query", slug=f"hist-{tenant_id.hex}"
    )
    prior_override = app.dependency_overrides.get(get_current_tenant)
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        client = TestClient(app)
        response = client.post(
            "/api/v1/memories/query",
            json={
                "query": "Where does Casey work?",
                "entity_name": "Casey Historical Subject",
                "entity_type": "person",
                "predicate": "works at",
                "known_as_of_revision": first_assignment.revision,
            },
        )
        inconsistent = client.post(
            "/api/v1/memories/query",
            json={
                "query": "Where does Casey work?",
                "entity_name": "Casey Historical Subject",
                "entity_type": "person",
                "predicate": "works at",
                "known_as_of": "2020-01-01T00:00:00Z",
                "known_as_of_revision": second_assignment.revision,
            },
        )
    finally:
        if prior_override is None:
            app.dependency_overrides.pop(get_current_tenant, None)
        else:
            app.dependency_overrides[get_current_tenant] = prior_override
    assert response.status_code == 200
    assert response.json()["known_as_of_revision"] == first_assignment.revision
    assert response.json()["claims"][0]["status"] == "pending"
    assert inconsistent.status_code == 422


def test_unrelated_legacy_rows_do_not_make_historical_query_incomplete():
    tenant_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Legacy gap", slug=f"legacy-gap-{tenant_id.hex}"))
        db.flush()
        db.add(
            Entity(
                id=subject_id,
                tenant_id=tenant_id,
                name="Casey Historical Subject",
                normalized_name="casey historical subject",
                entity_type="person",
                metadata_json={},
            )
        )
        db.flush()
        assignment = allocate_tenant_revision(db, tenant_id, "claim_created")
        claim = Claim(
            id=claim_id,
            tenant_id=tenant_id,
            subject_entity_id=subject_id,
            predicate="works_at",
            object_value="Acme",
            status="pending",
            confidence=0.9,
            scope={},
            scope_normalization_version="scope-v1",
            valid_from=datetime(2020, 1, 1, tzinfo=UTC),
            valid_to=datetime(2030, 1, 1, tzinfo=UTC),
        )
        db.add(claim)
        db.flush()
        stage_claim_version(db, claim)
        # This old projection row cannot match the requested predicate.
        db.add(
            Claim(
                tenant_id=tenant_id,
                subject_entity_id=subject_id,
                predicate="prefers",
                object_value="coffee",
                status="pending",
                confidence=0.7,
            )
        )
        # A legacy event with no affected claim ID is likewise unrelated.
        db.add(
            AuditEvent(
                tenant_id=tenant_id,
                tenant_revision=None,
                actor="legacy-import",
                action="legacy_import_completed",
                resource_type="migration",
                resource_id=uuid.uuid4(),
                description="Unrelated legacy import",
                event_metadata={},
            )
        )

    request = _request(
        as_of_valid_time=datetime(2026, 12, 7, tzinfo=UTC),
        known_as_of_revision=assignment.revision,
    )
    historical = _retrieve(tenant_id, request)

    assert [item.claim_id for item in historical.claims] == [claim_id], (
        historical.candidate_count,
        historical.candidate_channels,
        historical.temporal_excluded_count,
        historical.entity_matches,
        historical
    )
    assert historical.historical_coverage_complete
    assert historical.completeness.is_complete


def test_legacy_claim_without_any_version_marks_snapshot_incomplete():
    tenant_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Legacy history", slug=f"legacy-{tenant_id.hex}"))
        db.flush()
        assignment = allocate_tenant_revision(db, tenant_id, "legacy_state")
        db.add(
            Entity(
                id=subject_id,
                tenant_id=tenant_id,
                name="Casey Historical Subject",
                normalized_name="casey historical subject",
                entity_type="person",
                metadata_json={},
            )
        )
        db.flush()
        db.add(
            Claim(
                tenant_id=tenant_id,
                subject_entity_id=subject_id,
                predicate="works_at",
                object_value="Old record",
                status="accepted",
                confidence=0.9,
                scope={},
                scope_normalization_version="scope-v1",
            )
        )
        db.add(
            AuditEvent(
                tenant_id=tenant_id,
                tenant_revision=assignment.revision,
                actor="test",
                action="legacy_write",
                resource_type="claim",
                description="Legacy state without snapshot",
                event_metadata={},
            )
        )

    result = _retrieve(
        tenant_id,
        _request(known_as_of_revision=assignment.revision),
    )
    answer = decide_memory_answer(
        _request(known_as_of_revision=assignment.revision),
        result,
        result.effective_valid_time,
    )

    assert result.completeness.historical_coverage_incomplete
    assert not result.historical_coverage_complete
    assert answer.status == "ABSTAIN"
    assert "retrieval_incomplete" in answer.reason


def test_alex_questions_return_matching_current_and_historical_claims_and_evidence():
    tenant_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    episode_text = (
        "Alex Morgan is leading a customer analytics project at Northstar Labs. "
        "The project uses Python, PostgreSQL and Apache Airflow. "
        "The team started working on the project in September 2025. "
        "Alex collaborates with a team of four engineers."
    )
    entity_specs = (
        ("Alex Morgan", "alex morgan", "person"),
        ("The project", "the project", "concept"),
        ("The team", "the team", "organization"),
    )
    entities = {
        normalized: Entity(
            tenant_id=tenant_id,
            name=name,
            normalized_name=normalized,
            entity_type=entity_type,
            metadata_json={},
        )
        for name, normalized, entity_type in entity_specs
    }
    entity_ids = {
        normalized: uuid.uuid4() for _name, normalized, _type in entity_specs
    }
    claims_data = (
        (
            "alex morgan",
            "leads",
            "customer analytics project",
            "Alex Morgan is leading a customer analytics project at Northstar Labs.",
        ),
        (
            "the project",
            "uses",
            "Python",
            "The project uses Python, PostgreSQL and Apache Airflow.",
        ),
        (
            "the project",
            "uses",
            "PostgreSQL",
            "The project uses Python, PostgreSQL and Apache Airflow.",
        ),
        (
            "the project",
            "uses",
            "Apache Airflow",
            "The project uses Python, PostgreSQL and Apache Airflow.",
        ),
        (
            "the team",
            "started_working_on_the_project_in",
            "September 2025",
            "The team started working on the project in September 2025.",
        ),
        (
            "alex morgan",
            "collaborates_with",
            "a team of four engineers",
            "Alex collaborates with a team of four engineers.",
        ),
        (
            "alex morgan",
            "prefers",
            "remote work",
            "Alex Morgan prefers remote work.",
        ),
    )
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Alex historical", slug=f"alex-hist-{tenant_id.hex}"))
        db.flush()
        for normalized, entity in entities.items():
            entity.id = entity_ids[normalized]
            db.add(entity)
        db.flush()
        episode = Episode(
            id=episode_id,
            tenant_id=tenant_id,
            source="test",
            content=episode_text,
            metadata_json={},
        )
        db.add(episode)
        db.flush()
        claims = []
        for subject_key, predicate, object_value, quote in claims_data:
            claim_item = Claim(
                tenant_id=tenant_id,
                subject_entity_id=entity_ids[subject_key],
                predicate=predicate,
                object_value=object_value,
                object_entity_id=None,
                object_data=None,
                status="pending",
                confidence=0.8,
                valid_from=None,
                valid_to=None,
                scope=None,
                scope_normalization_version=None,
            )
            db.add(claim_item)
            db.flush()
            db.add(
                Evidence(
                    tenant_id=tenant_id,
                    claim_id=claim_item.id,
                    episode_id=episode_id,
                    evidence_type="supporting",
                    quote=quote,
                    confidence=0.9,
                    extraction_metadata={},
                )
            )
            claims.append(claim_item)
        reconcile_new_claims(db, tenant_id, claims)

    questions = (
        (
            "Which technologies does Alex Morgan use in the customer analytics project?",
            {"Python", "PostgreSQL", "Apache Airflow"},
        ),
        (
            "When did the team start working on the project?",
            {"September 2025"},
        ),
        (
            "How many engineers collaborate with Alex?",
            {"a team of four engineers"},
        ),
    )
    with SessionLocal() as db:
        revision = db.get(TenantHistoryClock, tenant_id).revision

    for question_text, expected_values in questions:
        request = MemoryQueryRequest(query=question_text, limit=10)
        with SessionLocal() as db:
            current = retrieve_memories(db, tenant_id, request)
        historical = _retrieve(
            tenant_id,
            MemoryQueryRequest(
                query=question_text,
                limit=10,
                known_as_of_revision=revision,
            ),
        )
        current_response = decide_memory_answer(
            request, current, current.effective_valid_time
        )
        historical_request = MemoryQueryRequest(
            query=question_text,
            limit=10,
            known_as_of_revision=revision,
        )
        historical_response = decide_memory_answer(
            historical_request, historical, historical.effective_valid_time
        )

        assert {item.object_value for item in current.claims} == expected_values
        assert {item.object_value for item in historical.claims} == expected_values
        assert current_response.status == "QUALIFIED_ANSWER"
        assert historical_response.status == "QUALIFIED_ANSWER"
        assert all(value in current_response.answer for value in expected_values)
        assert all(value in historical_response.answer for value in expected_values)
        assert {item.episode_id for item in current.evidence} == {episode_id}
        assert {item.episode_id for item in historical.evidence} == {episode_id}
        assert current.candidate_count == len(expected_values)
        assert historical.candidate_count == len(expected_values)
        assert len(current_response.claims) == len(expected_values)
        assert historical_response.returned_claim_count == len(expected_values)
        assert historical.known_as_of_revision == revision
        assert historical.historical_coverage_complete
        assert current.completeness.is_complete
        assert historical.completeness.is_complete

    tech_request = MemoryQueryRequest(
        query=questions[0][0],
        limit=10,
        as_of_valid_time=datetime(2025, 10, 1, tzinfo=UTC),
    )
    with SessionLocal() as db:
        valid_time_current = retrieve_memories(db, tenant_id, tech_request)
    valid_time_historical = _retrieve(
        tenant_id,
        MemoryQueryRequest(
            query=questions[0][0],
            limit=10,
            as_of_valid_time=datetime(2025, 10, 1, tzinfo=UTC),
            known_as_of_revision=revision,
        ),
    )
    assert {item.object_value for item in valid_time_current.claims} == questions[0][1]
    assert {item.object_value for item in valid_time_historical.claims} == questions[0][1]

    # The preference is relevant to a broad preference question, but cannot
    # answer a colour question. Exercise the common policy for current and
    # transaction-time historical candidate sets.
    color_question = "What is Alex Morgan's favorite color?"
    color_request = MemoryQueryRequest(query=color_question, limit=10)
    with SessionLocal() as db:
        current_color = retrieve_memories(db, tenant_id, color_request)
    historical_color_request = MemoryQueryRequest(
        query=color_question,
        limit=10,
        known_as_of_revision=revision,
    )
    historical_color = _retrieve(tenant_id, historical_color_request)
    current_color_answer = decide_memory_answer(
        color_request, current_color, current_color.effective_valid_time
    )
    historical_color_answer = decide_memory_answer(
        historical_color_request,
        historical_color,
        historical_color.effective_valid_time,
    )

    for result, answer in (
        (current_color, current_color_answer),
        (historical_color, historical_color_answer),
    ):
        assert {item.object_value for item in result.claims} == {"remote work"}
        assert {item.predicate for item in result.claims} == {"prefers"}
        assert len(result.evidence) == 1
        assert result.evidence[0].quote == "Alex Morgan prefers remote work."
        assert result.candidate_count == 1
        assert result.completeness.is_complete
        assert answer.status == "ABSTAIN"
        assert answer.answer is None
        assert answer.reason.startswith("no_answerable_candidates:")


def test_historical_conflict_and_reviewer_decision_are_revision_consistent():
    tenant_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    episode_ids = [uuid.uuid4(), uuid.uuid4()]
    claim_ids = [uuid.uuid4(), uuid.uuid4()]
    evidence_ids = [uuid.uuid4(), uuid.uuid4()]
    case_id = uuid.uuid4()
    start = datetime(2024, 1, 1, tzinfo=UTC)
    end = datetime(2026, 1, 1, tzinfo=UTC)

    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Historical conflict", slug=f"hist-conflict-{tenant_id.hex}"))
        db.flush()
        allocate_tenant_revision(db, tenant_id, "conflict_created")
        subject = Entity(
            id=subject_id,
            tenant_id=tenant_id,
            name="Casey Historical Subject",
            normalized_name="casey historical subject",
            entity_type="person",
            metadata_json={},
        )
        db.add(subject)
        db.add_all(
            [
                Episode(
                    id=episode_ids[0],
                    tenant_id=tenant_id,
                    source="test",
                    content="Casey Historical Subject works at Acme.",
                    metadata_json={},
                ),
                Episode(
                    id=episode_ids[1],
                    tenant_id=tenant_id,
                    source="test",
                    content="Casey Historical Subject works at Globex.",
                    metadata_json={},
                ),
            ]
        )
        db.flush()
        claims = [
            Claim(
                id=claim_ids[0], tenant_id=tenant_id, subject_entity_id=subject_id,
                predicate="works_at", object_value="Acme", status="disputed",
                confidence=0.8, valid_from=start, valid_to=end, scope={},
                scope_normalization_version="scope-v1",
            ),
            Claim(
                id=claim_ids[1], tenant_id=tenant_id, subject_entity_id=subject_id,
                predicate="works_at", object_value="Globex", status="disputed",
                confidence=0.8, valid_from=start, valid_to=end, scope={},
                scope_normalization_version="scope-v1",
            ),
        ]
        db.add_all(claims)
        db.flush()
        for index, (claim, value) in enumerate(zip(claims, ("Acme", "Globex"), strict=True)):
            db.add(
                Evidence(
                    id=evidence_ids[index], tenant_id=tenant_id, claim_id=claim.id,
                    episode_id=episode_ids[index], evidence_type="supporting",
                    quote=f"Casey Historical Subject works at {value}.",
                    confidence=0.9, extraction_metadata={},
                )
            )
            stage_claim_version(db, claim)
        case = ConflictCase(
            id=case_id, tenant_id=tenant_id, conflict_type="value_mismatch",
            description="Different employers are stored.", status="open", severity="high",
            details={"claim_ids": [str(item) for item in claim_ids]},
        )
        db.add(case)
        db.flush()
        db.execute(
            conflict_case_claims.insert(),
            [
                {"tenant_id": tenant_id, "conflict_case_id": case_id, "claim_id": claim_id}
                for claim_id in claim_ids
            ],
        )
        stage_conflict_case_version(db, case)

    with SessionLocal.begin() as db:
        initial_revision = db.scalar(
            select(ClaimVersion.system_revision_from).where(
                ClaimVersion.tenant_id == tenant_id, ClaimVersion.claim_id == claim_ids[0]
            )
        )
        response = record_conflict_decision(
            db,
            tenant_id,
            case_id,
            ConflictDecisionRequest(
                expected_case_version_no=1,
                decision_type="accept",
                selected_claim_id=claim_ids[0],
                rationale="Reviewer selected the Acme record.",
                supporting_evidence_ids=[evidence_ids[0]],
            ),
            f"historical-{tenant_id.hex}",
            actor_id="reviewer-test",
        )
        decision_id = response.decision.id
    with SessionLocal() as db:
        decision_revision_number = db.scalar(
            select(MemoryDecisionVersion.system_revision_from).where(
                MemoryDecisionVersion.tenant_id == tenant_id,
                MemoryDecisionVersion.decision_id == decision_id,
            )
        )

    before_request = _request(known_as_of_revision=initial_revision, limit=1)
    before = _retrieve(tenant_id, before_request)
    after = _retrieve(tenant_id, _request(known_as_of_revision=decision_revision_number))

    assert len(before.claims) == 2
    assert before.candidate_count == 2
    assert before.completeness.candidates_truncated
    assert len(before.evidence) == 2
    assert {item.evidence_id for item in before.evidence} == set(evidence_ids)
    assert len(before.conflicts) == 1
    assert before.conflicts[0].status == "open"
    assert before.conflicts[0].decisions == []
    assert {claim.status for claim in before.claims} == {"disputed"}
    assert len(after.claims) == 2
    assert after.conflicts[0].status == "resolved"
    assert len(after.conflicts[0].decisions) == 1
    decision = after.conflicts[0].decisions[0]
    assert decision.decision_id == decision_id
    assert decision.audit_event_id is not None
    assert decision.selected_claim_id == claim_ids[0]
    assert decision.evidence_ids == [evidence_ids[0]]
    assert after.claims[0].status == "accepted" or after.claims[1].status == "accepted"
    before_response = decide_memory_answer(
        before_request, before, before.effective_valid_time
    )
    assert before_response.candidate_count == 2
    assert before_response.returned_claim_count == 2


def test_historical_candidate_counts_include_temporally_excluded_but_not_unmatched():
    tenant_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Historical counts", slug=f"counts-{tenant_id.hex}"))
        db.flush()
        db.add(
            Entity(
                id=subject_id,
                tenant_id=tenant_id,
                name="Casey Historical Subject",
                normalized_name="casey historical subject",
                entity_type="person",
                metadata_json={},
            )
        )
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="test",
                content="Casey works at FutureCo in 2027.",
                metadata_json={},
            )
        )
        db.flush()
        claim = Claim(
            id=claim_id,
            tenant_id=tenant_id,
            subject_entity_id=subject_id,
            predicate="works_at",
            object_value="FutureCo",
            status="pending",
            confidence=0.8,
            valid_from=datetime(2027, 1, 1, tzinfo=UTC),
            valid_to=datetime(2028, 1, 1, tzinfo=UTC),
            scope={},
            scope_normalization_version="scope-v1",
        )
        db.add(claim)
        db.flush()
        db.add(
            Evidence(
                tenant_id=tenant_id,
                claim_id=claim_id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote="Casey works at FutureCo in 2027.",
                confidence=0.9,
                extraction_metadata={},
            )
        )
        assignment = allocate_tenant_revision(db, tenant_id, "future_claim")
        stage_claim_version(db, claim)

    temporal_request = MemoryQueryRequest(
        query="Where does Casey work?",
        entity_name="Casey Historical Subject",
        entity_type="person",
        predicate="works_at",
        as_of_valid_time=datetime(2026, 7, 1, tzinfo=UTC),
        known_as_of_revision=assignment.revision,
    )
    temporal_result = _retrieve(tenant_id, temporal_request)
    temporal_response = decide_memory_answer(
        temporal_request, temporal_result, temporal_result.effective_valid_time
    )
    assert temporal_result.candidate_count == 1
    assert temporal_result.temporal_excluded_count == 1
    assert temporal_result.claims == []
    assert temporal_response.returned_claim_count == 0
    assert temporal_response.reason.startswith("no_temporally_eligible_memory:")

    unmatched_request = MemoryQueryRequest(
        query="Where does Casey work?",
        entity_name="Unmatched Historical Subject",
        entity_type="person",
        predicate="works_at",
        known_as_of_revision=assignment.revision,
    )
    unmatched_result = _retrieve(tenant_id, unmatched_request)
    unmatched_response = decide_memory_answer(
        unmatched_request, unmatched_result, unmatched_result.effective_valid_time
    )
    assert unmatched_result.candidate_count == 0
    assert unmatched_result.temporal_excluded_count == 0
    assert unmatched_response.returned_claim_count == 0
    assert unmatched_response.reason.startswith("no_relevant_candidates:")


def test_revision_cursor_cannot_advance_past_request_timestamp():
    tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Cursor check", slug=f"cursor-{tenant_id.hex}"))
        db.flush()
        first = allocate_tenant_revision(db, tenant_id, "first")
    with SessionLocal.begin() as db:
        second = allocate_tenant_revision(db, tenant_id, "second")

    with pytest.raises(HistoricalRevisionError, match="later than known_as_of"):
        _retrieve(
            tenant_id,
            MemoryQueryRequest(
                query="Any fact?",
                known_as_of=first.system_timestamp,
                known_as_of_revision=second.revision,
            ),
        )

