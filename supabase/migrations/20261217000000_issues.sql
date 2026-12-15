-- Issues created from feedback (story #21) and their status and assignee (story #22).
-- Mirrors the "Issues" section of docs/database/schema.sql, except group_id: review_groups arrives with the
-- grouping story (#15), which will add the column and its foreign key. Until then an issue links the reviews
-- it was created from through issue_reviews.
-- notifications.type is VARCHAR, so the new 'issue.assigned' type needs no enum change.

SET search_path = public, extensions;

CREATE TYPE issue_status AS ENUM ('open', 'in_progress', 'resolved', 'closed');

CREATE TABLE issues (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id      BIGINT       NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title           VARCHAR(200) NOT NULL CHECK (length(btrim(title)) > 0),
    description     TEXT,
    status          issue_status NOT NULL DEFAULT 'open',
    assignee_id     UUID         REFERENCES profiles(id) ON DELETE SET NULL,
    created_by      UUID         REFERENCES profiles(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE INDEX ix_issues_project_status ON issues (project_id, status);
CREATE INDEX ix_issues_assignee ON issues (assignee_id) WHERE assignee_id IS NOT NULL;

-- The reviews (feedback) an issue was raised from.
CREATE TABLE issue_reviews (
    issue_id        BIGINT NOT NULL REFERENCES issues(id)  ON DELETE CASCADE,
    review_id       BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    PRIMARY KEY (issue_id, review_id)
);

CREATE INDEX ix_issue_reviews_review ON issue_reviews (review_id);

-- RLS: enabled with no policies; only FastAPI (direct Postgres) reads app data.
ALTER TABLE issues        ENABLE ROW LEVEL SECURITY;
ALTER TABLE issue_reviews ENABLE ROW LEVEL SECURITY;
