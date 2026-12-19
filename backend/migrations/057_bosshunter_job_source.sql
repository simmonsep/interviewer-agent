-- The loopback BossHunter connector imports read-only job snapshots under its own source id.
ALTER TABLE app.career_job_snapshots DROP CONSTRAINT career_job_snapshots_source_id_check;
ALTER TABLE app.career_job_snapshots ADD CONSTRAINT career_job_snapshots_source_id_check
    CHECK(source_id IN ('tme-campus','xiaomi-intern','user-jd','bosshunter-local'));
