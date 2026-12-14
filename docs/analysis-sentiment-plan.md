# ReviewRadar – Analysis Jobs & Sentiment Classification

Status: **implemented** (working tree, not yet merged). This document describes what the code does and records the decisions behind it. Requirements covered: FR06, NFR05 (predicted vs. final label kept apart).

| Trello | Story | SP |
|--------|-------|----|
| [#12](https://trello.com/c/WxopQiLz) | As a user, I want to start an analysis so I can process the reviews in my project. | 5 |
| [#13](https://trello.com/c/Y2ntHVjX) | As a product manager, I want reviews classified by sentiment so I can understand customer satisfaction. | 8 |

#13 depends on #12: #12 delivers the job lifecycle (create, run in background, track status), #13 plugs the sentiment model into it and shows the labels.

Out of scope (later stories, but the schema must not block them): retry of failed analyses (#17, uses `retry_of`), sentiment correction (#16, uses `final_label` / `is_corrected`), embeddings (#14), grouping (#15), sentiment distribution chart (#18).

## Deviations from the first plan

- **Archived project:** starting an analysis answers **409** ("Project is archived"), like every other write in the API, not 403.
- **`classify(texts, ratings=None)`:** the classifier takes an optional list of ratings so the lexicon backend can use the rating hint. The transformers backend ignores it.
- **`run_sentiment_job(job_id, session_factory, classifier, reanalyze=False)`:** the run needs to know the scope, so the flag is passed along.
- **`processed_items`** counts every review attempted, failed ones included (`failed_items` is a subset), so a finished job always has `processed_items == total_items`.
- **`ClassifierLoadError`:** raised by a classifier that cannot load its model; the job then fails at once instead of retrying every review.
- **Startup hook:** `main.py` uses a `lifespan` that looks up the session factory through `app.dependency_overrides`, so tests (which override `get_session_factory`) never open a real connection. Errors in the hook are logged, not fatal.
- **Frontend:** the analysis panel sits above the review list; a separate **Analyses** tab lists the last 10 jobs; `3_Notifications.py` shows `analysis.completed` / `analysis.failed`.
- `notifications.type` is a `VARCHAR`, so no enum value was added in the migration. `docs/database/schema.sql` also got the partial unique index.

## Decisions

1. **Job types.** Only `sentiment` is runnable now. The `job_type` enum also gets `embedding` and `grouping` (as in `docs/database/schema.sql`) so later stories need no enum migration; starting those returns 422 "not supported yet".
2. **Scope of a run.** By default a job processes the project's reviews that have **no** sentiment yet. `{"reanalyze": true}` processes all reviews; corrected labels (`is_corrected = true`) keep their `final_label`, only `predicted_label`/`confidence`/`job_id` are refreshed.
3. **One active job per project and type.** Starting a job while one is `queued` or `running` returns **409**. Nothing to process returns **422** "No reviews to analyze".
4. **Background execution.** FastAPI `BackgroundTasks` (no Celery/Redis: one process, small datasets). The task opens its **own** session through an injectable session factory (`get_session_factory` dependency) so tests can point it at the SQLite test session. The request returns **202** with the job right after it is created.
5. **Progress.** Reviews are processed in batches of 32; after each batch `processed_items` / `failed_items` are committed so `GET` shows live progress.
6. **Failure handling.** A review that the model fails on is counted in `failed_items` and skipped; the job still ends `completed`. If the model cannot load or every item fails, the job ends `failed` with `error_message`. Any unexpected exception marks the job `failed` (never left `running`).
7. **Interrupted jobs.** On app startup, jobs still `queued`/`running` are marked `failed` with `error_message = "Interrupted by server restart"`.
8. **Model.** Pluggable `SentimentClassifier` protocol: `classify(texts: list[str]) -> list[Prediction(label, confidence)]`, chosen by the `SENTIMENT_BACKEND` setting:
   - `transformers` – Hugging Face pipeline, model `SENTIMENT_MODEL` (default `cardiffnlp/twitter-xlm-roberta-base-sentiment`, multilingual 3-class: negative/neutral/positive, fits the enum and Romanian reviews). Lazy-imported, loaded once and cached. Dependencies live in an optional `ml` dependency group so CI and `uv sync` stay light.
   - `lexicon` – small built-in rule-based classifier (word lists + rating hint), no extra deps. Default when `transformers` is not installed, and used for local dev/demo.
   - Tests override the classifier dependency with a fake.
   The model name is stored on the job (`model_name`).
9. **Labels.** `positive` / `neutral` / `negative`; `confidence` in [0, 1]. Model output labels are mapped case-insensitively (`LABEL_0/1/2` handled too).
10. **Permissions.** Start: `analysis.run` (owner, analyst; blocked on archived projects because it is not in `READ_ONLY`). Read jobs and sentiments: `project.read` (all members). The product manager reads results, which is what #13 asks for.
11. **Notifications & audit.** Starting writes `analysis.started` to `audit_log`; finishing (completed or failed) sends a notification to the user who started it, via the existing `notifications.service.notify`.

## Database – migration `supabase/migrations/20261209000000_analysis_sentiment.sql`

```sql
CREATE TYPE job_status      AS ENUM ('queued', 'running', 'completed', 'failed');
CREATE TYPE job_type        AS ENUM ('sentiment', 'embedding', 'grouping');
CREATE TYPE sentiment_label AS ENUM ('positive', 'neutral', 'negative');
-- analysis_jobs and review_sentiments exactly as in docs/database/schema.sql
-- plus: partial unique index enforcing decision 3 at DB level
CREATE UNIQUE INDEX ux_analysis_jobs_active ON analysis_jobs (project_id, type)
    WHERE status IN ('queued', 'running');
-- RLS enabled, no policies (same as other tables).
```

Check first whether the notification type enum (if any) needs a new value for "analysis finished"; if `notifications.type` is an enum, add the value in this migration.

Update the migration table in `README.md` and the ERD notes if anything differs from `schema.sql`.

## Backend

New package `backend/app/analysis/`:

| File | Content |
|------|---------|
| `classifiers.py` | `Prediction`, `SentimentClassifier` protocol, `LexiconClassifier`, `TransformersClassifier`, `get_classifier()` (cached, from settings) |
| `service.py` | `start_job`, `list_jobs`, `get_job`, `run_sentiment_job(job_id, session_factory, classifier)`, `fail_interrupted_jobs` |
| `router.py` | endpoints below |

Models (`app/models/__init__.py`): `JobStatus`, `JobType`, `SentimentLabel` enums, `AnalysisJob`, `ReviewSentiment` (Enum columns with `create_type=False`, like the others). Optional `Review.sentiment` relationship (one-to-one, `lazy="selectin"`).

Schemas (`app/schemas/__init__.py`): `AnalysisStart {type: JobType = sentiment, reanalyze: bool = False}`, `AnalysisJobOut`, `SentimentOut {label (final), predicted_label, confidence, is_corrected}`; `ReviewOut` gains `sentiment: SentimentOut | None`.

Endpoints (router prefix `/projects/{project_id}/analyses`):

| Method | Path | Permission | Result |
|--------|------|-----------|--------|
| POST | `` | `analysis.run` | 202 `AnalysisJobOut`; 409 active job; 422 nothing to analyze / unsupported type |
| GET | `` | `project.read` | list of jobs, newest first (limit/offset) |
| GET | `/{job_id}` | `project.read` | one job; 404 if it belongs to another project |

`GET /projects/{id}/reviews` additionally accepts `sentiment=positive|neutral|negative` filter (filters on `final_label`) and returns the sentiment per review.

Config (`app/config.py`): `sentiment_backend: str = "auto"` (`auto` = transformers if importable else lexicon), `sentiment_model: str`. Add both to `.env.example`.

`main.py`: include the router; a lifespan/startup hook calls `fail_interrupted_jobs` (must be skipped/harmless in tests – SQLite with no rows is fine, but do not connect to the real DB in tests: use the `get_session_factory` dependency or guard it).

`pyproject.toml`: `[dependency-groups] ml = ["transformers>=4.44", "torch>=2.3", "sentencepiece", "protobuf"]`. Backend Dockerfile: optional build arg to install the `ml` group.

## Frontend (Streamlit)

In `frontend/pages/4_Reviews.py` (follow existing `api_client` / `ui` patterns and DESIGN.md):

- **Analysis panel** (owner/analyst only, using `roles.py`): "Run sentiment analysis" button, "Re-analyze all" checkbox. Shows the latest job: status badge, progress `processed/total`, failed count, error message. While `queued`/`running`, auto-refresh (e.g. `st.fragment(run_every=2)`).
- **Review list**: sentiment badge per review (color per label, confidence on hover/next to it), and a sentiment filter select. Reviews not yet analyzed show "—".
- Jobs history expander (last 10 jobs).
- Viewers and product managers see labels and job status, but no start button.

## Tests – `backend/tests/test_analysis.py` (+ `test_classifiers.py`)

Use a `FakeClassifier` (deterministic: e.g. "bad" → negative, "good" → positive, "boom" → raises) and override `get_classifier` + `get_session_factory`. Cover:

1. Owner and analyst can start; returns 202, job ends `completed`, every review has a sentiment, `processed_items == total_items`.
2. Viewer and product manager get 403; non-member 404; archived project 403.
3. Second start while a job is active → 409 (insert a `running` job directly).
4. No unanalyzed reviews → 422; `reanalyze=true` then works and re-processes all.
5. Re-analyze keeps `final_label` of corrected sentiments, updates `predicted_label`.
6. One item fails → `failed_items == 1`, job `completed`; all fail / classifier load fails → job `failed` with `error_message`.
7. `GET /analyses/{id}` of another project's job → 404.
8. Reviews list includes `sentiment`; `?sentiment=negative` filter works; invalid value → 422.
9. Notification created for the starter on completion; `analysis.started` audit entry.
10. `fail_interrupted_jobs` marks queued/running jobs failed.
11. `LexiconClassifier` unit tests (positive/negative/neutral, confidence in [0,1]); label mapping for transformers output (mock the pipeline – no model download in tests).

Coverage must stay ≥ 80% (CI gate). The `TransformersClassifier` load path can be marked `# pragma: no cover` only for the actual `pipeline(...)` call.

## Acceptance criteria and where they are met

| Criterion | Where / test |
|-----------|--------------|
| Owner or analyst can start an analysis; it runs in the background and ends `completed` with every review labelled (#12, #13) | `analysis/service.py`, `analysis/router.py`; `test_owner_starts_analysis_and_every_review_gets_a_sentiment`, `test_analyst_can_start`, `test_many_reviews_are_processed_in_batches` |
| Viewers, product managers and non-members cannot start; archived projects are read-only | `analysis.run` permission; `test_viewer_and_product_manager_cannot_start`, `test_non_member_gets_404`, `test_archived_project_cannot_start_but_can_be_read` |
| Only one analysis per project and type at a time | `test_second_start_while_a_job_is_active_gives_409`, `test_a_queued_job_also_blocks`, `test_an_active_job_of_another_project_does_not_block`, `test_finished_job_does_not_block_a_new_one`; `ux_analysis_jobs_active` in the migration |
| Nothing to analyze is reported; re-analyze processes everything | `test_nothing_to_analyze_gives_422_and_reanalyze_processes_everything`, `test_a_new_run_only_processes_reviews_without_sentiment` |
| Corrected labels survive a re-analysis (NFR05) | `test_reanalyze_keeps_the_corrected_label`, `test_reanalyze_updates_final_label_of_uncorrected_reviews` |
| A failing review does not stop the job; total failure is reported | `test_one_failing_review_is_counted_and_skipped`, `test_job_fails_when_every_review_fails`, `test_job_fails_when_the_model_cannot_load`, `test_unexpected_error_marks_job_failed_never_running` |
| Job status and progress can be read by every member, only for their project | `test_all_members_read_jobs_newest_first`, `test_job_of_another_project_is_404`, `test_non_member_cannot_read_jobs` |
| Reviews show their sentiment and can be filtered by it | `test_reviews_list_includes_sentiment_and_filters_on_it`, `test_unanalyzed_reviews_of_a_new_project_are_not_in_a_filtered_list` |
| The starter is notified; the start is audited | `test_starter_is_notified_when_the_job_completes`, `test_starter_is_notified_when_the_job_fails`, `test_only_the_starter_is_notified`, `test_start_is_audited` |
| Jobs interrupted by a restart do not stay `running` | `test_interrupted_jobs_are_marked_failed`, `test_startup_hook_marks_interrupted_jobs`, `test_startup_hook_survives_a_broken_database` |
| Classifiers: lexicon labels and confidence range, transformers label mapping and backend choice | `backend/tests/test_classifiers.py` (the Hugging Face pipeline is mocked; the real model load is `# pragma: no cover`) |

The UI (analysis panel, badges, filter) is not covered by automated tests; it was only compile-checked.

## Definition of done

- Migration applies cleanly (`supabase db reset`).
- `pytest` green, coverage ≥ 80%, no regressions in the 295 existing tests.
- Starting an analysis from the UI shows progress and then labels on reviews, with the lexicon backend and (manually) with the transformers backend.
- README migration table, `.env.example` and this document updated (status → implemented, acceptance-criteria → test table as in `data-validation-plan.md`).
