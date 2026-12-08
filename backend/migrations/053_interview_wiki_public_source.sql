-- F07Z-201: allow Wiki drafts from a verified, stored public fragment without faking a question event.
ALTER TABLE app.interview_wiki_versions
    ALTER COLUMN source_event_id DROP NOT NULL;

ALTER TABLE app.interview_wiki_versions
    ADD COLUMN source_kind text NOT NULL DEFAULT 'question_event'
        CHECK (source_kind IN ('question_event', 'public_source')),
    ADD COLUMN source_public_id uuid REFERENCES app.interview_public_sources(id) ON DELETE SET NULL,
    ADD COLUMN source_snapshot jsonb;

CREATE INDEX interview_wiki_public_source
    ON app.interview_wiki_versions (source_public_id)
    WHERE source_public_id IS NOT NULL;
