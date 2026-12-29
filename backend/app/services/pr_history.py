"""Read-only projections of a saved run. Never infer a response from current PR data."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import Numeric, Text, and_, case, cast, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.db.models import (
    AnalysisRun,
    CalculationPR,
    CalculationPRParticipant,
    CoverageReport,
    DefectPRLink,
    MaturityResult,
    MetricObservation,
    MetricResult,
    ObservationEventLink,
    PRCoveragePair,
    PREvent,
    ProfileVersion,
    PRSource,
    ReviewerAssignmentEvent,
    Snapshot,
    SnapshotActor,
    SnapshotPR,
)
from app.integrations.github import parse_repository

PAGE_SIZE = 10
STATES = {
    "draft": "Черновик",
    "waiting": "Ожидает ответа",
    "open": "Открыт",
    "merged": "Слит",
    "closed": "Закрыт без слияния",
    "unknown": "Неизвестно",
}
INCOMPLETE = "Неполная история"


class Filters(BaseModel):
    q: str = Field("", max_length=200)
    author: int = Field(0, ge=0, lt=2**63)
    state: Literal[
        "", "draft", "waiting", "open", "merged", "closed", "unknown", "incomplete"
    ] = ""
    unanswered: bool = False
    metric: str = Field("", max_length=5)
    via: str = Field("", pattern=r"^(?:[a-f0-9]{8})?$")
    actor: int = Field(0, ge=0, lt=2**63)
    outcome: Literal["", "included", "excluded", "positive", "negative"] = ""
    page: int = Field(1, ge=1, le=10**9)

    @property
    def code(self):
        return self.metric.upper()

    def params(self, **changes):
        return self.model_copy(update=changes).model_dump(exclude_defaults=True)


@dataclass
class RunHeader:
    run: AnalysisRun
    snapshot: Snapshot
    profile: ProfileVersion
    maturity: bool


def header(session: Session, run_id: int) -> RunHeader | None:
    row = session.execute(
        select(
            AnalysisRun, Snapshot, ProfileVersion, MaturityResult.run_id.is_not(None)
        )
        .select_from(AnalysisRun)
        .join(Snapshot)
        .join(ProfileVersion)
        .outerjoin(MaturityResult, MaturityResult.run_id == AnalysisRun.id)
        .where(
            AnalysisRun.id == run_id,
            AnalysisRun.status == "succeeded",
            Snapshot.status == "ready",
        )
    ).one_or_none()
    return RunHeader(*row) if row else None


def _actor_name():
    return func.coalesce(
        SnapshotActor.login, SnapshotActor.display_name, SnapshotActor.external_key
    )


def ru_actors(session: Session, run: AnalysisRun):
    """Include members with a stored observation of zero PRs."""
    return dict(
        session.execute(
            select(SnapshotActor.id, _actor_name())
            .join(
                MetricObservation,
                and_(
                    MetricObservation.actor_id == SnapshotActor.id,
                    MetricObservation.snapshot_id == SnapshotActor.snapshot_id,
                ),
            )
            .where(
                MetricObservation.run_id == run.id,
                MetricObservation.metric_code == "RU",
                SnapshotActor.snapshot_id == run.snapshot_id,
            )
            .order_by(_actor_name(), SnapshotActor.id)
        ).all()
    )


def _by_pr(run: AnalysisRun, code: str, actor: int):
    """One row per PR even when several defects or participants refer to it."""
    obs = MetricObservation
    where = (
        obs.run_id == run.id,
        obs.snapshot_id == run.snapshot_id,
        obs.metric_code == code,
    )
    if code not in ("RU", "DDR"):
        return (
            select(
                obs.pr_number,
                obs.observed_value.label("value"),
                obs.reason_code.label("reason"),
            )
            .where(*where, obs.pr_number.is_not(None))
            .subquery()
        )
    # Restrict the snapshot links to the actual observations of this run.
    if code == "RU":
        link = CalculationPRParticipant
        condition = and_(link.actor_id == obs.actor_id, link.run_id == obs.run_id)
    else:
        link = DefectPRLink
        condition = and_(
            link.defect_id == obs.defect_id, link.attribution_status == "confirmed"
        )
    query = (
        select(
            link.pr_number,
            func.nullif(func.count().filter(obs.status == "included"), 0).label(
                "value"
            ),
            func.min(obs.reason_code).label("reason"),
        )
        .select_from(obs)
        .join(link, and_(condition, link.snapshot_id == obs.snapshot_id))
        .where(
            *where,
            obs.details["pr_numbers"].contains(func.jsonb_build_array(link.pr_number)),
        )
    )
    if actor:
        query = query.where(obs.actor_id == actor)
    return query.group_by(link.pr_number).subquery()


def _base(run: AnalysisRun, filters: Filters):
    pr = SnapshotPR
    frt, ar = aliased(MetricObservation), aliased(MetricObservation)

    def observation(obs, code):
        return and_(
            obs.snapshot_id == pr.snapshot_id,
            obs.pr_number == pr.pr_number,
            obs.run_id == run.id,
            obs.metric_code == code,
        )

    # Queue-only PRs have no measured FRT in the cohort. Its RB decision can
    # still confirm absence of an answer, without supplying an FRT duration.
    waiting = frt.reason_code == "no_response"
    reason = frt.reason_code
    if filters.code:
        basis = _by_pr(run, filters.code, filters.actor)
        reason = basis.c.reason
        if filters.code == "RB":
            waiting = or_(waiting, reason == "awaiting_response")

    state = case(
        (pr.cutoff_state != "open", pr.cutoff_state),
        (pr.cutoff_draft.is_(True), "draft"),
        (pr.cutoff_draft.is_(None), "unknown"),
        (waiting, "waiting"),
        else_="open",
    )
    incomplete = or_(
        frt.details["raw_status"].astext == "incomplete_source",
        frt.reason_code.in_(
            ("incomplete_history", "uncertain_response", "unknown_lifecycle_end")
        ),
        ar.details["raw_status"].astext == "incomplete_source",
        select(PRSource.pr_number)
        .where(
            PRSource.snapshot_id == pr.snapshot_id,
            PRSource.pr_number == pr.pr_number,
            PRSource.source_kind.in_(
                ("detail", "timeline", "reviews", "issue_comments", "review_comments")
            ),
            cast(PRSource.status, Text).in_(("partial", "unavailable", "error")),
        )
        .exists(),
    )
    query = (
        select(
            pr.pr_number,
            pr.title,
            pr.pr_created_at,
            pr.author_id,
            pr.scope,
            _actor_name().label("author"),
            state.label("state"),
            incomplete.label("incomplete"),
            frt.observed_value.label("frt"),
            frt.reason_code.label("frt_reason"),
            ar.observed_value.label("participants"),
            ar.reason_code.label("ar_reason"),
            reason.label("reason"),
        )
        .select_from(pr)
        .join(CalculationPR)
        .outerjoin(SnapshotActor)
        .join(frt, observation(frt, "FRT"))
        .outerjoin(ar, observation(ar, "AR"))
        .where(
            pr.snapshot_id == run.snapshot_id,
            CalculationPR.run_id == run.id,
        )
    )
    if filters.code:
        value = cast(basis.c.value, Numeric).label("value")
        query = query.join(basis, basis.c.pr_number == pr.pr_number).add_columns(value)
        if filters.outcome:
            query = query.where(
                {
                    "positive": value == 1,
                    "negative": value == 0,
                    "included": value.is_not(None),
                    "excluded": value.is_(None),
                }[filters.outcome]
            )
    if filters.code != "RB":
        query = query.where(
            pr.scope == "cohort", CalculationPR.cohort_status != "outside_period"
        )
    return query, waiting, state, incomplete


def registry(session: Session, result: RunHeader, filters: Filters):
    run, code = result.run, filters.code
    metric = session.get(MetricResult, (run.id, code)) if code else None
    if code and not metric:
        return None
    if filters.actor and code != "RU":
        return None
    if filters.outcome and code in ("", "RU", "DDR"):
        return None
    if filters.outcome in ("positive", "negative") and code not in ("RR", "CAR", "RB"):
        return None
    actors = ru_actors(session, run) if code == "RU" else {}
    if filters.actor and filters.actor not in actors:
        return None
    query, waiting, state, incomplete = _base(run, filters)
    pr = SnapshotPR
    # Keep an author's option selected even when a narrower outcome has no matches.
    choices = query
    if filters.actor or filters.outcome:
        choices, *_ = _base(run, Filters(metric=filters.metric))
    authors = session.execute(
        choices.with_only_columns(pr.author_id, _actor_name())
        .distinct()
        .order_by(_actor_name(), pr.author_id)
    ).all()
    if term := filters.q.strip():
        query = query.where(
            or_(
                cast(pr.pr_number, Text) == term.removeprefix("#"),
                pr.title.icontains(term, autoescape=True),
            )
        )
    if filters.author:
        query = query.where(pr.author_id == filters.author)
    if filters.state:
        query = query.where(
            incomplete if filters.state == "incomplete" else state == filters.state
        )
    if filters.unanswered:
        query = query.where(waiting)
    total = session.scalar(query.with_only_columns(func.count()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    filters.page = min(filters.page, pages)
    rows = session.execute(
        query.order_by(pr.pr_created_at.desc().nulls_last(), pr.pr_number.desc())
        .limit(PAGE_SIZE)
        .offset((filters.page - 1) * PAGE_SIZE)
    ).all()
    return {
        "result": result,
        "filters": filters,
        "states": STATES | {"incomplete": INCOMPLETE},
        "metric": metric,
        "code": code,
        "actors": actors,
        "empty_actor": bool(
            filters.actor
            and not total
            and not session.scalar(
                select(CalculationPRParticipant.pr_number)
                .where(
                    CalculationPRParticipant.run_id == run.id,
                    CalculationPRParticipant.snapshot_id == run.snapshot_id,
                    CalculationPRParticipant.actor_id == filters.actor,
                )
                .limit(1)
            )
        ),
        "authors": authors,
        "total": total,
        "pages": pages,
        "rows": rows,
    }


def github_url(snapshot: Snapshot, card: SnapshotPR):
    if snapshot.origin != "github" or snapshot.selection_rule.get("demo"):
        return None
    try:
        repo = parse_repository(snapshot.repository_full_name)
    except ValueError:
        return None
    return f"https://github.com/{repo}/pull/{card.pr_number}"


def read_card(
    session: Session,
    result: RunHeader,
    number: int,
    filters: Filters,
    event_id: int | None = None,
    report_id: int | None = None,
):
    run, code = result.run, filters.code
    sid = run.snapshot_id

    def scoped(model):
        return select(model).where(model.snapshot_id == sid, model.pr_number == number)

    card = session.scalar(
        scoped(SnapshotPR).join(CalculationPR).where(CalculationPR.run_id == run.id)
    )
    if not card or (filters.actor and code != "RU"):
        return None
    observations = {
        obs.metric_code: obs
        for obs in session.scalars(
            scoped(MetricObservation).where(MetricObservation.run_id == run.id)
        )
    }
    if code in ("DDR", "RU"):
        basis = _by_pr(run, code, filters.actor)
        if not session.scalar(
            select(basis.c.pr_number).where(basis.c.pr_number == number)
        ):
            return None
    elif code and (
        code not in observations or (code != "RB" and card.scope != "cohort")
    ):
        return None
    events = session.scalars(
        scoped(PREvent).order_by(PREvent.occurred_at.asc().nulls_last(), PREvent.id)
    ).all()
    if event_id is not None and not any(e.id == event_id for e in events):
        return None
    assignments = session.scalars(
        scoped(ReviewerAssignmentEvent).order_by(
            ReviewerAssignmentEvent.occurred_at.asc().nulls_last(),
            ReviewerAssignmentEvent.id,
        )
    ).all()
    participants = session.scalars(
        scoped(CalculationPRParticipant)
        .where(CalculationPRParticipant.run_id == run.id)
        .order_by(CalculationPRParticipant.actor_id)
    ).all()
    ids = {
        card.author_id,
        *(e.actor_id for e in events),
        *(a.reviewer_id for a in assignments),
        *(p.actor_id for p in participants),
    }
    actors = dict(
        session.execute(
            select(SnapshotActor.id, _actor_name()).where(
                SnapshotActor.snapshot_id == sid, SnapshotActor.id.in_(ids - {None})
            )
        ).all()
    )
    sources = {s.source_kind: s for s in session.scalars(scoped(PRSource))}
    defects = []
    if code in ("DDR", "BER"):
        defects = session.execute(
            select(MetricObservation.defect_id, MetricObservation.reason_code)
            .join(
                DefectPRLink,
                and_(
                    DefectPRLink.snapshot_id == MetricObservation.snapshot_id,
                    DefectPRLink.defect_id == MetricObservation.defect_id,
                ),
            )
            .where(
                MetricObservation.run_id == run.id,
                MetricObservation.snapshot_id == sid,
                MetricObservation.metric_code == code,
                DefectPRLink.pr_number == number,
                DefectPRLink.attribution_status == "confirmed",
                MetricObservation.details["pr_numbers"].contains([number]),
            )
            .order_by(MetricObservation.defect_id)
        ).all()
    # RU records participation via the first qualifying action, just like AR.
    selected = observations.get("AR" if code == "RU" else code)
    links = {}
    if selected:
        links = {
            link.event_id: link
            for link in session.scalars(
                scoped(ObservationEventLink).where(
                    ObservationEventLink.run_id == run.id,
                    ObservationEventLink.observation_id == selected.id,
                )
            )
        }
    reports = {}
    if code == "TCI":
        pair = session.scalar(scoped(PRCoveragePair))
        for side in ("before", "after"):
            key = side + "_report_id"
            rid = selected.details.get(key)
            if rid is None:
                continue
            if not pair or rid != getattr(pair, key):
                return None
            report = session.get(CoverageReport, (sid, rid))
            if not report or report.sha != getattr(pair, side + "_sha"):
                return None
            reports[side] = report
    if report_id is not None and not any(r.id == report_id for r in reports.values()):
        return None
    return {
        "result": result,
        "card": card,
        "code": code,
        "observations": observations,
        "actors": actors,
        "participants": participants,
        "assignments": assignments,
        "sources": sources,
        "defects": defects,
        "reports": reports,
        "events": events,
        "links": links,
        "actor": filters.actor,
        "github": github_url(result.snapshot, card),
    }
