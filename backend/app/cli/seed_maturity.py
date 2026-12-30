"""Install two educational snapshots and print URLs of saved results."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.connection import get_engine
from app.db.models import EvaluationProfile, ProfileVersion, Snapshot
from app.services.calculations import CalculationService
from app.services.metrics.registry import CATALOG

SCORES = dict(
    zip(
        CATALOG,
        [
            "0.25",
            "0.33",
            "0.67",
            "0.80",
            "0.85",
            "0.75",
            "0.60",
            "0.45",
            "0.25",
            "1",
            "0.75",
            "0.67",
        ],
        strict=True,
    )
)
MISSING = ("DDR", "BER", "RB", "RC")


def seed(engine):
    return seed_scores(
        engine,
        "MI-article",
        "Учебные данные",
        "Готовые баллы таблицы 6 статьи «Модель зрелости процесса code review»",
        [
            ("article-v1-A", "А · Все баллы", SCORES),
            (
                "article-v1-B",
                "Б · Четыре искусственных пропуска",
                {**SCORES, **dict.fromkeys(MISSING)},
            ),
        ],
    )


def seed_scores(engine, family_name, title, source, examples):
    service = CalculationService(engine)
    default = service.default_profile_version_id()
    with Session(engine) as session, session.begin():
        base = session.get(ProfileVersion, default, with_for_update=True)
        version = session.scalar(
            select(ProfileVersion)
            .join(EvaluationProfile)
            .where(
                EvaluationProfile.name == family_name,
                ProfileVersion.version_number == 1,
            )
        )
        if not version:
            family = EvaluationProfile(name=family_name)
            session.add(family)
            session.flush()
            version = ProfileVersion(
                profile_id=family.id,
                version_number=1,
                display_name=title,
                origin="educational",
                origin_details=source,
                methodology_version=base.methodology_version,
                status="published",
                published_at=func.now(),
                draft_policy=base.draft_policy,
                exclude_author=True,
                exclude_bots=True,
                general_comment_policy=base.general_comment_policy,
                unknown_actor_policy=base.unknown_actor_policy,
                ru_population=base.ru_population,
                rules=base.rules,
            )
            session.add(version)
            session.flush()
        pid = version.id
        ids = []
        for selector, label, scores in examples:
            snapshot = session.scalar(
                select(Snapshot).where(
                    Snapshot.origin == "educational",
                    Snapshot.selector_version == selector,
                    Snapshot.status == "ready",
                )
            )
            if not snapshot:
                snapshot = Snapshot(
                    origin="educational",
                    selection_kind="educational",
                    selector_version=selector,
                    selection_rule={"scores": scores},
                    educational_source=label,
                    status="ready",
                    finalized_at=func.now(),
                )
                session.add(snapshot)
                session.flush()
            ids.append(snapshot.id)
    return [service.run_all(s, pid) for s in ids]


if __name__ == "__main__":
    for key, run_id in zip("АБ", seed(get_engine())):
        print(f"Учебные данные {key} · http://127.0.0.1:8000/calculations/{run_id}")
