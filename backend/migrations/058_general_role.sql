-- The general role is a first-class role for preparations, strategies and sessions.
ALTER TABLE app.career_interview_preparations
    DROP CONSTRAINT IF EXISTS career_interview_preparations_role_check;
ALTER TABLE app.career_interview_preparations
    ADD CONSTRAINT career_interview_preparations_role_check
    CHECK(role IN ('java-backend','ai-application','general'));

ALTER TABLE app.user_strategies DROP CONSTRAINT IF EXISTS user_strategies_role_check;
ALTER TABLE app.user_strategies
    ADD CONSTRAINT user_strategies_role_check
    CHECK(role IN ('java-backend','ai-application','general'));
