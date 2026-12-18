-- Node 2: versioned company/department business profile, frozen into a preparation.
--
-- The profile is derived (never hand-written) from the goal's archived job snapshot and the
-- account's public sources. It is stored once per goal and content hash, so two identical
-- preparations share one version and an opened session can point at exactly what it used.
ALTER TABLE app.interview_public_sources ADD COLUMN department text;

CREATE TABLE app.business_profile (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 goal_id uuid NOT NULL REFERENCES app.career_goals(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
 version integer NOT NULL CHECK(version >= 1),
 schema_version text NOT NULL,
 content jsonb NOT NULL,
 content_sha256 text NOT NULL CHECK(content_sha256 ~ '^[a-f0-9]{64}$'),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(goal_id, content_sha256),
 UNIQUE(goal_id, version)
);
CREATE INDEX business_profile_goal_idx ON app.business_profile(goal_id, version DESC);
GRANT SELECT,INSERT,UPDATE,DELETE ON app.business_profile TO py_interview_app;
