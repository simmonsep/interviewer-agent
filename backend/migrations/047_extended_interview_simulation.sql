ALTER TABLE app.career_interview_preparations
  DROP CONSTRAINT career_interview_preparations_max_questions_check;
ALTER TABLE app.career_interview_preparations
  ADD CONSTRAINT career_interview_preparations_max_questions_check
  CHECK(max_questions BETWEEN 1 AND 12 OR (profile IS NOT DISTINCT FROM 'full' AND max_questions BETWEEN 13 AND 20));
