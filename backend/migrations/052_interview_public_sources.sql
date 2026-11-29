-- F07Z-199: account-scoped reuse of verified public experience fragments.
-- A fragment is stored only after the page was actually read and a citation passed
-- verification. It is independent of any single interview session and can be withdrawn.
CREATE TABLE app.interview_public_sources (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    role text NOT NULL,
    url text NOT NULL,
    title text NOT NULL DEFAULT '',
    excerpt text NOT NULL,
    target_quote text NOT NULL DEFAULT '',
    topic_key text NOT NULL DEFAULT '',
    content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[a-f0-9]{64}$'),
    excerpt_sha256 text NOT NULL CHECK (excerpt_sha256 ~ '^[a-f0-9]{64}$'),
    source_id text NOT NULL,
    fetched_at timestamptz,
    first_seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_seen_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    withdrawn_at timestamptz,
    UNIQUE (user_id, url, content_sha256, excerpt_sha256)
);

CREATE INDEX interview_public_sources_reuse
    ON app.interview_public_sources (user_id, role, topic_key, last_seen_at DESC)
    WHERE withdrawn_at IS NULL;

GRANT SELECT, INSERT ON app.interview_public_sources TO py_interview_app;
GRANT UPDATE(withdrawn_at, last_seen_at, target_quote, title) ON app.interview_public_sources TO py_interview_app;
