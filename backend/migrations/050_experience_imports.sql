ALTER TABLE app.interview_experience_previews ADD UNIQUE (id, user_id);

CREATE TABLE app.interview_experience_imports (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 user_id uuid NOT NULL,
 preview_id uuid NOT NULL,
 source_sha256 text NOT NULL,
 selection_sha256 text NOT NULL,
 result jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE (id, user_id),
 UNIQUE (user_id, source_sha256, selection_sha256),
 FOREIGN KEY (preview_id, user_id)
  REFERENCES app.interview_experience_previews (id, user_id) ON DELETE CASCADE
);

CREATE TABLE app.interview_experience_import_requests (
 user_id uuid NOT NULL,
 request_id text NOT NULL,
 request_hash text NOT NULL,
 preview_id uuid NOT NULL,
 import_id uuid NOT NULL,
 PRIMARY KEY (user_id, request_id),
 FOREIGN KEY (preview_id, user_id)
  REFERENCES app.interview_experience_previews (id, user_id) ON DELETE CASCADE,
 FOREIGN KEY (import_id, user_id)
  REFERENCES app.interview_experience_imports (id, user_id) ON DELETE CASCADE
);
CREATE INDEX interview_experience_import_requests_preview
 ON app.interview_experience_import_requests (preview_id, user_id);

CREATE TRIGGER interview_experience_import_immutable
 BEFORE UPDATE ON app.interview_experience_imports
 FOR EACH ROW EXECUTE FUNCTION app.career_snapshot_immutable();
CREATE TRIGGER interview_experience_import_request_immutable
 BEFORE UPDATE ON app.interview_experience_import_requests
 FOR EACH ROW EXECUTE FUNCTION app.career_snapshot_immutable();
GRANT SELECT, INSERT ON app.interview_experience_imports, app.interview_experience_import_requests TO py_interview_app;
