"""Regression tests for the distributed Celery execution path in FuzzRunner.

These exercise run_job_distributed with celery_mode=False (compatibility
branch that delegates to sequential execution) so the persistence path is
covered without requiring a live Redis/Celery broker.
"""
import json

import pytest

from backend.app.core.database import get_db, utc_now
from backend.app.models.schemas import TestCaseModel
from backend.app.services.fuzz_runner import FuzzRunner


def _cases(n: int):
    return [
        TestCaseModel(
            name=f"boundary case {i}",
            method="POST",
            path="/api/echo",
            body={"msg": "x" * (i + 1)},
            dimension="boundary_values",
        )
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_distributed_fallback_persists_results_and_progress(setup_test_db):
    job_id = "job-distributed-fallback"
    db = get_db()
    with db.get_connection() as conn:
        conn.execute(
            """INSERT INTO specs (id, name, version, format, raw_spec, endpoints_summary, created_at, created_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ("spec-1", "T", "1.0.0", "json", "{}", "[]", utc_now(), "tester"),
        )
        conn.execute(
            """INSERT INTO fuzz_jobs (id, spec_id, target_base_url, status, config, total_cases, created_at, triggered_by)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (job_id, "spec-1", "http://127.0.0.1:9", "queued", json.dumps({}), 3,
             utc_now(), "tester"),
        )
        conn.commit()

    runner = FuzzRunner(target_base_url="http://127.0.0.1:9", enable_llm=False)
    results = await runner.run_job_distributed(job_id=job_id, cases=_cases(3), celery_mode=False)

    # Persistence bug used to raise NameError here (db was undefined).
    assert len(results) == 3

    with db.get_connection() as conn:
        job = conn.execute("SELECT * FROM fuzz_jobs WHERE id = ?", (job_id,)).fetchone()
        assert job["status"] == "completed"
        assert job["total_cases"] == 3
        assert job["passed_cases"] + job["findings_count"] == 3
        stored = conn.execute(
            "SELECT COUNT(*) AS c FROM test_results WHERE job_id = ?", (job_id,)
        ).fetchone()["c"]
        assert stored == 3


@pytest.mark.asyncio
async def test_distributed_requires_known_job(setup_test_db):
    runner = FuzzRunner(target_base_url="http://127.0.0.1:9")
    # Unknown job id: sequential path must not crash the caller's transaction.
    results = await runner.run_job_distributed(job_id="missing-job", cases=_cases(1), celery_mode=False)
    assert len(results) == 1
