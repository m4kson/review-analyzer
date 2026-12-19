"""Atomic raw metric publication and detached reads of the stored evidence."""

from dataclasses import asdict, dataclass, field
from uuid import uuid4

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    AnalysisRun,
    CalculationPR,
    CalculationPRParticipant,
    EvaluationProfile,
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
from app.services.metrics.registry import CATALOG, calculate_all
from app.services.snapshots import SnapshotService

ENGINE_VERSION = "raw-metrics/1.0"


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


def _store(
    session: Session,
    run: AnalysisRun,
    ctx: Context,
    population: str,
    metrics: dict[str, Metric],
) -> None:
    if metrics.keys() != CATALOG.keys():
        raise ValueError("Incomplete metric catalog")
    for n, item in ctx.frt.observations.items():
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
        unit, coverage_unit, formula = CATALOG[code]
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
                    "rules": asdict(ctx.rules) | {"ru_population": population},
                    "unit": unit,
                    "coverage_unit": coverage_unit,
                    "formula": formula,
                    **result.details,
                },
            )
        )
    session.flush()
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
                    Rules.from_profile(version)
                except ValueError:
                    continue
                available.append(version)
            return available

    def default_profile_version_id(self) -> int:
        """The demonstration version installed by migration 0002_frt."""
        with self._sessions() as session:
            return session.scalars(
                select(ProfileVersion.id)
                .join(EvaluationProfile)
                .where(
                    EvaluationProfile.name == "FRT",
                    ProfileVersion.version_number == 1,
                    ProfileVersion.status == "published",
                    ProfileVersion.origin == "demonstration",
                    ProfileVersion.methodology_version == METHODOLOGY,
                )
            ).one()

    def run_frt(self, snapshot_id: int, profile_version_id: int) -> int:
        """Compatibility entry point used by the FRT page. New runs store all metrics."""
        return self.run_all(snapshot_id, profile_version_id)

    def run_all(self, snapshot_id: int, profile_version_id: int) -> int:
        history = self._snapshots.get(snapshot_id)
        if history is None or history.snapshot.origin not in ("github", "fixture"):
            raise ValueError("Expected a ready PR snapshot")
        with self._sessions.begin() as session:
            profile = session.get(ProfileVersion, profile_version_id)
            if profile is None or profile.status != "published":
                raise ValueError("Expected a published profile version")
            rules = Rules.from_profile(profile)
            run = AnalysisRun(
                snapshot_id=snapshot_id,
                profile_version_id=profile_version_id,
                request_key=uuid4(),
                engine_version=ENGINE_VERSION,
                status="running",
                started_at=func.now(),
            )
            session.add(run)
            session.flush()
            ctx = Context.build(history, rules)
            metrics = calculate_all(ctx, profile.ru_population)
            _store(session, run, ctx, profile.ru_population, metrics)
            session.flush()
            run.status = "succeeded"
            run.finished_at = func.clock_timestamp()
            return run.id

    def get(self, run_id: int) -> Calculation | None:
        """Read both legacy FRT-only runs and the full catalog, without recomputation."""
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
            for obs in session.scalars(
                select(MetricObservation)
                .where(MetricObservation.run_id == run_id)
                .order_by(
                    MetricObservation.pr_number, MetricObservation.observation_key
                )
            ):
                stored = StoredFinding(obs)
                observations[obs.metric_code].append(stored)
                by_id[obs.id] = stored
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

            # The step 05 templates still consume the FRT projection exclusively.
            frt = {f.observation.pr_number: f for f in observations["FRT"]}
            prs = {}
            for pr, title in session.execute(
                select(CalculationPR, SnapshotPR.title)
                .join(SnapshotPR)
                .where(CalculationPR.run_id == run_id)
                .order_by(CalculationPR.pr_number)
            ):
                finding = frt[pr.pr_number]
                prs[pr.pr_number] = PRResult(
                    pr, finding.observation, finding.events, title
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
            )
