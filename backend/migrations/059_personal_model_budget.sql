-- A user's own key may carry a personal cap above the 2 CNY development value.
-- Signed evaluation approvals are still bounded by the approval validator (2 CNY);
-- this only widens what the desktop settings path may store for personal practice.
ALTER TABLE app.model_authorizations DROP CONSTRAINT model_authorizations_max_nano_check;
ALTER TABLE app.model_authorizations ADD CONSTRAINT model_authorizations_max_nano_check
    CHECK(max_nano BETWEEN 1 AND 50000000000);
