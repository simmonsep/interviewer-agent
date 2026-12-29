-- Goal archiving is a soft hide: history, reviews, materials and the ledger stay.
ALTER TABLE app.career_goals ADD COLUMN archived_at timestamptz;
