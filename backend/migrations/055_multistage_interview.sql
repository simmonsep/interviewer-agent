-- F07Z node 1: multi-stage training process on top of the existing preparation/session chain.
--
-- The process is the business identity of one staged practice (一面 → 二面 → 三面, optional HR).
-- It never duplicates an interview: a stage attempt points at the existing preparation and the
-- existing session, and the process only owns ordering, stage state and attempt history.
-- Stage state is advanced in the same SQL transaction as the preparation/session terminal state,
-- which is why it is PostgreSQL and not the in-memory coordinator.
CREATE TABLE app.interview_process (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
 goal_id uuid NOT NULL REFERENCES app.career_goals(id) ON DELETE CASCADE,
 application_id uuid REFERENCES app.career_applications(id) ON DELETE SET NULL,
 template_version text NOT NULL DEFAULT 'ms-v1',
 history_policy text NOT NULL DEFAULT 'continuous'
   CHECK(history_policy IN ('continuous','independent')),
 status text NOT NULL DEFAULT 'ACTIVE'
   CHECK(status IN ('ACTIVE','COMPLETED','CANCELLED')),
 request_id text NOT NULL,
 request_hash text NOT NULL,
 version integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(goal_id, request_id)
);
-- One live process per goal: repeated clicks and redelivered requests resolve to the same row.
CREATE UNIQUE INDEX interview_process_active_goal_idx
 ON app.interview_process(goal_id) WHERE status='ACTIVE';

CREATE TABLE app.interview_process_stage (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 process_id uuid NOT NULL REFERENCES app.interview_process(id) ON DELETE CASCADE,
 -- Stable business id ('tech-1', 'tech-2', 'tech-3', 'hr'); never derived from the ordinal.
 stage_key text NOT NULL,
 ordinal integer NOT NULL CHECK(ordinal BETWEEN 1 AND 20),
 display_name text NOT NULL,
 assessment_type text NOT NULL
   CHECK(assessment_type IN ('technical_basics','technical_depth','business_judgement','hr')),
 status text NOT NULL DEFAULT 'PENDING'
   CHECK(status IN ('PENDING','READY','IN_PROGRESS','COMPLETED','SKIPPED','STOPPED')),
 stage_goal text,
 version integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(process_id, stage_key),
 UNIQUE(process_id, ordinal)
);

CREATE TABLE app.interview_stage_attempt (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 stage_id uuid NOT NULL REFERENCES app.interview_process_stage(id) ON DELETE CASCADE,
 attempt_no integer NOT NULL CHECK(attempt_no BETWEEN 1 AND 50),
 preparation_id uuid REFERENCES app.career_interview_preparations(id) ON DELETE SET NULL,
 session_id uuid REFERENCES app.career_interviews(id) ON DELETE SET NULL,
 business_profile_version text,
 status text NOT NULL DEFAULT 'ACTIVE'
   CHECK(status IN ('ACTIVE','COMPLETED','STOPPED','ABANDONED')),
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 completed_at timestamptz,
 UNIQUE(stage_id, attempt_no)
);
-- One preparation belongs to at most one attempt, and one session to at most one attempt.
CREATE UNIQUE INDEX interview_stage_attempt_preparation_idx
 ON app.interview_stage_attempt(preparation_id) WHERE preparation_id IS NOT NULL;
CREATE UNIQUE INDEX interview_stage_attempt_session_idx
 ON app.interview_stage_attempt(session_id) WHERE session_id IS NOT NULL;

-- The preparation freezes the stage it was prepared for; nullable for the single-session entry.
ALTER TABLE app.career_interview_preparations
 ADD COLUMN process_id uuid REFERENCES app.interview_process(id) ON DELETE SET NULL,
 ADD COLUMN stage_id uuid REFERENCES app.interview_process_stage(id) ON DELETE SET NULL,
 ADD COLUMN stage_attempt integer;

GRANT SELECT,INSERT,UPDATE,DELETE ON app.interview_process TO py_interview_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON app.interview_process_stage TO py_interview_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON app.interview_stage_attempt TO py_interview_app;
