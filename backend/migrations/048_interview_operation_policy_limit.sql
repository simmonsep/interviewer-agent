-- The policy can select up to 12 HTTP attempts. Session and account ceilings stay in place.
ALTER TABLE app.career_interview_runs
  DROP CONSTRAINT career_interview_runs_model_requests_check;
ALTER TABLE app.career_interview_runs
  ADD CONSTRAINT career_interview_runs_model_requests_check
  CHECK(model_requests BETWEEN 0 AND 12);
