"""Install a repeatable, offline two-PR example after alembic upgrade head."""

from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Engine

from app.db.connection import get_engine
from app.services.calculations import CalculationService
from app.services.snapshot_data import (
    ActorData,
    EventData,
    PRData,
    RepositoryData,
    SnapshotData,
    SourceData,
)
from app.services.snapshots import SnapshotService

DEMO_ID = 9_000_000_000_000_005
DEMO_VERSION = "review-analyzer-demo-frt-v1"
START = datetime(2026, 11, 12, 10, tzinfo=UTC)
CUTOFF = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)


def _pr(
    number: int, title: str, created: datetime, comments: tuple[EventData, ...]
) -> PRData:
    opened = EventData(
        source_kind="timeline",
        source_key="open",
        event_kind="created",
        actor_key="alex",
        occurred_at=created,
        time_basis="lifecycle",
        observed_at=CUTOFF,
        raw_payload={},
    )
    return PRData(
        pr_number=number,
        title=title,
        scope="cohort",
        author_key="alex",
        pr_created_at=created,
        observed_at=CUTOFF,
        cutoff_state="open",
        cutoff_draft=False,
        cutoff_base_ref="main",
        sources={
            "timeline": SourceData(status="complete", collected_count=1),
            "issue_comments": SourceData(
                status="complete", collected_count=len(comments)
            ),
            "review_comments": SourceData(status="complete"),
            "reviews": SourceData(status="complete"),
        },
        events=(opened, *comments),
    )


def demo_data() -> SnapshotData:
    comments = tuple(
        EventData(
            source_kind="issue_comments",
            source_key=f"comment-{minute}",
            event_kind="issue_comment",
            actor_key=actor,
            occurred_at=START + timedelta(minutes=minute),
            time_basis="published",
            observed_at=CUTOFF,
            raw_payload={},
            body=body,
        )
        for minute, actor, body in (
            (5, "alex", "Добавил тест на повторный запрос."),
            (20, "maria", "Что произойдёт при повторе запроса после тайм-аута?"),
        )
    )
    return SnapshotData(
        repository=RepositoryData(
            github_id=DEMO_ID,
            owner_login="orbit",
            name="gateway",
            html_url="https://example.invalid/orbit/gateway",
            last_observed_at=CUTOFF,
        ),
        origin="fixture",
        target_branch="main",
        selection_kind="period",
        selector_version=DEMO_VERSION,
        selection_rule={"base": "main"},
        period_from=date(2026, 11, 1),
        period_to=CUTOFF.date(),
        cutoff_at=CUTOFF,
        sources={"pr_listing": SourceData(status="complete", collected_count=2)},
        actors=tuple(
            ActorData(
                external_key=login,
                login=login,
                actor_kind="human",
                classification_basis="fixture",
                observed_at=CUTOFF,
            )
            for login in ("alex", "maria")
        ),
        prs=(
            _pr(101, "Повтор запроса при тайм-ауте", START, comments),
            _pr(102, "Проверка формата заголовков", START + timedelta(days=1), ()),
        ),
    )


def seed_demo(engine: Engine) -> tuple[int, int]:
    # The published demonstration profile is owned by revision 0002_frt.
    profile_id = CalculationService(engine).default_profile_version_id()
    snapshots = SnapshotService(engine)
    for row in snapshots.list_ready():
        if (
            row.repository_github_id == DEMO_ID
            and row.snapshot.origin == "fixture"
            and row.snapshot.selector_version == DEMO_VERSION
        ):
            return row.snapshot.id, profile_id
    return snapshots.save(demo_data()), profile_id


if __name__ == "__main__":
    snapshot_id, profile_id = seed_demo(get_engine())
    print(f"orbit/gateway · снимок №{snapshot_id} · версия профиля №{profile_id}")
