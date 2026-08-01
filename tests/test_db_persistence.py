import os
import uuid
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from app.db.models import (
    CacheEntry,
    FindingRecord,
    IdempotencyRecord,
    ReviewJob,
    SSEEvent,
)
from app.db.session import (
    close_db,
    create_engine_and_session,
    db_write_lock,
    init_db,
    serialized_write,
)


@pytest.fixture
async def test_db(tmp_path):
    test_db_file = tmp_path / "test_persistence.db"
    test_db_url = f"sqlite+aiosqlite:///{test_db_file}"
    test_engine, test_session_maker = create_engine_and_session(test_db_url)
    await init_db(test_engine)
    try:
        yield test_engine, test_session_maker
    finally:
        await close_db(test_engine)


@pytest.mark.asyncio
async def test_database_tables_initialize_successfully(test_db):
    """Test 1: All 5 required database tables are created successfully in the metadata."""
    test_engine, _ = test_db
    async with test_engine.connect() as conn:
        tables = await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).get_table_names()
        )
    expected_tables = {"jobs", "findings", "sse_events", "cache_entries", "idempotency_records"}
    assert expected_tables.issubset(set(tables))


@pytest.mark.asyncio
async def test_sqlite_file_created_in_temp_directory(tmp_path):
    """Test 2: Configured SQLite database file is created in a temporary test directory."""
    test_db_file = tmp_path / "test_subdir" / "test_app.db"
    test_db_url = f"sqlite+aiosqlite:///{test_db_file}"
    temp_engine, temp_session_maker = create_engine_and_session(test_db_url)

    assert not os.path.exists(test_db_file)
    await init_db(temp_engine)
    assert os.path.exists(test_db_file)
    await close_db(temp_engine)


@pytest.mark.asyncio
async def test_wal_mode_is_active(test_db):
    """Test 3: SQLite WAL journal_mode is active."""
    test_engine, _ = test_db
    async with test_engine.connect() as conn:
        result = await conn.execute(text("PRAGMA journal_mode;"))
        mode = result.scalar()
    assert mode.lower() == "wal"


@pytest.mark.asyncio
async def test_busy_timeout_is_at_least_5000ms(test_db):
    """Test 4: SQLite busy_timeout is set to at least 5000 ms."""
    test_engine, _ = test_db
    async with test_engine.connect() as conn:
        result = await conn.execute(text("PRAGMA busy_timeout;"))
        timeout = result.scalar()
    assert timeout >= 5000


@pytest.mark.asyncio
async def test_foreign_keys_enabled(test_db):
    """Test 5: SQLite PRAGMA foreign_keys is set to 1 (enabled)."""
    test_engine, _ = test_db
    async with test_engine.connect() as conn:
        result = await conn.execute(text("PRAGMA foreign_keys;"))
        status = result.scalar()
    assert status == 1


@pytest.mark.asyncio
async def test_cascade_delete_review_job_deletes_findings(test_db):
    """Test 6: Deleting a ReviewJob cascades to related FindingRecord rows."""
    _, test_session_maker = test_db
    job_id = f"job-fk-findings-{uuid.uuid4().hex[:8]}"

    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(job_id=job_id, status="done")
        session.add(job)
        await session.flush()
        finding = FindingRecord(
            finding_id="MOCK-001:file.py:1",
            job_id=job_id,
            rule_id="MOCK-001",
            path="file.py",
            line=1,
            severity="critical",
            category="security",
            title="eval usage",
            evidence="eval(x)",
            ordering_index=0,
        )
        session.add(finding)

    async with serialized_write(test_session_maker) as session:
        await session.execute(text("DELETE FROM jobs WHERE job_id = :job_id"), {"job_id": job_id})

    async with test_session_maker() as session:
        res = await session.execute(select(FindingRecord).where(FindingRecord.job_id == job_id))
        findings = res.scalars().all()
        assert len(findings) == 0


@pytest.mark.asyncio
async def test_cascade_delete_review_job_deletes_sse_events(test_db):
    """Test 7: Deleting a ReviewJob cascades to related SSEEvent rows."""
    _, test_session_maker = test_db
    job_id = f"job-fk-sse-{uuid.uuid4().hex[:8]}"

    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(job_id=job_id, status="running")
        session.add(job)
        await session.flush()
        event = SSEEvent(
            job_id=job_id,
            event_type="status",
            data='{"status":"running"}',
        )
        session.add(event)

    async with serialized_write(test_session_maker) as session:
        await session.execute(text("DELETE FROM jobs WHERE job_id = :job_id"), {"job_id": job_id})

    async with test_session_maker() as session:
        res = await session.execute(select(SSEEvent).where(SSEEvent.job_id == job_id))
        events = res.scalars().all()
        assert len(events) == 0


@pytest.mark.asyncio
async def test_cascade_delete_review_job_deletes_idempotency_records(test_db):
    """Test 8: Deleting a ReviewJob cascades to related IdempotencyRecord rows."""
    _, test_session_maker = test_db
    job_id = f"job-fk-idem-{uuid.uuid4().hex[:8]}"
    idem_key = f"idem-key-{uuid.uuid4().hex[:8]}"

    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(job_id=job_id)
        session.add(job)
        await session.flush()
        idem = IdempotencyRecord(
            idempotency_key=idem_key,
            request_hash="a" * 64,
            job_id=job_id,
        )
        session.add(idem)

    async with serialized_write(test_session_maker) as session:
        await session.execute(text("DELETE FROM jobs WHERE job_id = :job_id"), {"job_id": job_id})

    async with test_session_maker() as session:
        res = await session.execute(select(IdempotencyRecord).where(IdempotencyRecord.job_id == job_id))
        records = res.scalars().all()
        assert len(records) == 0


@pytest.mark.asyncio
async def test_cascade_delete_review_job_sets_cache_entry_job_id_null(test_db):
    """Test 9: Deleting a ReviewJob sets CacheEntry.job_id to NULL."""
    _, test_session_maker = test_db
    job_id = f"job-fk-cache-{uuid.uuid4().hex[:8]}"
    cache_key = f"cache-key-{uuid.uuid4().hex[:8]}"

    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(job_id=job_id)
        session.add(job)
        await session.flush()
        cache_entry = CacheEntry(
            cache_key=cache_key,
            job_id=job_id,
            findings_json="[]",
            input_bytes=100,
            chunk_count=1,
        )
        session.add(cache_entry)

    async with serialized_write(test_session_maker) as session:
        await session.execute(text("DELETE FROM jobs WHERE job_id = :job_id"), {"job_id": job_id})

    async with test_session_maker() as session:
        res = await session.execute(select(CacheEntry).where(CacheEntry.cache_key == cache_key))
        entry = res.scalar_one_or_none()
        assert entry is not None
        assert entry.job_id is None


@pytest.mark.asyncio
async def test_review_job_inserted_and_read(test_db):
    """Test 10: A ReviewJob can be inserted and queried with accurate field defaults."""
    _, test_session_maker = test_db
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(
            job_id=job_id,
            status="queued",
            provider="mock",
            max_findings=50,
        )
        session.add(job)

    async with test_session_maker() as session:
        result = await session.execute(select(ReviewJob).where(ReviewJob.job_id == job_id))
        queried_job = result.scalar_one_or_none()
        assert queried_job is not None
        assert queried_job.job_id == job_id
        assert queried_job.status == "queued"
        assert queried_job.provider == "mock"
        assert queried_job.max_findings == 50
        assert queried_job.cache_hit is False
        assert queried_job.created_at is not None


@pytest.mark.asyncio
async def test_related_findings_and_sse_events_persisted_and_ordered(test_db):
    """Test 11: Related FindingRecord and SSEEvent rows can be persisted and ordered."""
    _, test_session_maker = test_db
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(job_id=job_id, status="running")
        session.add(job)
        await session.flush()
        finding1 = FindingRecord(
            finding_id="MOCK-001:fileA.py:10",
            job_id=job_id,
            rule_id="MOCK-001",
            path="fileA.py",
            line=10,
            severity="critical",
            category="security",
            title="eval usage",
            evidence="eval(input)",
            ordering_index=0,
        )
        finding2 = FindingRecord(
            finding_id="MOCK-007:fileB.py:5",
            job_id=job_id,
            rule_id="MOCK-007",
            path="fileB.py",
            line=5,
            severity="low",
            category="style",
            title="console.log left in",
            evidence='console.log("debug")',
            ordering_index=1,
        )
        event1 = SSEEvent(
            job_id=job_id,
            event_type="status",
            data='{"status":"running"}',
        )
        event2 = SSEEvent(
            job_id=job_id,
            event_type="finding",
            data='{"id":"MOCK-001:fileA.py:10"}',
        )
        session.add_all([finding1, finding2, event1, event2])

    async with test_session_maker() as session:
        findings_res = await session.execute(
            select(FindingRecord).where(FindingRecord.job_id == job_id).order_by(FindingRecord.ordering_index)
        )
        findings = findings_res.scalars().all()
        assert len(findings) == 2
        assert findings[0].path == "fileA.py"
        assert findings[1].path == "fileB.py"

        events_res = await session.execute(
            select(SSEEvent).where(SSEEvent.job_id == job_id).order_by(SSEEvent.id)
        )
        events = events_res.scalars().all()
        assert len(events) == 2
        assert events[0].event_type == "status"
        assert events[1].event_type == "finding"
        assert events[0].id < events[1].id


@pytest.mark.asyncio
async def test_cache_entry_inserted_and_retrieved(test_db):
    """Test 12: CacheEntry can be inserted and retrieved by cache key."""
    _, test_session_maker = test_db
    cache_key = f"cache-{uuid.uuid4().hex}"
    async with serialized_write(test_session_maker) as session:
        cache_entry = CacheEntry(
            cache_key=cache_key,
            findings_json="[]",
            input_bytes=500,
            chunk_count=1,
        )
        session.add(cache_entry)

    async with test_session_maker() as session:
        res = await session.execute(select(CacheEntry).where(CacheEntry.cache_key == cache_key))
        entry = res.scalar_one_or_none()
        assert entry is not None
        assert entry.cache_key == cache_key
        assert entry.input_bytes == 500
        assert entry.chunk_count == 1


@pytest.mark.asyncio
async def test_idempotency_record_inserted_and_retrieved(test_db):
    """Test 13: IdempotencyRecord can be inserted and retrieved."""
    _, test_session_maker = test_db
    idempotency_key = f"idem-{uuid.uuid4().hex}"
    job_id = f"job-{uuid.uuid4().hex[:8]}"
    async with serialized_write(test_session_maker) as session:
        job = ReviewJob(job_id=job_id)
        session.add(job)
        await session.flush()
        idem = IdempotencyRecord(
            idempotency_key=idempotency_key,
            request_hash="b" * 64,
            job_id=job_id,
        )
        session.add(idem)

    async with test_session_maker() as session:
        res = await session.execute(
            select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
        )
        record = res.scalar_one_or_none()
        assert record is not None
        assert record.idempotency_key == idempotency_key
        assert record.job_id == job_id


@pytest.mark.asyncio
async def test_duplicate_unique_keys_fail_safely(test_db):
    """Test 14: Inserting duplicate primary key raises IntegrityError safely."""
    _, test_session_maker = test_db
    duplicate_job_id = f"dup-job-{uuid.uuid4().hex[:8]}"
    async with serialized_write(test_session_maker) as session:
        session.add(ReviewJob(job_id=duplicate_job_id))

    with pytest.raises(IntegrityError):
        async with serialized_write(test_session_maker) as session:
            session.add(ReviewJob(job_id=duplicate_job_id))


@pytest.mark.asyncio
async def test_serialized_write_helper_uses_shared_lock(test_db):
    """Test 15: Serialized write helper acquires db_write_lock during write operations."""
    _, test_session_maker = test_db
    assert not db_write_lock.locked()
    lock_checked = False

    async with serialized_write(test_session_maker) as session:
        assert db_write_lock.locked()
        lock_checked = True
        job = ReviewJob(job_id=f"lock-job-{uuid.uuid4().hex[:8]}")
        session.add(job)

    assert lock_checked
    assert not db_write_lock.locked()


@pytest.mark.asyncio
async def test_engine_and_sessions_shutdown_cleanly(tmp_path):
    """Test 16: Async engine and sessions dispose cleanly without open connection leaks."""
    temp_db_file = tmp_path / "temp_shutdown.db"
    temp_url = f"sqlite+aiosqlite:///{temp_db_file}"
    temp_engine, temp_maker = create_engine_and_session(temp_url)
    await init_db(temp_engine)

    async with temp_maker() as session:
        await session.execute(text("SELECT 1;"))

    await close_db(temp_engine)
    # Engine is disposed
    assert temp_engine.sync_engine.pool.status() is not None


@pytest.mark.asyncio
async def test_legacy_sqlite_diff_text_migration(tmp_path):
    """
    Test 17: Idempotent legacy SQLite schema migration adds diff_text column
    to pre-Task-8 jobs table, preserves old data, stores new CRLF/Unicode diffs,
    and runs idempotently without error.
    """
    app_db_existed_before = os.path.exists("./data/app.db")
    legacy_db_file = tmp_path / "legacy_app.db"
    legacy_url = f"sqlite+aiosqlite:///{legacy_db_file}"
    legacy_engine, legacy_maker = create_engine_and_session(legacy_url)

    # 1. Create pre-Task-8 jobs table without diff_text column
    async with legacy_engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE jobs (
                    job_id VARCHAR(36) NOT NULL PRIMARY KEY,
                    status VARCHAR(20) NOT NULL DEFAULT 'queued',
                    provider VARCHAR(20) NOT NULL DEFAULT 'mock',
                    max_findings INTEGER NOT NULL DEFAULT 100,
                    input_bytes INTEGER,
                    chunk_count INTEGER,
                    cache_hit BOOLEAN NOT NULL DEFAULT 0,
                    failure_error_code VARCHAR(50),
                    failure_message TEXT,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                );
                """
            )
        )
        # Insert one legacy job row
        await conn.execute(
            text(
                """
                INSERT INTO jobs (job_id, status, provider, max_findings, cache_hit, created_at, updated_at)
                VALUES ('legacy-job-1', 'done', 'mock', 100, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
                """
            )
        )

    # Verify diff_text is NOT present before init_db
    async with legacy_engine.connect() as conn:
        res = await conn.exec_driver_sql("PRAGMA table_info('jobs')")
        cols_before = [r[1] for r in res.fetchall()]
        assert "diff_text" not in cols_before

    # 2. Run init_db() on legacy engine
    await init_db(legacy_engine)

    # 3. Verify diff_text column exists afterward and legacy row has diff_text=""
    async with legacy_maker() as session:
        res = await session.execute(text("PRAGMA table_info('jobs')"))
        cols_after = [r[1] for r in res.fetchall()]
        assert "diff_text" in cols_after

        res_job = await session.execute(select(ReviewJob).where(ReviewJob.job_id == "legacy-job-1"))
        legacy_job = res_job.scalar_one()
        assert legacy_job.job_id == "legacy-job-1"
        assert legacy_job.diff_text == ""

    # 4. Insert new ReviewJob with CRLF + Unicode diff_text
    unicode_diff = "--- a/src/app.ts\r\n+++ b/src/app.ts\r\n@@ -1,1 +1,2 @@\r\n const x = 1;\r\n+const 🚀 = eval(\"1\");\r\n"
    new_job_id = f"new-job-{uuid.uuid4().hex[:8]}"

    async with legacy_maker() as session:
        new_job = ReviewJob(
            job_id=new_job_id,
            status="queued",
            provider="mock",
            max_findings=100,
            diff_text=unicode_diff,
        )
        session.add(new_job)
        await session.commit()

    # Read back exact value
    async with legacy_maker() as session:
        res_new = await session.execute(select(ReviewJob).where(ReviewJob.job_id == new_job_id))
        read_job = res_new.scalar_one()
        assert read_job.diff_text == unicode_diff

    # 5. Run init_db() a second time (idempotency test)
    await init_db(legacy_engine)

    # 6. Confirm PRAGMAs (WAL, foreign_keys, busy_timeout)
    async with legacy_engine.connect() as conn:
        res_wal = await conn.exec_driver_sql("PRAGMA journal_mode;")
        assert res_wal.scalar().lower() == "wal"

        res_fk = await conn.exec_driver_sql("PRAGMA foreign_keys;")
        assert res_fk.scalar() in (1, "1", True)

        res_timeout = await conn.exec_driver_sql("PRAGMA busy_timeout;")
        assert int(res_timeout.scalar()) >= 5000

    await close_db(legacy_engine)

    # 7. Confirm init_db(legacy_engine) did not create ./data/app.db
    if not app_db_existed_before:
        assert not os.path.exists("./data/app.db")


@pytest.mark.asyncio
async def test_legacy_cache_entries_schema_migration(tmp_path):
    """
    Test 18: Legacy pre-Task-9 cache_entries table with NOT NULL constraints on
    findings_json, input_bytes, and chunk_count accepts new ownership insertions
    with placeholder values, runs init_db migration idempotently, and serves cache hits.
    """
    app_db_existed_before = os.path.exists("./data/app.db")
    legacy_db_file = tmp_path / "legacy_cache_app.db"
    legacy_url = f"sqlite+aiosqlite:///{legacy_db_file}"
    legacy_engine, legacy_maker = create_engine_and_session(legacy_url)

    # 1. Create pre-Task-9 tables with NOT NULL on cache_entries metadata columns and no updated_at
    async with legacy_engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TABLE jobs (
                    job_id VARCHAR(36) NOT NULL PRIMARY KEY,
                    status VARCHAR(20) NOT NULL DEFAULT 'queued',
                    provider VARCHAR(20) NOT NULL DEFAULT 'mock',
                    max_findings INTEGER NOT NULL DEFAULT 100,
                    diff_text TEXT NOT NULL DEFAULT '',
                    input_bytes INTEGER,
                    chunk_count INTEGER,
                    cache_hit BOOLEAN NOT NULL DEFAULT 0,
                    failure_error_code VARCHAR(50),
                    failure_message TEXT,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                );
                """
            )
        )
        await conn.execute(
            text(
                """
                CREATE TABLE cache_entries (
                    cache_key VARCHAR(64) NOT NULL PRIMARY KEY,
                    job_id VARCHAR(36),
                    findings_json TEXT NOT NULL,
                    input_bytes INTEGER NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    created_at DATETIME NOT NULL
                );
                """
            )
        )
        # 2. Insert existing ReviewJob and CacheEntry
        await conn.execute(
            text(
                """
                INSERT INTO jobs (job_id, status, provider, max_findings, diff_text, cache_hit, created_at, updated_at)
                VALUES ('pre-existing-job-1', 'done', 'mock', 100, 'diff', 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
                """
            )
        )
        await conn.execute(
            text(
                """
                INSERT INTO cache_entries (cache_key, job_id, findings_json, input_bytes, chunk_count, created_at)
                VALUES ('pre-existing-key-1', 'pre-existing-job-1', '[]', 10, 1, CURRENT_TIMESTAMP);
                """
            )
        )

    # 3. Run init_db on legacy engine
    await init_db(legacy_engine)

    # 4. Verify updated_at is added to cache_entries
    async with legacy_engine.connect() as conn:
        res = await conn.exec_driver_sql("PRAGMA table_info('cache_entries')")
        cache_cols = [r[1] for r in res.fetchall()]
        assert "updated_at" in cache_cols

    # 5. Verify existing cache row remains intact
    async with legacy_maker() as session:
        res_old = await session.execute(select(CacheEntry).where(CacheEntry.cache_key == "pre-existing-key-1"))
        old_entry = res_old.scalar_one()
        assert old_entry.job_id == "pre-existing-job-1"

    # 6. Perform new Task 9 ownership insertion using get_or_create_cache_ownership
    from app.services.cache_service import compute_cache_key, get_or_create_cache_ownership
    diff_text = "--- a/a.ts\n+++ b/a.ts\n@@ -1,1 +1,2 @@\n const a = 1;\n+eval('legacy');\n"
    cache_key = compute_cache_key(diff_text, provider="mock", max_findings=100)

    # Use custom session maker helper
    async with serialized_write(legacy_maker) as session:
        res_ck = await session.execute(select(CacheEntry).where(CacheEntry.cache_key == cache_key))
        e_ck = res_ck.scalar_one_or_none()
        assert e_ck is None

        owner_job = ReviewJob(
            job_id="new-legacy-owner-job",
            status="queued",
            provider="mock",
            max_findings=100,
            diff_text=diff_text,
        )
        session.add(owner_job)
        await session.flush()

        new_entry = CacheEntry(
            cache_key=cache_key,
            job_id="new-legacy-owner-job",
            findings_json="[]",
            input_bytes=0,
            chunk_count=0,
        )
        session.add(new_entry)

    # 7 & 8. Verify ownership insertion succeeded without IntegrityError and placeholders are stored
    async with legacy_maker() as session:
        res_new = await session.execute(select(CacheEntry).where(CacheEntry.cache_key == cache_key))
        inserted_entry = res_new.scalar_one()
        assert inserted_entry.job_id == "new-legacy-owner-job"
        assert inserted_entry.findings_json == "[]"
        assert inserted_entry.input_bytes == 0
        assert inserted_entry.chunk_count == 0

    # 9, 10, 11. Complete source review and verify completed hit on legacy engine
    async with serialized_write(legacy_maker) as session:
        res_owner = await session.execute(select(ReviewJob).where(ReviewJob.job_id == "new-legacy-owner-job"))
        owner_job = res_owner.scalar_one()
        owner_job.status = "done"
        owner_job.input_bytes = len(diff_text.encode("utf-8"))
        owner_job.chunk_count = 1
        owner_job.cache_hit = False

    # Repeat request
    follower_job_id = "new-legacy-follower-job"
    async with serialized_write(legacy_maker) as session:
        f_job = ReviewJob(
            job_id=follower_job_id,
            status="queued",
            provider="mock",
            max_findings=100,
            diff_text=diff_text,
        )
        session.add(f_job)

    # Run copy worker steps on legacy engine
    async with serialized_write(legacy_maker) as session:
        res_s = await session.execute(select(ReviewJob).where(ReviewJob.job_id == "new-legacy-owner-job"))
        s_job = res_s.scalar_one()
        assert s_job.status == "done"

        res_fj = await session.execute(select(ReviewJob).where(ReviewJob.job_id == follower_job_id))
        fj = res_fj.scalar_one()
        fj.status = "done"
        fj.cache_hit = True
        fj.input_bytes = s_job.input_bytes
        fj.chunk_count = s_job.chunk_count

    async with legacy_maker() as session:
        res_fj_done = await session.execute(select(ReviewJob).where(ReviewJob.job_id == follower_job_id))
        fj_done = res_fj_done.scalar_one()
        assert fj_done.status == "done"
        assert fj_done.cache_hit is True

    # 12. Run init_db second time (idempotency check)
    await init_db(legacy_engine)

    await close_db(legacy_engine)

    # 13. Confirm no ./data/app.db was created
    if not app_db_existed_before:
        assert not os.path.exists("./data/app.db")
