-- Retry of failed analyses (story #17).
-- A retry is a new analysis_jobs row whose retry_of points to the job it retries (the column exists since
-- 20261209000000_analysis_sentiment.sql). A retry must know whether the original run re-analyzed every
-- review, so that flag is now stored on the job.

SET search_path = public, extensions;

ALTER TABLE analysis_jobs ADD COLUMN reanalyze BOOLEAN NOT NULL DEFAULT FALSE;

CREATE INDEX ix_analysis_jobs_retry_of ON analysis_jobs (retry_of) WHERE retry_of IS NOT NULL;
