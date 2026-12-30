"""Atomic metric and maturity publication and detached reads of the stored evidence."""

import json
from dataclasses import asdict, dataclass, field
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    AnalysisRun,
    CalculationPR,
    CalculationPRParticipant,
    EvaluationProfile,
    MaturityResult,
    MetricObservation,
    MetricResult,
    ObservationEventLink,
    PREvent,
    ProfileVersion,
    Snapshot,
    SnapshotPR,
)
from app.services.metrics.common import Context, Metric
from app.services.metrics.frt import METHODOLOGY, Rules
from app.services.metrics.maturity import aggregate, decimal
from app.services.metrics.registry import CATALOG, calculate_all
from app.services.pr_history import ru_actors
from app.services.profiles import VERSION, edited, publish, validate
from app.services.snapshots import SnapshotService

ENGINE_VERSION = "raw-metrics/1.0+mi/1.0"


@dataclass
class LinkedEvent:
    link: ObservationEventLink
    event: PREvent


@dataclass
class PRResult:
    selection: CalculationPR
    observation: MetricObservation
    events: list[LinkedEvent] = field(default_factory=list)
    title: str | None = None
    scope: str = "cohort"


@dataclass
class StoredFinding:
    observation: MetricObservation
    events: list[LinkedEvent] = field(default_factory=list)


@dataclass
class Calculation:
    run: AnalysisRun
    metric: MetricResult
    prs: dict[int, PRResult]
    snapshot: Snapshot
    profile: ProfileVersion

    metrics: dict[str, MetricResult]
    observations: dict[str, list[StoredFinding]]
    participants: list[CalculationPRParticipant]
    maturity: dict | None = None
    reviewer_names: dict[int, str] = field(default_factory=dict)


def _store(
    session: Session,
    run: AnalysisRun,
    ctx: Context | None,
    population: str,
    metrics: dict[str, Metric],
    report: dict,
) -> None:
    if metrics.keys() != CATALOG.keys():
        raise ValueError("Incomplete metric catalog")
    for n, item in ctx.frt.observations.items() if ctx else ():
        session.add(
            CalculationPR(
                run_id=run.id,
                snapshot_id=run.snapshot_id,
                pr_number=n,
                cohort_status=item.cohort,
                cohort_reason=item.reason if item.cohort != "included" else None,
            )
        )
    for code, result in metrics.items():
        definition = CATALOG[code]
        decision = report["rows"][code]
        limitation = result.coverage_reason
        if result.coverage_status != "complete" and not limitation:
            limitation = result.reason or (
                "unknown_population"
                if result.total is None
                else "empty_population"
                if not result.total
                else "missing_observations"
            )
        session.add(
            MetricResult(
                run_id=run.id,
                profile_version_id=run.profile_version_id,
                metric_code=code,
                score=decimal(decision["score"]),
                admitted=decision["admitted"],
                normalization_status=decision["normalization"],
                admission_reason=decision["reason"],
                raw_value=result.value,
                raw_status=result.status,
                raw_reason=result.reason,
                numerator=result.numerator,
                denominator=result.denominator,
                coverage_status=result.coverage_status,
                coverage_used=result.used,
                coverage_total=result.total,
                coverage_reason=limitation,
                calculation_details={
                    "methodology": METHODOLOGY,
                    "rules": asdict(ctx.rules) | {"ru_population": population}
                    if ctx
                    else {},
                    "unit": definition.unit,
                    "coverage_unit": definition.coverage_unit,
                    "formula": definition.formula,
                    **result.details,
                },
            )
        )
    session.flush()
    model = report["model"]
    session.add(
        MaturityResult(
            run_id=run.id,
            methodology_version=VERSION,
            status=model["status"],
            completeness=decimal(model["k"]),
            lower_bound=decimal(model["low"]),
            upper_bound=decimal(model["high"]),
            value=decimal(model["value"]),
            report=json.loads(json.dumps(report, default=str)),
        )
    )
    if ctx is None:
        return
    for n, item in ctx.cohort.items():
        for actor_id, event in item.participants.items():
            session.add(
                CalculationPRParticipant(
                    run_id=run.id,
                    snapshot_id=run.snapshot_id,
                    pr_number=n,
                    actor_id=actor_id,
                    first_qualifying_event_id=event.id,
                )
            )
    evidence = []
    for code, result in metrics.items():
        for item in result.rows:
            kind, number = item.subject, item.number
            status = {"measured": "included", "excluded": "excluded"}.get(
                item.status, "unavailable"
            )
            row = MetricObservation(
                run_id=run.id,
                snapshot_id=run.snapshot_id,
                metric_code=code,
                subject_kind=kind,
                observation_key=f"{kind}:{number}",
                pr_number=number
                if kind in ("pr", "diff_pr", "coverage_pair")
                else None,
                actor_id=number if kind == "actor" else None,
                defect_id=number if kind == "defect" else None,
                diff_pr_number=number if kind == "diff_pr" else None,
                pair_pr_number=number if kind == "coverage_pair" else None,
                status=status,
                observed_value=item.value,
                reason_code=item.reason,
                numerator=item.numerator,
                denominator=item.denominator,
                details={"raw_status": item.status, **item.details},
            )
            session.add(row)
            if item.links:
                evidence.append((row, item.links))
    session.flush()
    for row, links in evidence:
        session.add_all(
            ObservationEventLink(
                observation_id=row.id,
                run_id=run.id,
                snapshot_id=run.snapshot_id,
                pr_number=row.pr_number,
                **asdict(link),
            )
            for link in links
        )


class CalculationService:
    def __init__(self, engine: Engine):
        self._snapshots = SnapshotService(engine)
        self._sessions = sessionmaker(engine)

    def list_frt_profiles(self) -> list[ProfileVersion]:
        """Only published versions supported by the current FRT calculator."""
        with self._sessions() as session:
            versions = session.scalars(
                select(ProfileVersion)
                .where(
                    ProfileVersion.status == "published",
                    ProfileVersion.methodology_version == METHODOLOGY,
                )
                .order_by(
                    ProfileVersion.display_name,
                    ProfileVersion.version_number.desc(),
                    ProfileVersion.id,
                )
            )
            available = []
            for version in versions:
                try:
                    if (
                        "scoring" not in version.rules
                        or version.origin == "educational"
                    ):
                        continue
                    validate(version.rules["scoring"])
                    Rules.from_profile(version)
                except ValueError:
                    continue
                available.append(version)
            return available

    def default_profile_version_id(self) -> int:
        """The demonstration version installed by migration 0004_maturity."""
        with self._sessions() as session:
            return session.scalars(
                select(ProfileVersion.id)
                .join(EvaluationProfile)
                .where(
                    EvaluationProfile.name == "MI",
                    ProfileVersion.version_number == 1,
                    ProfileVersion.status == "published",
                    ProfileVersion.origin == "demonstration",
                    ProfileVersion.methodology_version == METHODOLOGY,
                )
            ).one()

    def run_frt(self, snapshot_id: int, profile_version_id: int) -> int:
        """Compatibility entry point for callers of the original FRT service."""
        return self.run_all(snapshot_id, profile_version_id)

    def run_all(
        self,
        snapshot_id: int,
        profile_version_id: int,
        fields: dict | None = None,
        *,
        request_key: UUID | None = None,
    ) -> int:
        history = self._snapshots.get(snapshot_id)
        if history is None or history.snapshot.origin not in (
            "github",
            "fixture",
            "educational",
        ):
            raise ValueError("Expected a ready PR snapshot")
        with self._sessions.begin() as session:
            return self._calculate(
                session, history, profile_version_id, fields, request_key
            )

    def recalculate_pair(
        self, a: int, b: int, profile_version_id: int
    ) -> tuple[int, int]:
        """Both new runs and their provenance commit together."""
        if a == b:
            raise ValueError("Choose different runs")
        with self._sessions.begin() as session:
            results = []
            for source_id in (a, b):
                source = session.get(AnalysisRun, source_id)
                if not source or source.status != "succeeded":
                    raise ValueError("Run unavailable")
                history = self._snapshots.get(source.snapshot_id)
                if history is None or history.snapshot.origin not in (
                    "github",
                    "fixture",
                ):
                    raise ValueError("Expected a ready PR snapshot")
                results.append(
                    self._calculate(
                        session, history, profile_version_id, source_id=source_id
                    )
                )
            return results[0], results[1]

    def _calculate(
        self,
        session,
        history,
        profile_version_id,
        fields=None,
        request_key=None,
        *,
        source_id=None,
    ):
        snapshot_id = history.snapshot.id
        if request_key is not None:
            # A replacement worker may arrive while a long calculation commits.
            session.execute(
                select(Snapshot.id).where(Snapshot.id == snapshot_id).with_for_update()
            )
            saved = session.scalar(
                select(AnalysisRun).where(AnalysisRun.request_key == request_key)
            )
            if saved:
                if (saved.snapshot_id, saved.profile_version_id, saved.status) != (
                    snapshot_id,
                    profile_version_id,
                    "succeeded",
                ):
                    raise ValueError("Calculation key mismatch")
                return saved.id
        profile = session.get(ProfileVersion, profile_version_id)
        if profile is None or profile.status != "published":
            raise ValueError("Expected a published profile version")
        educational = history.snapshot.origin == "educational"
        if (
            educational != (profile.origin == "educational")
            or "scoring" not in profile.rules
        ):
            raise ValueError("Incompatible profile")
        policy = profile.rules["scoring"]
        if fields is not None:
            if educational:
                raise ValueError("Fixed educational scores")
            policy = edited(policy, fields)
            profile = publish(session, profile, policy)
        validate(policy)
        rules = Rules.from_profile(profile)
        run = AnalysisRun(
            snapshot_id=snapshot_id,
            profile_version_id=profile.id,
            request_key=request_key or uuid4(),
            engine_version=ENGINE_VERSION,
            status="running",
            started_at=func.now(),
        )
        session.add(run)
        session.flush()
        if educational:
            supplied = history.snapshot.selection_rule["scores"]
            ctx = None
            metrics = {
                c: Metric(
                    [], None, 0, None, status="no_observation", reason="educational"
                )
                for c in CATALOG
            }
        else:
            supplied = None
            ctx = Context.build(history, rules)
            metrics = calculate_all(ctx, profile.ru_population)
        report = aggregate(policy, metrics, supplied)
        report["policy"] = policy
        if source_id is not None:
            report["source_run_id"] = source_id
        _store(session, run, ctx, profile.ru_population, metrics, report)
        session.flush()
        run.status = "succeeded"
        run.finished_at = func.clock_timestamp()
        return run.id

    def get(self, run_id: int, *, for_metric: str | None = None) -> Calculation | None:
        """Load a run, optionally limiting evidence to the requested web panel.

        The web view shares the FRT projection for PR numbers and titles.
        Links and event bodies are read separately when opening a single PR.
        """
        with self._sessions() as session:
            row = session.execute(
                select(AnalysisRun, Snapshot, ProfileVersion)
                .select_from(AnalysisRun)
                .join(Snapshot)
                .join(ProfileVersion)
                .where(AnalysisRun.id == run_id, AnalysisRun.status == "succeeded")
            ).one_or_none()
            if row is None:
                return None
            run, snapshot, profile = row
            metrics = {
                m.metric_code: m
                for m in session.scalars(
                    select(MetricResult).where(MetricResult.run_id == run_id)
                )
            }
            if "FRT" not in metrics:
                return None
            observations = {code: [] for code in metrics}
            by_id = {}
            query = select(MetricObservation).where(MetricObservation.run_id == run_id)
            if for_metric is not None:
                query = query.where(
                    MetricObservation.metric_code.in_(("FRT", for_metric))
                )
            for obs in session.scalars(
                query.order_by(
                    MetricObservation.pr_number, MetricObservation.observation_key
                )
            ):
                stored = StoredFinding(obs)
                observations[obs.metric_code].append(stored)
                by_id[obs.id] = stored
            participants = []
            reviewer_names = ru_actors(session, run) if for_metric == "RU" else {}
            if for_metric is None:
                for link, event in session.execute(
                    select(ObservationEventLink, PREvent)
                    .join(PREvent)
                    .where(ObservationEventLink.run_id == run_id)
                    .order_by(
                        PREvent.pr_number,
                        PREvent.occurred_at.asc().nulls_last(),
                        PREvent.id,
                    )
                ):
                    by_id[link.observation_id].events.append(LinkedEvent(link, event))
                participants = list(
                    session.scalars(
                        select(CalculationPRParticipant)
                        .where(CalculationPRParticipant.run_id == run_id)
                        .order_by(
                            CalculationPRParticipant.pr_number,
                            CalculationPRParticipant.actor_id,
                        )
                    )
                )

            # Keep the FRT projection for the metric and PR panels.
            frt = {f.observation.pr_number: f for f in observations["FRT"]}
            prs = {}
            for pr, title, scope in session.execute(
                select(CalculationPR, SnapshotPR.title, SnapshotPR.scope)
                .join(SnapshotPR)
                .where(CalculationPR.run_id == run_id)
                .order_by(CalculationPR.pr_number)
            ):
                finding = frt[pr.pr_number]
                prs[pr.pr_number] = PRResult(
                    pr, finding.observation, finding.events, title, scope
                )
            return Calculation(
                run,
                metrics["FRT"],
                prs,
                snapshot,
                profile,
                metrics,
                observations,
                participants,
                session.scalar(
                    select(MaturityResult.report).where(MaturityResult.run_id == run_id)
                ),
                reviewer_names,
            )
