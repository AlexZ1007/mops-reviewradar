-- Sentiment corrections (story: correct sentiment labels).
-- Mirrors the `sentiment_corrections` table of docs/database/schema.sql. The label that counts stays in
-- review_sentiments.final_label; this table keeps every change, so the history can be shown later.

SET search_path = public, extensions;

CREATE TABLE sentiment_corrections (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_id       BIGINT          NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    corrected_by    UUID            REFERENCES profiles(id) ON DELETE SET NULL,
    old_label       sentiment_label NOT NULL,
    new_label       sentiment_label NOT NULL,
    reason          TEXT,
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT now()
);

CREATE INDEX ix_sentiment_corrections_review ON sentiment_corrections (review_id, created_at);

-- RLS: enabled with no policies; only FastAPI (direct Postgres) reads app data.
ALTER TABLE sentiment_corrections ENABLE ROW LEVEL SECURITY;
