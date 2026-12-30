"""Offline comparison cases. All ordinary facts come from synthetic review events."""

from copy import deepcopy
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.cli.seed_demo import CUTOFF, START, _pr, demo_data
from app.cli.seed_maturity import seed_scores
from app.db.connection import get_engine
from app.db.models import ProfileVersion, Snapshot
from app.services.calculations import CalculationService
from app.services.metrics.registry import CATALOG
from app.services.profiles import publish
from app.services.snapshot_data import EventData, SourceData
from app.services.snapshots import SnapshotService


def period(offset, total, answered, hours, approvals, changes=0):
    data = demo_data()
    data.selector_version = "comparison/1"
    start = START - timedelta(days=offset)
    data.period_from = start.date()
    data.period_to = data.period_from + timedelta(days=6)
    data.cutoff_at = start + timedelta(days=10)
    data.sources["pr_listing"] = SourceData(status="complete", collected_count=total)
    cards = []
    for i in range(total):
        response = start + timedelta(hours=hours)
        comments = ()
        if i < answered:
            comments = (
                EventData(
                    source_kind="issue_comments",
                    source_key="first",
                    event_kind="issue_comment",
                    actor_key="maria",
                    occurred_at=response,
                    time_basis="published",
                    observed_at=CUTOFF,
                    raw_payload={},
                ),
            )
        card = _pr(1000 + 100 * offset + i, f"Контрольный PR {i + 1}", start, comments)
        states = ()
        if i < approvals:
            states = ("approved",)
        elif i < approvals + changes:
            states = ("changes_requested", "approved")
        card.events += tuple(
            EventData(
                source_kind="reviews",
                source_key=state,
                event_kind="review_submitted",
                review_state=state,
                actor_key="maria",
                occurred_at=response + timedelta(hours=j + 1),
                time_basis="published",
                commit_sha="ab"[j] * 40,
                observed_at=CUTOFF,
                raw_payload={},
            )
            for j, state in enumerate(states)
        )
        card.sources["reviews"] = SourceData(
            status="complete", collected_count=len(states)
        )
        cards.append(card)
    data.prs = tuple(cards)
    return data


def seed(engine):
    service = CalculationService(engine)
    snapshots = SnapshotService(engine)
    pid = service.default_profile_version_id()
    ids = []
    for data in (
        period(28, 20, 18, 32, 10),
        period(14, 24, 21, 20, 18),
        period(0, 20, 19, 20, 15, 4),
    ):
        with Session(engine) as session:
            sid = session.scalar(
                select(Snapshot.id).where(
                    Snapshot.origin == "fixture",
                    Snapshot.selector_version == data.selector_version,
                    Snapshot.status == "ready",
                    Snapshot.period_from == data.period_from,
                )
            )
        ids.append(sid or snapshots.save(data))
    with Session(engine) as session, session.begin():
        base = session.get(ProfileVersion, pid)
        policy = deepcopy(base.rules["scoring"])
        policy["metrics"]["FRT"]["T"] = "12"
        alt = session.scalar(
            select(ProfileVersion.id).where(
                ProfileVersion.profile_id == base.profile_id,
                ProfileVersion.status == "published",
                ProfileVersion.rules["scoring"] == policy,
            )
        )
        alt = alt or publish(session, base, policy).id
    a, b, d = (service.run_all(sid, pid) for sid in ids)
    other = service.run_all(ids[1], alt)
    scores = dict.fromkeys(CATALOG, "0.6") | {"RCT": "0.8", "TTM": "0.1"}
    examples = [
        ("comparison-" + key, "Сравнение · " + label, scores | diff)
        for key, label, diff in [
            ("all", "все баллы", {}),
            ("ttm", "без TTM", {"TTM": None}),
            ("rct", "без RCT", {"RCT": None}),
            ("frt", "без FRT", {"FRT": None}),
        ]
    ]
    full, partial, left, right = seed_scores(
        engine,
        "MI-comparison",
        "Контрольные баллы",
        "Синтетические баллы задачи 12 для проверки состава метрик",
        examples,
    )
    return {
        "А": (a, b),
        "Б": (full, partial),
        "В": (left, right),
        "Г": (a, other),
        "Д": (a, d),
    }


if __name__ == "__main__":
    for key, (a, b) in seed(get_engine()).items():
        print(f"{key} · http://127.0.0.1:8004/calculations/{a}/compare?b={b}")
