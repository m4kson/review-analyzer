"""One small public GitHub selection. Complete all HTTP before opening a transaction."""

from collections import Counter

from sqlalchemy import Engine

from app.integrations.github import API_VERSION, PR_ENDPOINTS, GitHubClient, Pages
from app.integrations.github_errors import GitHubError
from app.integrations.github_mapping import (
    Actors,
    absent_sources,
    identifier,
    limit,
    map_pull,
    source,
)
from app.services.selection import Selection, instant
from app.services.snapshot_data import (
    PRData,
    RepositoryData,
    SnapshotData,
    SourceData,
    validate_snapshot,
)
from app.services.snapshots import SnapshotHistory, SnapshotService


def _listing_sources(listing: Pages, selection: Selection, observed, created_at):
    cohort = source(listing, observed, selection.start)
    queue = source(listing, observed, selection.history_start or instant(created_at))
    dates = [t for p in listing.items if (t := instant(p.get("created_at")))]
    earliest = min(dates, default=None)
    if selection.history_start and (
        listing.bounded or (earliest and earliest < selection.history_start)
    ):
        limit(queue, "bounded_queue")
    for data in (cohort, queue):
        data.source_details.update(
            oldest_listed=earliest.isoformat() if earliest else None,
            newest_listed=max(dates).isoformat() if dates else None,
        )
        # A failed page cannot certify the requested lower bound.
        if listing.error or (
            data.observation_from and data.observation_from > selection.cutoff_at
        ):
            data.observation_from = None
    return cohort, queue


def _fetch_card(
    client: GitHubClient,
    repo: str,
    number: int,
    item: dict,
    local: Actors,
    selection: Selection,
) -> PRData:
    detail_error = None
    try:
        detail = client.pull(repo, number)
    except GitHubError as exc:
        if exc.interrupts:
            raise
        # Retain the known PR and mark the unavailable detailed card.
        detail, detail_error = item, exc
    if item.get("id") and detail.get("id") != item["id"]:
        raise GitHubError("pr_mismatch", "detail", number=number)
    pages = {k: client.history(repo, number, k) for k in PR_ENDPOINTS}
    return map_pull(
        detail, pages, local, client.clock(), selection.cutoff_at, detail_error
    )


def _check_coverage(
    card: PRData, selection: Selection, cohort: SourceData, queue: SourceData
):
    scope = card.scope
    if scope == "unclassified":
        card.scope_reason = (
            "unknown_base" if card.pr_created_at else "missing_created_at"
        )
        if not card.pr_created_at or card.pr_created_at >= selection.start:
            limit(cohort, card.scope_reason)
    if (
        scope == "unclassified"
        or card.cutoff_state == "unknown"
        or (
            card.cutoff_state == "open"
            and (card.cutoff_draft is None or not card.cutoff_base_ref)
        )
    ):
        limit(queue, "unknown_readiness")
    if not card.cutoff_base_ref:
        limit(queue, "unknown_base")


def collect(
    client: GitHubClient, repository: str, selection: Selection
) -> SnapshotData:
    started = client.clock()
    if selection.cutoff_at > started:
        raise ValueError("Срез не может находиться в будущем")
    project = client.repository(repository)
    owner, name = project["owner"]["login"], project["name"]
    repo = f"{owner}/{name}"
    repo_data = RepositoryData(
        github_id=project["id"],
        owner_login=owner,
        name=name,
        html_url=f"https://github.com/{repo}",
        default_branch=project.get("default_branch"),
        last_observed_at=client.clock(),
    )
    if selection.branch not in client.branches(repo):
        raise GitHubError("branch_not_found", "branches")

    def crossed_boundary(batch):
        # Descending creation order. Do not filter by today's base branch.
        return selection.history_start is not None and any(
            t and t < selection.history_start
            for t in (instant(p.get("created_at")) for p in batch)
        )

    listing = client.pulls(repo, stop=crossed_boundary)
    cohort, queue = _listing_sources(
        listing, selection, client.clock(), project.get("created_at")
    )
    actors = Actors()
    cards = []
    seen = set()
    skipped = Counter()
    for item in listing.items:
        number = identifier(item.get("number"))
        if number is None:
            limit(cohort, "invalid_pr_number")
            limit(queue, "invalid_pr_number")
            continue
        if number in seen:
            skipped["duplicate"] += 1
            continue
        seen.add(number)
        if not selection.candidate(item):
            # The snapshot contract only supports additional PRs *before*
            # the period. Do not publish a branch-wide backlog with a gap.
            created = instant(item.get("created_at"))
            if created and selection.end <= created <= selection.cutoff_at:
                limit(queue, "after_period_gap")
            skipped["outside_window"] += 1
            continue
        local = Actors()
        card = _fetch_card(client, repo, number, item, local, selection)
        scope = selection.scope(card)
        if scope is None:
            skipped["outside_branch_or_queue"] += 1
            continue
        card.scope = scope
        _check_coverage(card, selection, cohort, queue)
        for key, actor in local.items.items():
            if key not in actors.items or actors.items[key].actor_kind == "unknown":
                actors.items[key] = actor
        cards.append(card)

    finished = client.clock()
    scopes = {
        scope: sorted(p.pr_number for p in cards if p.scope == scope)
        for scope in ("cohort", "queue_history", "unclassified")
    }
    cohort.collected_count = len(scopes["cohort"])
    queue.collected_count = len(scopes["queue_history"])
    for data in (cohort, queue):
        data.source_details.update(
            scopes=scopes, skipped=dict(skipped), unique_listed=len(seen)
        )
        data.observation_through = selection.cutoff_at if not listing.error else None
    snapshot = SnapshotData(
        repository=repo_data,
        origin="github",
        target_branch=selection.branch,
        period_from=selection.period_from,
        period_to=selection.period_to,
        cutoff_at=selection.cutoff_at,
        selection_kind="period",
        selector_version="github/1.0",
        selection_rule={
            **selection.rule(),
            "api_version": API_VERSION,
            "scopes": scopes,
            "collected_through": finished.isoformat(),
        },
        collection_started_at=started,
        prs=tuple(cards),
        actors=tuple(actors.items.values()),
        sources={
            "pr_listing": cohort,
            "queue_history": queue,
            "team_roster": SourceData(
                status="not_requested",
                reason_code="no_team_roster",
                collected_at=finished,
            ),
            **absent_sources(finished),
        },
    )
    validate_snapshot(snapshot)
    return snapshot


def import_snapshot(
    engine: Engine, client: GitHubClient, repository: str, selection: Selection
) -> SnapshotHistory:
    data = collect(client, repository, selection)
    listing = data.sources["pr_listing"]
    if listing.status in ("error", "unavailable"):
        raise GitHubError(
            listing.reason_code,
            "pr_listing",
            status=listing.checkpoint.get("http_status"),
        )
    snapshots = SnapshotService(engine)
    history = snapshots.get(snapshots.save(data))
    if history is None:
        raise RuntimeError("Не удалось прочитать опубликованный снимок")
    return history
