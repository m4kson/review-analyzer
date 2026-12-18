"""Atomic FRT publication and detached reads of the stored evidence."""

from dataclasses import asdict, dataclass, field
from uuid import uuid4

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import (
    AnalysisRun,
    CalculationPR,
    EvaluationProfile,
    MetricObservation,
    MetricResult,
    ObservationEventLink,
    PREvent,
    ProfileVersion,
    Snapshot,
    SnapshotPR,
)
from app.services.metrics.frt import FRT, METHODOLOGY, Rules, calculate_frt
from app.services.snapshots import SnapshotHistory, SnapshotService

ENGINE_VERSION = "frt/1.0"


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
class Calculation:
    run: AnalysisRun
    metric: MetricResult
    prs: dict[int, PRResult]
    snapshot: Snapshot
    profile: ProfileVersion


def _store(
    session: Session,
    run: AnalysisRun,
    history: SnapshotHistory,
    rules: Rules,
    result: FRT,
) -> None:
    session.add(
        MetricResult(
            run_id=run.id,
            profile_version_id=run.profile_version_id,
            metric_code="FRT",
            raw_value=result.seconds,
            raw_status=result.status,
            raw_reason=result.reason,
            coverage_status=result.coverage_status,
            coverage_used=result.used,
            coverage_total=result.total,
            coverage_reason=result.coverage_reason,
            calculation_details={
                "methodology": METHODOLOGY,
                "rules": asdict(rules),
                "unit": "seconds",
                "coverage_unit": "pr",
                "formula": "median(first_response_at - pr_created_at)",
            },
        )
    )
    observations = {}
    for number, item in result.observations.items():
        key = {"run_id": run.id, "snapshot_id": run.snapshot_id, "pr_number": number}
        session.add(
            CalculationPR(
                **key,
                cohort_status=item.cohort,
                cohort_reason=item.reason if item.cohort != "included" else None,
            )
        )
        created = history.prs[number].card.pr_created_at
        status = {"measured": "included", "excluded": "excluded"}.get(
            item.status, "unavailable"
        )
        observations[number] = MetricObservation(
            **key,
            metric_code="FRT",
            subject_kind="pr",
            observation_key=f"pr:{number}",
            status=status,
            observed_value=item.seconds,
            reason_code=item.reason,
            details={
                "raw_status": item.status,
                "missing_sources": item.missing_sources,
                "start_basis": "snapshot_prs.pr_created_at" if created else None,
                "start_at": created.isoformat() if created else None,
            },
        )
    session.flush()
    session.add_all(observations.values())
    session.flush()
    for number, row in observations.items():
        for link in result.observations[number].links:
            session.add(
                ObservationEventLink(
                    observation_id=row.id,
                    run_id=run.id,
                    snapshot_id=run.snapshot_id,
                    pr_number=number,
                    **asdict(link),
                )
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
            _store(session, run, history, rules, calculate_frt(history, rules))
            session.flush()
            run.status = "succeeded"
            run.finished_at = func.clock_timestamp()
            return run.id

    def get(self, run_id: int) -> Calculation | None:
        """Read a successful FRT run without re-evaluating the profile or events."""
        with self._sessions() as session:
            row = session.execute(
                select(AnalysisRun, MetricResult, Snapshot, ProfileVersion)
                .select_from(AnalysisRun)
                .join(MetricResult)
                .join(Snapshot, AnalysisRun.snapshot_id == Snapshot.id)
                .join(
                    ProfileVersion, AnalysisRun.profile_version_id == ProfileVersion.id
                )
                .where(
                    AnalysisRun.id == run_id,
                    AnalysisRun.status == "succeeded",
                    MetricResult.metric_code == "FRT",
                )
            ).one_or_none()
            if row is None:
                return None
            run, metric, snapshot, profile = row
            rows = session.execute(
                select(CalculationPR, MetricObservation, SnapshotPR.title)
                .select_from(CalculationPR)
                .join(MetricObservation)
                .join_from(CalculationPR, SnapshotPR)
                .where(
                    CalculationPR.run_id == run_id,
                    MetricObservation.metric_code == "FRT",
                )
                .order_by(CalculationPR.pr_number)
            )
            prs = {
                pr.pr_number: PRResult(pr, obs, title=title) for pr, obs, title in rows
            }
            events = session.execute(
                select(ObservationEventLink, PREvent)
                .join(PREvent)
                .join(
                    MetricObservation,
                    ObservationEventLink.observation_id == MetricObservation.id,
                )
                .where(
                    ObservationEventLink.run_id == run_id,
                    MetricObservation.metric_code == "FRT",
                )
                .order_by(
                    PREvent.pr_number,
                    PREvent.occurred_at.asc().nulls_last(),
                    PREvent.id,
                )
            )
            for link, event in events:
                prs[link.pr_number].events.append(LinkedEvent(link, event))
            return Calculation(run, metric, prs, snapshot, profile)
