"""Tests for the offer schemas."""

from schemas.job import JobBrief, JobCreate


class TestJobSchemas:
    def test_job_create(self):
        data = JobCreate(
            hash="a" * 32,
            source="jooble",
            title="Dev",
            company="ACME",
            url="https://example.com/1",
        )
        assert data.hash == "a" * 32
        assert data.remote is False
        assert data.tags == []

    def test_job_brief_from_attributes(self):
        """Test that JobBrief can be constructed from a dict (simulating ORM)."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        brief = JobBrief(
            hash="d" * 32,
            title="QA Engineer",
            company="TestCo",
            url="https://example.com/2",
            source="remotive",
            first_seen_at=now,
            is_active=True,
        )
        assert brief.title == "QA Engineer"
        assert brief.remote is False
        assert brief.tags == []
