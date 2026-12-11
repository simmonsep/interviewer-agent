-- OC-18: keep the catalog entry and the page that was actually read next to the original post.
-- `url` remains the citation/original post; these columns only describe how it was found.
ALTER TABLE app.interview_public_sources
    ADD COLUMN catalog_id text NOT NULL DEFAULT '',
    ADD COLUMN catalog_url text NOT NULL DEFAULT '',
    ADD COLUMN read_url text NOT NULL DEFAULT '';

GRANT UPDATE(catalog_id, catalog_url, read_url) ON app.interview_public_sources TO py_interview_app;
