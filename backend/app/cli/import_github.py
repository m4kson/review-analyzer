"""Import one public sample, then verify the calculation with HTTP closed."""

import argparse
from datetime import date, datetime

from app.db.connection import get_engine
from app.integrations.github import GitHubClient
from app.integrations.github_errors import GitHubError
from app.services.calculations import CalculationService
from app.services.github_import import import_snapshot
from app.services.selection import Selection


def main():
    parser = argparse.ArgumentParser(
        description="Сохранить историю публичных PR GitHub и рассчитать метрики"
    )
    parser.add_argument("repository")
    parser.add_argument("--branch", required=True)
    parser.add_argument(
        "--from", type=date.fromisoformat, dest="period_from", required=True
    )
    parser.add_argument(
        "--to", type=date.fromisoformat, dest="period_to", required=True
    )
    parser.add_argument(
        "--cutoff", type=datetime.fromisoformat, dest="cutoff_at", required=True
    )
    parser.add_argument(
        "--queue-since",
        type=date.fromisoformat,
        help="Начало ограниченной истории очереди",
    )
    args = vars(parser.parse_args())
    repository = args.pop("repository")
    engine = get_engine()
    try:
        selection = Selection(**args)
        with GitHubClient() as client:
            history = import_snapshot(engine, client, repository, selection)
    except GitHubError as exc:
        parser.exit(1, f"{exc} · {exc.checkpoint}\n")
    except ValueError as exc:
        parser.error(str(exc))
    snapshot = history.snapshot
    print(
        f"{snapshot.repository_full_name} · {snapshot.target_branch} · снимок №{snapshot.id}"
    )
    print(snapshot.period_from, snapshot.period_to, "срез", snapshot.cutoff_at)
    print(
        f"PR {len(history.prs)}, событий {sum(len(p.events) for p in history.prs.values())}, "
        f"назначений {sum(len(p.assignments) for p in history.prs.values())}, участников {len(history.actors)}"
    )

    def describe(sources):
        return " ".join(
            f"{key}={s.status}({s.collected_count})"
            + (f"/{s.reason_code}" if s.reason_code else "")
            for key, s in sorted(sources.items())
        )

    print(describe(history.sources))
    for n, pr in history.prs.items():
        print(f"#{n} {pr.card.scope} {pr.card.cutoff_state}", describe(pr.sources))
    service = CalculationService(engine)
    result = service.get(
        service.run_all(snapshot.id, service.default_profile_version_id())
    )
    print(
        f"Метрик {len(result.metrics)} · http://127.0.0.1:8000/calculations/{result.run.id}"
    )


if __name__ == "__main__":
    main()
