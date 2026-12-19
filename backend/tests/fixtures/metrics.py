from datetime import UTC, datetime, timedelta

from app.db.models import (
    PREvent,
    PRSource,
    Snapshot,
    SnapshotActor,
    SnapshotPR,
    SnapshotSource,
)
from app.services.metrics.frt import Rules
from app.services.snapshots import PRHistory, SnapshotHistory

START = datetime(2025, 3, 10, 10, tzinfo=UTC)
CUTOFF = START + timedelta(hours=1)
RULES = Rules(
    ("issue_comment", "review_comment", "review_submitted"),
    True,
    True,
    "unknown",
    "include",
)


def action(seconds, actor=2, kind="issue_comment", state=None):
    return PREvent(
        event_kind=kind,
        actor_id=actor,
        review_state=state,
        occurred_at=START + timedelta(seconds=seconds) if seconds is not None else None,
        time_basis="published" if seconds is not None else "unknown",
    )


def pr(*events):
    for i, event in enumerate(events, 1):
        event.id = i
    return PRHistory(
        SnapshotPR(
            scope="cohort",
            pr_created_at=START,
            author_id=1,
            cutoff_state="open",
            cutoff_draft=False,
            cutoff_base_ref="main",
        ),
        {
            k: PRSource(status="complete")
            for k in ("reviews", "issue_comments", "review_comments")
        },
        list(events),
    )


def history(*prs):
    return SnapshotHistory(
        Snapshot(
            period_from=START.date(),
            period_to=START.date(),
            cutoff_at=CUTOFF,
            target_branch="main",
            selection_kind="period",
        ),
        42,
        {"pr_listing": SnapshotSource(status="complete")},
        {
            1: SnapshotActor(actor_kind="human"),
            2: SnapshotActor(actor_kind="human"),
            3: SnapshotActor(actor_kind="bot"),
        },
        dict(enumerate(prs, 1)),
    )
