"""Small, offline snapshots. Keys and PR numbers can repeat across snapshots."""

from datetime import UTC, date, datetime

from app.services.snapshot_data import (
    ActorData,
    EventData,
    PRData,
    RepositoryData,
    SnapshotData,
    SourceData,
)

CREATED = datetime(2025, 3, 10, 9, tzinfo=UTC)
RESPONSE = datetime(2025, 3, 10, 11, tzinfo=UTC)
OBSERVED = datetime(2025, 4, 1, tzinfo=UTC)


def actor(key):
    return ActorData(
        external_key=key,
        login=key,
        actor_kind="human",
        classification_basis="fixture",
        observed_at=OBSERVED,
    )


def event(key, when, author):
    return EventData(
        source_kind="issue_comments",
        source_key=key,
        event_kind="issue_comment",
        occurred_at=when,
        time_basis="published" if when else "unknown",
        observed_at=OBSERVED,
        actor_key=author,
        raw_payload={"key": key},
    )


def sample(*numbers: int) -> SnapshotData:
    return SnapshotData(
        repository=RepositoryData(
            github_id=42,
            owner_login="example",
            name="project",
            html_url="https://github.com/example/project",
            last_observed_at=OBSERVED,
        ),
        target_branch="main",
        origin="fixture",
        selection_kind="period",
        selector_version="v1",
        selection_rule={"base": "main"},
        period_from=date(2025, 3, 1),
        period_to=date(2025, 3, 31),
        cutoff_at=datetime(2025, 3, 31, 23, 59, tzinfo=UTC),
        sources={
            "pr_listing": SourceData(status="complete", collected_count=len(numbers)),
            "queue_history": SourceData(
                status="partial", reason_code="limited_history", checkpoint={"page": 2}
            ),
        },
        actors=(actor("author"), actor("reviewer")) if numbers else (),
        prs=tuple(
            PRData(
                pr_number=n,
                title=f"Change {n}",
                author_key="author",
                scope="cohort",
                pr_created_at=CREATED,
                observed_at=OBSERVED,
                cutoff_state="open",
                observed_state="merged",
                raw_payload={"number": n},
                sources={
                    "issue_comments": SourceData(status="complete", collected_count=4)
                },
                events=(
                    event("unknown", None, None),
                    event("b", RESPONSE, "reviewer"),
                    event("a", RESPONSE, "author"),
                    event("early", CREATED, "author"),
                ),
            )
            for n in numbers
        ),
    )


def pytest_excerpt() -> SnapshotData:
    """MVP spec §§7, 9. Fixture identities and observation time are synthetic.

    No raw export is present. Use only the documented times and roles, leaving
    the creation time of #13265 and the last approver of #13263 unknown.
    """
    data = sample()
    data.repository = RepositoryData(
        github_id=90001,
        owner_login="pytest-dev",
        name="pytest",
        html_url="https://github.com/pytest-dev/pytest",
        last_observed_at=OBSERVED,
    )
    data.selection_kind = "explicit_prs"
    data.requested_pr_numbers = (13263, 13265)
    data.sources = {"pr_listing": SourceData(status="complete", collected_count=2)}
    data.actors = (actor("author"), actor("reviewer"))
    data.prs = (
        PRData(
            pr_number=13263,
            scope="cohort",
            observed_at=OBSERVED,
            cutoff_state="merged",
            author_key="author",
            pr_created_at=datetime(2025, 3, 2, 12, 38, 49, tzinfo=UTC),
            observed_merged_at=datetime(2025, 3, 13, 14, 3, 27, tzinfo=UTC),
            sources={
                "reviews": SourceData(
                    status="partial", collected_count=2, reason_code="spec_excerpt"
                )
            },
            events=tuple(
                EventData(
                    source_kind="reviews",
                    source_key=key,
                    event_kind="review_submitted",
                    review_state="approved",
                    occurred_at=when,
                    time_basis="published",
                    observed_at=OBSERVED,
                    actor_key=who,
                    raw_payload={"source": "spec-section-7"},
                )
                for key, when, who in (
                    ("first", datetime(2025, 3, 10, 9, 11, 45, tzinfo=UTC), "reviewer"),
                    ("last", datetime(2025, 3, 13, 12, 18, 4, tzinfo=UTC), None),
                )
            ),
        ),
        PRData(
            pr_number=13265,
            scope="cohort",
            observed_at=OBSERVED,
            cutoff_state="merged",
            sources={
                "reviews": SourceData(status="unknown", reason_code="no_raw_export")
            },
        ),
    )
    return data
