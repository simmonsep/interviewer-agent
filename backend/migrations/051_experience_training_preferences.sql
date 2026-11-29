ALTER TABLE app.interview_experience_previews
 ADD COLUMN request_training_enabled boolean NOT NULL DEFAULT false;

CREATE TABLE app.interview_experience_training_preferences (
 user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
 source_sha256 text NOT NULL CHECK (source_sha256 ~ '^[a-f0-9]{64}$'),
 enabled boolean NOT NULL,
 revision integer NOT NULL DEFAULT 1 CHECK (revision >= 1),
 PRIMARY KEY (user_id, source_sha256)
);
GRANT SELECT, INSERT ON app.interview_experience_training_preferences TO py_interview_app;
GRANT UPDATE(enabled, revision) ON app.interview_experience_training_preferences TO py_interview_app;
