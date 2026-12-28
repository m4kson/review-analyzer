"""Transactional publication and detached reads of prepared PR snapshots."""

from dataclasses import dataclass, field, fields
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    CoverageReport,
    DefectPRLink,
    PRCoveragePair,
    PRDiffLine,
    PRDiffManifest,
    PREvent,
    PRSource,
    Repository,
    ReviewerAssignmentEvent,
    Snapshot,
    SnapshotActor,
    SnapshotDefect,
    SnapshotPR,
    SnapshotSource,
    SnapshotTeamMember,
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
    assignments: list[ReviewerAssignmentEvent] = field(default_factory=list)
    diff: PRDiffManifest | None = None
    lines: dict[int, PRDiffLine] = field(default_factory=dict)
    coverage_pair: PRCoveragePair | None = None


@dataclass
class SnapshotHistory:
    snapshot: Snapshot
    repository_github_id: int | None
    sources: dict[str, SnapshotSource]
    actors: dict[int, SnapshotActor]
    prs: dict[int, PRHistory]
    team_members: dict[int, SnapshotTeamMember] = field(default_factory=dict)
    defects: dict[int, SnapshotDefect] = field(default_factory=dict)
    defect_links: list[DefectPRLink] = field(default_factory=list)
    reports: dict[int, CoverageReport] = field(default_factory=dict)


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


def _write_history(
    session: Session, snapshot_id: int, data: SnapshotData, *, incremental=False
) -> None:
    for kind in () if incremental else SNAPSHOT_SOURCES:
        source = data.sources.get(kind) or SourceData(
            status="unknown", reason_code="not_provided"
        )
        session.add(
            SnapshotSource(
                snapshot_id=snapshot_id, source_kind=kind, **_columns(source)
            )
        )

    actors = []
    existing = {}
    if incremental and data.actors:
        existing = {
            row.external_key: row
            for row in session.scalars(
                select(SnapshotActor).where(
                    SnapshotActor.snapshot_id == snapshot_id,
                    SnapshotActor.external_key.in_(
                        [a.external_key for a in data.actors]
                    ),
                )
            )
        }
    for actor in data.actors:
        row = existing.get(actor.external_key)
        if row is None:
            row = SnapshotActor(snapshot_id=snapshot_id, **_columns(actor))
            session.add(row)
        elif row.actor_kind == "unknown":
            for key, value in _columns(actor).items():
                setattr(row, key, value)
        actors.append(row)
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
                **_columns(
                    pr,
                    "author_key",
                    "sources",
                    "events",
                    "assignments",
                    "diff",
                    "coverage_pair",
                ),
            )
        )
    session.flush()

    for member in data.team_members:
        session.add(
            SnapshotTeamMember(
                snapshot_id=snapshot_id,
                actor_id=actor_id(member.actor_key),
                **_columns(member, "actor_key"),
            )
        )
    defects = [
        SnapshotDefect(snapshot_id=snapshot_id, **_columns(d, "links"))
        for d in data.defects
    ]
    reports = [
        CoverageReport(snapshot_id=snapshot_id, **_columns(r)) for r in data.reports
    ]
    session.add_all(defects + reports)
    for pr in data.prs:
        for entry in pr.assignments:
            session.add(
                ReviewerAssignmentEvent(
                    snapshot_id=snapshot_id,
                    pr_number=pr.pr_number,
                    reviewer_id=actor_id(entry.reviewer_key),
                    requester_id=actor_id(entry.requester_key),
                    **_columns(entry, "reviewer_key", "requester_key"),
                )
            )
        if pr.diff:
            session.add(
                PRDiffManifest(
                    snapshot_id=snapshot_id,
                    pr_number=pr.pr_number,
                    **_columns(pr.diff, "lines"),
                )
            )
    session.flush()
    for defect, row in zip(data.defects, defects, strict=True):
        session.add_all(
            DefectPRLink(snapshot_id=snapshot_id, defect_id=row.id, **_columns(link))
            for link in defect.links
        )
    lines = {}
    for pr in data.prs:
        if pr.diff:
            for key in pr.diff.lines:
                path, side, number = key
                line = PRDiffLine(
                    snapshot_id=snapshot_id,
                    pr_number=pr.pr_number,
                    file_path=path,
                    side=side,
                    line_number=number,
                )
                session.add(line)
                lines[pr.pr_number, key] = line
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
                diff_line_id=lines[pr.pr_number, item.diff_line].id
                if item.diff_line
                else None,
                **_columns(item, "actor_key", "related_event", "diff_line"),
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
    report_ids = {report.source_key: report.id for report in reports}
    for pr in data.prs:
        pair = pr.coverage_pair
        if pair:
            session.add(
                PRCoveragePair(
                    snapshot_id=snapshot_id,
                    pr_number=pr.pr_number,
                    merge_event_id=events[pr.pr_number, *pair.merge_event].id
                    if pair.merge_event
                    else None,
                    before_report_id=report_ids[pair.before_report]
                    if pair.before_report is not None
                    else None,
                    after_report_id=report_ids[pair.after_report]
                    if pair.after_report is not None
                    else None,
                    **_columns(pair, "merge_event", "before_report", "after_report"),
                )
            )
    session.flush()


class SnapshotService:
    def __init__(self, engine: Engine):
        self._sessions = sessionmaker(engine)

    def save(self, data: SnapshotData) -> int:
        """Publish one new snapshot, rolling back all writes on any failure."""
        validate_snapshot(data)
        with self._sessions.begin() as session:
            snapshot = self.begin(session, data)
            _write_history(session, snapshot.id, data)
            self.publish(session, snapshot)
            return snapshot.id

    @staticmethod
    def begin(session: Session, data: SnapshotData) -> Snapshot:
        repo = data.repository
        snapshot = Snapshot(
            repository_id=_repository_id(session, repo),
            repository_full_name=f"{repo.owner_login}/{repo.name}",
            status="building",
            **_columns(
                data,
                "repository",
                "actors",
                "prs",
                "sources",
                "team_members",
                "defects",
                "reports",
            ),
        )
        session.add(snapshot)
        session.flush()
        return snapshot

    @staticmethod
    def append(session: Session, snapshot: Snapshot, data: SnapshotData) -> None:
        if snapshot.status != "building":
            raise ValueError("Snapshot already published")
        validate_snapshot(data)
        _write_history(session, snapshot.id, data, incremental=True)

    @staticmethod
    def publish(session: Session, snapshot: Snapshot) -> None:
        if snapshot.status != "building":
            raise ValueError("Snapshot already published")
        session.flush()
        snapshot.status = "ready"
        snapshot.finalized_at = func.clock_timestamp()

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

            def rows(model):
                return session.scalars(
                    select(model).where(model.snapshot_id == snapshot_id)
                )

            for assignment in session.scalars(
                select(ReviewerAssignmentEvent)
                .where(ReviewerAssignmentEvent.snapshot_id == snapshot_id)
                .order_by(
                    ReviewerAssignmentEvent.occurred_at, ReviewerAssignmentEvent.id
                )
            ):
                prs[assignment.pr_number].assignments.append(assignment)
            for diff in rows(PRDiffManifest):
                prs[diff.pr_number].diff = diff
            for line in rows(PRDiffLine):
                prs[line.pr_number].lines[line.id] = line
            for pair in rows(PRCoveragePair):
                prs[pair.pr_number].coverage_pair = pair
            return SnapshotHistory(
                snapshot=row[0],
                repository_github_id=row[1],
                sources={s.source_kind: s for s in sources},
                actors={a.id: a for a in actors},
                prs=prs,
                team_members={m.actor_id: m for m in rows(SnapshotTeamMember)},
                defects={d.id: d for d in rows(SnapshotDefect)},
                defect_links=list(rows(DefectPRLink)),
                reports={r.id: r for r in rows(CoverageReport)},
            )
