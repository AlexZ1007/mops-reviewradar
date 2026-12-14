-- Analysis jobs and review sentiments (stories #12 and #13).
-- Mirrors the "AI analysis" section of docs/database/schema.sql, plus a partial unique index
-- that allows only one queued/running job per project and job type.
-- notifications.type is VARCHAR, so the new 'analysis.completed' / 'analysis.failed' types need no enum change.

SET search_path = public, extensions;

CREATE TYPE job_status      AS ENUM ('queued', 'running', 'completed', 'failed');
CREATE TYPE job_type        AS ENUM ('sentiment', 'embedding', 'grouping');
CREATE TYPE sentiment_label AS ENUM ('positive', 'neutral', 'negative');

CREATE TABLE analysis_jobs (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id      BIGINT       NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    started_by      UUID         REFERENCES profiles(id) ON DELETE SET NULL,
    type            job_type     NOT NULL,
    status          job_status   NOT NULL DEFAULT 'queued',
    model_name      VARCHAR(200) NOT NULL,
    total_items     INT          NOT NULL DEFAULT 0,
    processed_items INT          NOT NULL DEFAULT 0,
    failed_items    INT          NOT NULL DEFAULT 0,
    error_message   TEXT,
    retry_of        BIGINT       REFERENCES analysis_jobs(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ
);

CREATE INDEX ix_analysis_jobs_project ON analysis_jobs (project_id, created_at DESC);

-- At most one active job per project and type (the API checks too and answers 409).
CREATE UNIQUE INDEX ux_analysis_jobs_active ON analysis_jobs (project_id, type)
    WHERE status IN ('queued', 'running');

-- One current sentiment per review; corrections overwrite and are logged.
CREATE TABLE review_sentiments (
    review_id       BIGINT          PRIMARY KEY REFERENCES reviews(id) ON DELETE CASCADE,
    job_id          BIGINT          REFERENCES analysis_jobs(id) ON DELETE SET NULL,
    predicted_label sentiment_label NOT NULL,
    confidence      REAL            NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    final_label     sentiment_label NOT NULL,        -- = predicted unless corrected (NFR05)
    is_corrected    BOOLEAN         NOT NULL DEFAULT FALSE,
    updated_at      TIMESTAMPTZ     NOT NULL DEFAULT now()
);

-- RLS: enabled with no policies; only FastAPI (direct Postgres) reads app data.
ALTER TABLE analysis_jobs     ENABLE ROW LEVEL SECURITY;
ALTER TABLE review_sentiments ENABLE ROW LEVEL SECURITY;
