"""Transactional publication and detached reads of prepared PR snapshots."""

from dataclasses import dataclass, field, fields
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    PREvent,
    PRSource,
    Repository,
    Snapshot,
    SnapshotActor,
    SnapshotPR,
    SnapshotSource,
)
from app.services.snapshot_data import (
    SNAPSHOT_SOURCES,
    RepositoryData,
    SnapshotData,
    SourceData,
    validate_snapshot,
)


@dataclass
class SnapshotSummary:
    snapshot: Snapshot
    repository_github_id: int | None
    pr_count: int
    listing: SnapshotSource | None


@dataclass
class PRHistory:
    card: SnapshotPR
    sources: dict[str, PRSource] = field(default_factory=dict)
    events: list[PREvent] = field(default_factory=list)


@dataclass
class SnapshotHistory:
    snapshot: Snapshot
    repository_github_id: int | None
    sources: dict[str, SnapshotSource]
    actors: dict[int, SnapshotActor]
    prs: dict[int, PRHistory]


def _columns(data: Any, *exclude: str) -> dict[str, Any]:
    """Copy scalar fields without recursively copying the entire history."""
    return {
        f.name: getattr(data, f.name) for f in fields(data) if f.name not in exclude
    }


def _repository_id(session: Session, repo: RepositoryData) -> int:
    # Only the registry changes on rename. Snapshots retain the original full name.
    stmt = insert(Repository).values(**_columns(repo))
    upsert = stmt.on_conflict_do_update(
        index_elements=[Repository.github_id],
        set_={
            key: stmt.excluded[key]
            for key in (
                "owner_login",
                "name",
                "html_url",
                "default_branch",
                "last_observed_at",
            )
        },
        where=Repository.last_observed_at <= stmt.excluded.last_observed_at,
    )
    repo_id = session.scalar(upsert.returning(Repository.id))
    if repo_id is None:  # Older observation, registry was already up to date.
        return session.scalars(
            select(Repository.id).where(Repository.github_id == repo.github_id)
        ).one()
    return repo_id


def _write_history(session: Session, snapshot_id: int, data: SnapshotData) -> None:
    for kind in SNAPSHOT_SOURCES:
        source = data.sources.get(kind) or SourceData(
            status="unknown", reason_code="not_provided"
        )
        session.add(
            SnapshotSource(
                snapshot_id=snapshot_id, source_kind=kind, **_columns(source)
            )
        )

    actors = [
        SnapshotActor(snapshot_id=snapshot_id, **_columns(a)) for a in data.actors
    ]
    session.add_all(actors)
    session.flush()
    actor_ids = {a.external_key: a.id for a in actors}

    def actor_id(key: str | None) -> int | None:
        if key is not None and key not in actor_ids:
            raise ValueError(f"Unknown actor: {key}")
        return actor_ids.get(key) if key is not None else None

    for pr in data.prs:
        session.add(
            SnapshotPR(
                snapshot_id=snapshot_id,
                author_id=actor_id(pr.author_key),
                **_columns(pr, "author_key", "sources", "events"),
            )
        )
    session.flush()

    events = {}
    links = []
    for pr in data.prs:
        for kind, source in pr.sources.items():
            session.add(
                PRSource(
                    snapshot_id=snapshot_id,
                    pr_number=pr.pr_number,
                    source_kind=kind,
                    **_columns(source),
                )
            )
        for item in pr.events:
            event = PREvent(
                snapshot_id=snapshot_id,
                pr_number=pr.pr_number,
                actor_id=actor_id(item.actor_key),
                **_columns(item, "actor_key", "related_event"),
            )
            session.add(event)
            events[pr.pr_number, item.source_kind, item.source_key] = event
            if item.related_event is not None:
                links.append((event, item.related_event))
    session.flush()

    # Resolve links only after all generated IDs are available, including forward references.
    for event, reference in links:
        target = events.get((event.pr_number, *reference))
        if target is None:
            raise ValueError(
                f"Missing related event in PR #{event.pr_number}: {reference}"
            )
        event.related_event_id = target.id
    session.flush()


class SnapshotService:
    def __init__(self, engine: Engine):
        self._sessions = sessionmaker(engine)

    def save(self, data: SnapshotData) -> int:
        """Publish one new snapshot, rolling back all writes on any failure."""
        validate_snapshot(data)
        with self._sessions.begin() as session:
            repo = data.repository
            snapshot = Snapshot(
                repository_id=_repository_id(session, repo),
                repository_full_name=f"{repo.owner_login}/{repo.name}",
                status="building",
                **_columns(data, "repository", "actors", "prs", "sources"),
            )
            session.add(snapshot)
            session.flush()
            _write_history(session, snapshot.id, data)
            snapshot.status = "ready"
            snapshot.finalized_at = func.clock_timestamp()
            return snapshot.id

    def list_ready(self) -> list[SnapshotSummary]:
        """Newest first. Count stored cards, including any earlier queue history."""
        count = (
            select(func.count())
            .where(SnapshotPR.snapshot_id == Snapshot.id)
            .scalar_subquery()
        )
        query = (
            select(Snapshot, Repository.github_id, count, SnapshotSource)
            .select_from(Snapshot)
            .outerjoin(Repository, Repository.id == Snapshot.repository_id)
            .outerjoin(
                SnapshotSource,
                (SnapshotSource.snapshot_id == Snapshot.id)
                & (SnapshotSource.source_kind == "pr_listing"),
            )
            .where(Snapshot.status == "ready")
            .order_by(Snapshot.finalized_at.desc(), Snapshot.id.desc())
        )
        with self._sessions() as session:
            return [SnapshotSummary(*row) for row in session.execute(query)]

    def get(self, snapshot_id: int) -> SnapshotHistory | None:
        """Return a fully materialized ready snapshot, or None for any other ID."""
        with self._sessions() as session:
            row = session.execute(
                select(Snapshot, Repository.github_id)
                .outerjoin(Repository, Repository.id == Snapshot.repository_id)
                .where(Snapshot.id == snapshot_id, Snapshot.status == "ready")
            ).one_or_none()
            if row is None:
                return None

            sources = session.scalars(
                select(SnapshotSource).where(SnapshotSource.snapshot_id == snapshot_id)
            )
            actors = session.scalars(
                select(SnapshotActor).where(SnapshotActor.snapshot_id == snapshot_id)
            )
            cards = session.scalars(
                select(SnapshotPR)
                .where(SnapshotPR.snapshot_id == snapshot_id)
                .order_by(SnapshotPR.pr_number)
            )
            prs = {card.pr_number: PRHistory(card) for card in cards}
            for source in session.scalars(
                select(PRSource).where(PRSource.snapshot_id == snapshot_id)
            ):
                prs[source.pr_number].sources[source.source_kind] = source
            for event in session.scalars(
                select(PREvent)
                .where(PREvent.snapshot_id == snapshot_id)
                .order_by(
                    PREvent.pr_number,
                    PREvent.occurred_at.asc().nulls_last(),
                    PREvent.id,
                )
            ):
                prs[event.pr_number].events.append(event)
            return SnapshotHistory(
                snapshot=row[0],
                repository_github_id=row[1],
                sources={s.source_kind: s for s in sources},
                actors={a.id: a for a in actors},
                prs=prs,
            )
