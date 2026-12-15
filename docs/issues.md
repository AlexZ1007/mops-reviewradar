# ReviewRadar – Issues from feedback

Status: **implemented** (branch `feature/issues`, built on `feature/dashboard-retry`, not yet merged). Requirements: FR13, FR14.

| Trello | Story | SP |
|--------|-------|----|
| #21 | As a product manager, I want to create an issue from feedback so I can track a problem through resolution. | 5 |
| #22 | As a team member, I want to update issue status and assignee so I can track progress on feedback-related work. | 3 |

## Decisions

1. **An issue comes from feedback:** it is created from one or more reviews of the project (`review_ids`, at least 1, at most 500, repeats ignored). The links are kept in `issue_reviews` and shown with the issue. A review can belong to several issues.
2. **Groups:** `docs/database/schema.sql` also plans `issues.group_id`. `review_groups` arrives with the grouping story (#15), so that column and its foreign key are added there; until then the reviews picked by the user are the "group" the issue is raised from.
3. **Input checks (422):** a title is required (spaces collapsed, at most 200 characters); the description is optional (at most 5000); a review of another project, or one that does not exist, is reported as missing (listed by id); the assignee must be a member of the project.
4. **Workflow:** `open → in_progress → resolved → closed`, with these moves allowed:

   | From | To |
   |------|----|
   | open | in_progress, resolved, closed |
   | in_progress | open, resolved, closed |
   | resolved | open, in_progress, closed |
   | closed | open (reopen) |

   Any other move gives 422. Setting the current status again is a no-op and is not audited. The detail answer has `allowed_statuses`, which the UI offers.
5. **Who may do what:** every member reads issues. Owners and product managers (`issues.write`) create issues and change status, assignee, title and description. The member an issue is assigned to may change its **status** whatever their role (they do the work), but not reassign or rename it (403). Archived projects are read-only (409).
6. **Notifications and audit:** assigning someone (on create or later) sends them an `issue.assigned` notification, unless they assigned themselves. `issue.created` and `issue.updated` (with the from/to of each change) go to `audit_log`.
7. **Removed members:** an issue keeps its assignee if that person leaves the project; it can be reassigned.

## API (prefix `/projects/{project_id}/issues`)

| Method | Path | Permission | Result |
|--------|------|-----------|--------|
| POST | `` | `issues.write` | 201 issue with its reviews; 422 invalid input |
| GET | `?status=&assignee_id=&review_id=` | `project.read` | issues, newest first, with `review_count` |
| GET | `/{issue_id}` | `project.read` | issue, linked reviews, `allowed_statuses`; 404 for another project's issue |
| PATCH | `/{issue_id}` | `issues.write`, or the assignee for `status` only | the updated issue; 403 / 409 / 422 as above |

## Frontend

`frontend/pages/6_Issues.py`, linked from the project page: filter by status and "Assigned to me"; **New issue** picks reviews (narrowed by sentiment, searchable), title, description and assignee; clicking an issue opens it with the status (only allowed moves) and assignee, and the linked reviews. The Inbox shows `issue.assigned`.

## Tests – `backend/tests/test_issues.py`

| Criterion | Tests |
|-----------|-------|
| Create an issue from reviews, keep the links (#21) | `test_create_issue_from_reviews_keeps_the_links`, `test_repeated_review_ids_are_linked_once`, `test_a_review_can_belong_to_several_issues` |
| Incomplete input (#21) | `test_incomplete_or_invalid_input_is_rejected`, `test_missing_title_or_reviews_is_rejected`, `test_reviews_of_another_project_are_reported_missing`, `test_assignee_must_be_a_project_member` |
| Status transitions (#22) | `test_status_moves_through_the_workflow`, `test_closed_issue_can_only_be_reopened`, `test_unknown_or_empty_status_is_rejected`, `test_same_status_is_a_no_op_that_is_not_audited` |
| Assignee (#22) | `test_assign_reassign_and_unassign`, `test_assigning_yourself_sends_no_notification`, `test_cannot_assign_a_non_member`, `test_status_and_assignee_change_together`, `test_issue_survives_removal_of_its_assignee` |
| Permissions | `test_who_can_create`, `test_product_manager_can_update`, `test_assignee_without_write_role_may_change_status_only`, `test_other_members_cannot_update`, `test_non_member_and_archived_project`, `test_archived_project_issues_are_read_only`, `test_non_member_cannot_read`, `test_issue_of_another_project_is_404` |
| Audit and notifications | `test_create_is_audited`, `test_status_change_is_audited`, `test_create_with_an_assignee_notifies_them` |

Checked by hand on the local stack: created an issue from 5 negative reviews, assigned it, moved it to "In progress".
