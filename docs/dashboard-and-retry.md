# ReviewRadar – Dashboard & reliability (Sprint 3)

Status: **implemented** (branch `feature/dashboard-retry`, not yet merged).

| Trello | Story | SP |
|--------|-------|----|
| [#18](https://trello.com/b/vSpYHNog/mops) | As a product manager, I want to see sentiment distribution so I can understand overall customer feedback. | 2 |
| [#19](https://trello.com/b/vSpYHNog/mops) | As a product manager, I want to view feedback trends over time so I can spot changes in customer experience. | 5 |
| [#17](https://trello.com/b/vSpYHNog/mops) | As a user, I want to retry failed analyses so I can process reviews after an error. | 5 |

## Decisions

1. **One filter set for both dashboard views:** `date_from`, `date_to` (inclusive, UTC days), `category_id`, `source`. A category of another project is answered with 422, a reversed range with 422.
2. **Date of a review:** `reviewed_at` (when the customer wrote it), else `created_at` (when it was added).
3. **Label:** the final one, so a person's correction counts over the model's prediction (NFR05).
4. **Unanalyzed reviews** are counted separately (`unanalyzed`), never as neutral. Percentages are shares of the analyzed reviews.
5. **Trends:** `period=day|week` (weeks start on Monday). Every period of the range is returned, with zero counts and `average_rating: null` when it has no reviews, so the chart shows gaps. An open range is taken from the reviews themselves. At most 366 days or 260 weeks per request (422 otherwise).
6. **Aggregation in Python** over `(date, label, rating)` rows: projects hold thousands of reviews, and the bucketing is the same on Postgres and on the SQLite test database.
7. **Retry = new job** with `retry_of` pointing to the run it retries, started in the background like any run. It processes only the reviews the failed run left without a result:
   - normal run: reviews with no sentiment;
   - re-analysis (`reanalyze` is now stored on the job): reviews whose sentiment was not written by the failed run or one of its earlier retries.
   A review never gets a second sentiment row (`review_sentiments.review_id` is the primary key; an existing row is updated).
8. **What can be retried:** a `failed` job, or a `completed` one with `failed_items > 0`, and only the newest job of its type, so the same run is never retried twice. Otherwise 409; nothing left to process gives 422. Jobs failed by a server restart can be retried. `AnalysisJobOut.can_retry` tells the UI.
9. **Permissions:** dashboard reads `project.read` (all members, archived projects too); retry is `analysis.run` (owner, analyst). A retry is audited as `analysis.retried` and notifies the user who started it when it finishes.

## API

| Method | Path | Permission | Result |
|--------|------|-----------|--------|
| GET | `/projects/{id}/dashboard/sentiment` | `project.read` | `{total, analyzed, unanalyzed, counts, percentages, average_rating}` |
| GET | `/projects/{id}/dashboard/trends?period=week` | `project.read` | `{period, date_from, date_to, buckets: [{start, total, analyzed, unanalyzed, counts, average_rating}]}` |
| POST | `/projects/{id}/analyses/{job_id}/retry` | `analysis.run` | 202 new job; 404 other project; 409 not retryable; 422 nothing left |

Migration `20261216000000_analysis_retry.sql`: `analysis_jobs.reanalyze BOOLEAN NOT NULL DEFAULT FALSE`, partial index on `retry_of`.

## Frontend

- **Dashboard** page (`frontend/pages/5_Dashboard.py`, linked from the project page): filters (period, category, source), counts and shares per sentiment, a 100% bar, the reviews per day/week stacked by sentiment, and the average rating per period.
- **Reviews** page: "Retry failed analysis" in the analysis panel and "Retry" on each retryable run in the Analyses tab (owners and analysts); a retry is labelled "retry of #N".

## Acceptance criteria and tests

| Criterion | Tests |
|-----------|-------|
| Counts per sentiment and shares of the analyzed reviews (#18) | `test_dashboard.py`: `test_distribution_counts_each_label_and_shares_of_the_analyzed`, `test_distribution_uses_the_corrected_label`, `test_empty_project_has_zero_counts` |
| Filters (#18, #19) | `test_distribution_filters_by_date_range_inclusive`, `..._by_category`, `..._by_source`, `test_trend_applies_the_same_filters`, `test_reversed_date_range_is_rejected`, `test_category_of_another_project_is_rejected` |
| Aggregation per day / week (#19) | `test_daily_trend_includes_days_without_reviews`, `test_weekly_trend_groups_by_monday`, `test_trend_counts_unanalyzed_reviews_separately` |
| Periods without data (#19) | `test_daily_trend_includes_days_without_reviews`, `test_requested_range_without_reviews_is_all_zero`, `test_trend_of_a_project_without_reviews_is_empty` |
| Access | `test_every_member_can_read_the_dashboard`, `test_non_member_cannot_read_the_dashboard`, `test_archived_project_can_still_be_read`, `test_who_can_retry`, `test_retry_of_another_projects_job_is_404` |
| Identify failed analyses (#17) | `test_analysis.py`: `test_failed_job_is_marked_retryable`, `test_interrupted_job_can_be_retried`, `test_successful_job_cannot_be_retried`, `test_active_job_cannot_be_retried`, `test_older_failed_job_cannot_be_retried_after_a_newer_run` |
| Retry without duplicates (#17) | `test_retry_of_a_failed_job_processes_every_review_it_missed`, `test_retry_only_processes_reviews_that_failed`, `test_retry_of_a_reanalysis_skips_what_it_already_did`, `test_a_retry_that_fails_can_be_retried_again`, `test_retry_with_nothing_left_gives_422` |
| Audit and notification (#17) | `test_retry_is_audited_and_notifies_the_user` |

The pages were checked by hand against the local stack (Supabase + API + Streamlit): dashboard with filters and day/week switch, and a retry of a failed run that classified only the 6 reviews it had missed.
