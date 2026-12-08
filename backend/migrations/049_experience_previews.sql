CREATE TABLE app.interview_experience_previews (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
 request_id text NOT NULL,
 source_sha256 text NOT NULL,
 source_text text NOT NULL CHECK (char_length(source_text) BETWEEN 1 AND 20000),
 result jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(user_id, request_id)
);

CREATE INDEX interview_experience_previews_recent
 ON app.interview_experience_previews(user_id, created_at DESC, id DESC);
CREATE TRIGGER interview_experience_preview_immutable
 BEFORE UPDATE ON app.interview_experience_previews
 FOR EACH ROW EXECUTE FUNCTION app.career_snapshot_immutable();
GRANT SELECT, INSERT ON app.interview_experience_previews TO py_interview_app;
