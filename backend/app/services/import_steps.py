"""One checked-out operation at a time. Only fetch() performs HTTP."""

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from sqlalchemy import delete, func, select
from sqlalchemy.orm import defer

from app.db.models import PRSource, SnapshotPR, SnapshotSource
from app.integrations.github import API_VERSION, PR_ENDPOINTS, Pages
from app.integrations.github_errors import GitHubError
from app.integrations.github_mapping import (
    Actors,
    absent_sources,
    identifier,
    limit,
    map_pull,
)
from app.services.github_import import _check_coverage, _listing_sources
from app.services.selection import Selection, instant
from app.services.snapshot_data import RepositoryData, SnapshotData, SourceData
from app.services.snapshots import SnapshotService, _columns

SOURCES = ("detail", *PR_ENDPOINTS)
STAGES = ("pr_listing", *SOURCES, "save_pr", "publish", "calculate", "done")


def initial(project, selection, now, demo, *, codecov=False):
    return SnapshotData(
        repository=RepositoryData(
            github_id=project["id"],
            owner_login=project["owner"]["login"],
            name=project["name"],
            default_branch=project.get("default_branch"),
            html_url=f"https://github.com/{project['owner']['login']}/{project['name']}",
            last_observed_at=now,
        ),
        origin="github",
        codecov_requested=codecov,
        target_branch=selection.branch,
        period_from=selection.period_from,
        period_to=selection.period_to,
        cutoff_at=selection.cutoff_at,
        selection_kind="period",
        selector_version="github/1.0",
        collection_started_at=now,
        sources={},
        selection_rule={
            **selection.rule(),
            "api_version": API_VERSION,
            "demo": demo,
            "codecov_requested": codecov,
            "repository_created_at": project.get("created_at"),
            "repository_id": project["id"],
        },
    )


def selection_of(snapshot):
    start = instant(snapshot.selection_rule["queue_from"])
    return Selection(
        branch=snapshot.target_branch,
        period_from=snapshot.period_from,
        period_to=snapshot.period_to,
        cutoff_at=snapshot.cutoff_at,
        queue_since=start.date() if start else None,
    )


def listing(session, job):
    return session.get(
        SnapshotSource,
        (job.snapshot_id, "pr_listing"),
        options=[defer(SnapshotSource.source_details)],
    )


def progress(session, job):
    if job.total_prs is None:
        return 0
    count = session.scalar(
        select(func.count())
        .select_from(SnapshotPR)
        .where(
            SnapshotPR.snapshot_id == job.snapshot_id,
            SnapshotPR.scope_reason.is_distinct_from("import_pending"),
        )
    )
    return count + len(listing(session, job).checkpoint.get("excluded", []))


@dataclass(frozen=True)
class Operation:
    source: str
    number: int | None
    page: int
    boundary: str | None = None
    observed: datetime | None = None
    attempt: int = 0


def operation(session, job):
    row = listing(session, job)
    number = None
    if job.stage in SOURCES or job.stage == "save_pr":
        number = row.checkpoint["numbers"][job.processed_prs]
        row = session.get(
            PRSource,
            (job.snapshot_id, number, job.stage),
            options=[defer(PRSource.source_details)],
        )
    cp = row.checkpoint if row else {}
    return Operation(
        job.stage,
        number,
        cp.get("next_page", 1),
        cp.get("boundary"),
        row.collected_at if row else None,
        cp.get("attempt", 0),
    )


def boundary(items):
    keys = [
        (
            r.get("id"),
            r.get("number"),
            r.get("sha"),
            (r.get("subject") or {}).get("id"),
            r.get("event"),
        )
        for r in items
    ]
    return sha256(json.dumps(keys).encode()).hexdigest()


def fetch(client, repo, op, *, resuming=False, skip=False):
    if skip:
        return Pages(
            [],
            0,
            GitHubError(
                "forbidden", op.source, number=op.number, page=op.page, status=403
            ),
        ), False
    try:
        if op.source == "detail":
            return Pages([client.pull(repo, op.number)], 1), False
        changed = False
        if (
            resuming
            and op.page > 1
            and op.boundary
            and (
                op.source == "pr_listing"
                or (
                    op.observed and (client.clock() - op.observed).total_seconds() >= 60
                )
            )
        ):
            # Compare the previous boundary only. It is never applied a second time.
            old = client.page(repo, op.source, op.number, op.page - 1)
            changed = not old.bounded or boundary(old.items) != op.boundary
        return client.page(repo, op.source, op.number, op.page), changed
    except GitHubError as exc:
        if (
            exc.interrupts
            or exc.code in ("timeout", "network_error", "server_error", "forbidden")
            or op.source == "pr_listing"
        ):
            raise
        return Pages([], 0, exc), False


def _compact(item):
    fields = (
        "id",
        "number",
        "title",
        "html_url",
        "user",
        "state",
        "created_at",
        "merged_at",
        "closed_at",
        "draft",
        "merge_commit_sha",
    )
    card = {key: item.get(key) for key in fields}
    for ref in ("base", "head"):
        card[ref] = {k: (item.get(ref) or {}).get(k) for k in ("ref", "sha")}
    return card


def _store_listing(job, row, selection, batch):
    details = row.source_details
    cards = details.get("cards", {})
    seen = set(details.get("seen", []))
    oldest = instant(details.get("oldest_listed"))
    newest = instant(details.get("newest_listed"))
    for item in batch.items:
        created = instant(item.get("created_at"))
        if created:
            oldest = min(oldest or created, created)
            newest = max(newest or created, created)
        n = identifier(item.get("number"))
        if not n:
            details["error"] = "invalid_pr_number"
        elif n not in seen:
            seen.add(n)
            if selection.candidate(item):
                cards[str(n)] = _compact(item)
            elif created and selection.end <= created <= selection.cutoff_at:
                details["gap"] = True
    row.collected_count = len(cards)
    row.source_details = {
        **details,
        "cards": cards,
        "seen": sorted(seen),
        "oldest_listed": oldest.isoformat() if oldest else None,
        "newest_listed": newest.isoformat() if newest else None,
    }
    bounded = bool(
        selection.history_start and oldest and oldest < selection.history_start
    )
    if batch.bounded and not bounded:
        return
    numbers = sorted(map(int, cards))
    job.total_prs = len(numbers)
    row.checkpoint = {"numbers": numbers, "excluded": []}
    job.stage = "detail" if numbers else "publish"


def record(session, job, snapshot, op, batch, changed, now):
    selection = selection_of(snapshot)
    row = listing(session, job)
    if op.number is not None:
        n = op.number
        if op.source == "detail":
            item = row.source_details["cards"][str(n)]
            if batch.items and item["id"] and item["id"] != batch.items[0].get("id"):
                raise GitHubError("pr_mismatch", "detail", number=n)
            session.add(
                SnapshotPR(
                    snapshot_id=snapshot.id,
                    pr_number=n,
                    scope="unclassified",
                    scope_reason="import_pending",
                    observed_at=now,
                    cutoff_state="unknown",
                )
            )
            session.flush()
        row = session.get(PRSource, (snapshot.id, n, op.source))
        if row is None:
            row = PRSource(
                snapshot_id=snapshot.id,
                pr_number=n,
                source_kind=op.source,
                status="pending",
                source_details={},
                checkpoint={},
            )
            session.add(row)
    data = {
        **row.source_details,
        "pages": row.source_details.get("pages", 0) + batch.pages,
        "received": row.source_details.get("received", 0) + len(batch.items),
    }
    if changed:
        data["error"] = "pagination_changed"
    if batch.error:
        data.update(error=batch.error.code, position=batch.error.checkpoint)
    row.source_details = data
    row.collected_at = now
    row.checkpoint = {
        "next_page": op.page + 1,
        "boundary": boundary(batch.items),
        "attempt": job.attempt_count,
    }
    if op.source == "pr_listing":
        _store_listing(job, row, selection, batch)
        return
    # The complete PR replaces these temporary payloads atomically at save_pr.
    items = data.get("items", []) + batch.items
    row.source_details = {**data, "items": items}
    row.collected_count = len(items)
    if not batch.bounded:
        row.checkpoint = {"complete": True}
        row.reason_code = data.get("error")
        row.status = (
            ("partial" if data["pages"] else "unavailable")
            if row.reason_code
            else "complete"
        )
        job.stage = STAGES[STAGES.index(op.source) + 1]


def _pages(data, source, number):
    pos = data.get("position", {})
    error = (
        GitHubError(
            data["error"],
            source,
            number=number,
            page=pos.get("page", data["pages"]),
            status=pos.get("http_status"),
        )
        if data.get("error")
        else None
    )
    return Pages(data.get("items", []), data["pages"], error)


def save_pr(session, job, snapshot, number, now):
    key = (snapshot.id, number)
    listing_row = listing(session, job)
    items = dict(listing_row.source_details["cards"])
    pages = {
        name: _pages(session.get(PRSource, (*key, name)).source_details, name, number)
        for name in SOURCES
    }
    detail = pages.pop("detail")
    selection = selection_of(snapshot)
    actors = Actors()
    card = map_pull(
        detail.items[0] if detail.items else items[str(number)],
        pages,
        actors,
        now,
        selection.cutoff_at,
        detail.error,
    )
    session.execute(
        delete(PRSource).where(
            PRSource.snapshot_id == snapshot.id, PRSource.pr_number == number
        )
    )
    placeholder = session.get(SnapshotPR, key)
    if placeholder.scope_reason != "import_pending":
        raise ValueError("Already written")
    session.delete(placeholder)
    session.flush()
    scope = selection.scope(card)
    if scope is not None:
        card.scope = scope
        if scope == "unclassified":
            card.scope_reason = (
                "unknown_base" if card.pr_created_at else "missing_created_at"
            )
        rule = snapshot.selection_rule
        owner, name = snapshot.repository_full_name.split("/")
        data = initial(
            {"id": rule["repository_id"], "name": name, "owner": {"login": owner}},
            selection,
            now,
            rule["demo"],
        )
        data.sources = {"pr_listing": SourceData(status="complete")}
        data.actors = tuple(actors.items.values())
        data.prs = (card,)
        SnapshotService.append(session, snapshot, data)
    else:
        cp = listing_row.checkpoint
        listing_row.checkpoint = {**cp, "excluded": [*cp["excluded"], number]}
    del items[str(number)]
    listing_row.source_details = {**listing_row.source_details, "cards": dict(items)}
    job.processed_prs += 1
    job.stage = "publish" if job.processed_prs == job.total_prs else "detail"


def finalize(session, job, snapshot, now):
    if progress(session, job) != job.total_prs:
        raise ValueError("Incomplete import")
    row = listing(session, job)
    data = row.source_details
    selection = selection_of(snapshot)
    pages = _pages(data, "pr_listing", None)
    earliest = instant(data.get("oldest_listed"))
    pages.bounded = bool(
        earliest and selection.history_start and earliest < selection.history_start
    )
    cohort, queue = _listing_sources(
        pages, selection, now, snapshot.selection_rule["repository_created_at"]
    )
    if data.get("gap"):
        limit(queue, "after_period_gap")
    scopes = {"cohort": [], "queue_history": [], "unclassified": []}
    for card in session.scalars(
        select(SnapshotPR)
        .where(SnapshotPR.snapshot_id == snapshot.id)
        .order_by(SnapshotPR.pr_number)
    ):
        if card.scope_reason == "import_pending":
            raise ValueError("Unfinished PR")
        _check_coverage(card, selection, cohort, queue)
        scopes[card.scope].append(card.pr_number)
    for src, key in ((cohort, "cohort"), (queue, "queue_history")):
        src.collected_count = len(scopes[key])
        src.observation_through = snapshot.cutoff_at if not pages.error else None
        src.source_details.update(
            scopes=scopes,
            unique_listed=len(data["seen"]),
            received=data["received"],
            oldest_listed=data["oldest_listed"],
            newest_listed=data["newest_listed"],
        )
    for k, v in _columns(cohort).items():
        setattr(row, k, v)
    for name, value in {
        "queue_history": queue,
        "team_roster": SourceData(
            status="not_requested", reason_code="no_team_roster", collected_at=now
        ),
        **absent_sources(now),
    }.items():
        if name == "codecov" and snapshot.codecov_requested:
            continue
        session.add(
            SnapshotSource(snapshot_id=snapshot.id, source_kind=name, **_columns(value))
        )
    snapshot.selection_rule = {
        **snapshot.selection_rule,
        "scopes": scopes,
        "collected_through": now.isoformat(),
    }
    SnapshotService.publish(session, snapshot)
    job.stage = "calculate"
