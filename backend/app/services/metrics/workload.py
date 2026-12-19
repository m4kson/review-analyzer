"""Participation, population dispersion and backlog at the snapshot cutoff."""

from collections import defaultdict
from decimal import Decimal

from app.services.metrics.common import (
    Context,
    Finding,
    Metric,
    cohort_ratio,
    unavailable,
)
from app.services.metrics.frt import activity, covers, first_response


def participation(ctx: Context, population: str) -> tuple[Metric, Metric]:
    workloads = defaultdict(list)
    rows = []
    for n, item in ctx.cohort.items():
        for actor_id in item.participants:
            workloads[actor_id].append(n)
        problem = item.participation_problem
        rows.append(
            Finding(
                n,
                None if problem else len(item.participants),
                problem or "distinct_participants",
                "incomplete_source" if problem else "measured",
                item.participation_links,
                {"actors": sorted(item.participants)},
            )
        )
    ar = cohort_ratio(rows, ctx.total, scale=1)
    details = {"population": population, "standard_deviation": "population"}
    if population == "full_roster":
        roster = ctx.history.sources.get("team_roster")
        snapshot = ctx.history.snapshot
        if (
            not covers(roster, snapshot.cutoff_at, snapshot.cutoff_at)
            or any(
                ctx.history.actors[k].actor_kind == "unknown"
                for k in ctx.history.team_members
            )
            or roster.collected_count != len(ctx.history.team_members)
        ):
            return unavailable([], 0, None, "unknown_roster", details=details), ar
        members = {
            key
            for key in ctx.history.team_members
            if ctx.history.actors[key].actor_kind == "human"
            or (
                not ctx.rules.exclude_bots
                and ctx.history.actors[key].actor_kind == "bot"
            )
        }
        if workloads.keys() - members:
            return unavailable(
                [], 0, None, "participant_not_in_roster", details=details
            ), ar
    else:
        members = set(workloads)
    size = len(members)
    complete = ctx.total is not None and ar.used == ctx.total
    actors = [
        Finding(
            actor,
            len(workloads[actor]) if complete else None,
            "distinct_prs" if complete else "incomplete_actions",
            "measured" if complete else "incomplete_source",
            details={"pr_numbers": sorted(workloads[actor])},
            subject="actor",
        )
        for actor in sorted(members)
    ]
    if not complete:
        return unavailable(
            actors,
            0,
            size if population == "full_roster" else None,
            "incomplete_participation",
            details=details,
        ), ar
    counts = [len(workloads[k]) for k in members]
    if not counts:
        return unavailable(
            actors, 0, 0, "empty_population", "zero_denominator", details=details
        ), ar
    if not sum(counts):
        details.update(mean="0", sigma="0")
        return unavailable(
            actors,
            size,
            size,
            "zero_mean",
            "zero_denominator",
            numerator=0,
            denominator=0,
            details=details,
        ), ar
    mean = Decimal(sum(counts)) / size
    sigma = (sum((x - mean) ** 2 for x in counts) / size).sqrt()
    details.update(mean=str(mean), sigma=str(sigma))
    return Metric(
        actors,
        1 - sigma / mean,
        size,
        size,
        numerator=sigma,
        denominator=mean,
        details=details,
    ), ar


def backlog(ctx: Context) -> Metric:
    history = ctx.history
    snapshot = history.snapshot
    rows = []
    for n, pr in history.prs.items():
        card = pr.card
        if card.pr_created_at and card.pr_created_at > snapshot.cutoff_at:
            continue
        if card.cutoff_state in ("closed", "merged") or card.cutoff_draft is True:
            rows.append(Finding(n, 0, "not_open_or_draft"))
            continue
        if card.cutoff_base_ref and card.cutoff_base_ref != snapshot.target_branch:
            rows.append(Finding(n, 0, "other_branch"))
            continue
        if (
            card.cutoff_state != "open"
            or card.cutoff_draft is None
            or not card.cutoff_base_ref
            or card.scope == "unclassified"
            or not card.pr_created_at
        ):
            rows.append(Finding(n, None, "unknown_readiness", "incomplete_source"))
            continue
        item = ctx.cohort.get(n)
        window = item.window if item else activity(pr, snapshot)
        if window.merged or window.end < snapshot.cutoff_at:
            rows.append(Finding(n, None, "conflicting_lifecycle", "invalid_data"))
            continue
        obs = (
            ctx.frt.observations[n]
            if item
            else first_response(pr, history, ctx.rules, window)
        )
        if obs.status == "no_observation":
            rows.append(Finding(n, 1, "awaiting_response", links=obs.links))
        elif obs.seconds is not None or any(
            link.reason_code == "unconfirmed_first" for link in obs.links
        ):
            # A known response rules out backlog even when its primacy is uncertain.
            rows.append(Finding(n, 0, "already_answered", links=obs.links))
        else:
            rows.append(Finding(n, None, obs.reason, obs.status, obs.links))
    known = [r.value for r in rows if r.value is not None]
    queue = history.sources.get("queue_history")
    full = (
        ctx.total is not None
        and covers(queue, snapshot.cutoff_at, snapshot.cutoff_at)
        and snapshot.selection_kind == "period"
    )
    details = {
        "visible_backlog": sum(known),
        "visible_prs": len(rows),
        "classified_prs": len(known),
        "queue_status": queue.status if queue else "unknown",
        "branch": snapshot.target_branch,
        "cutoff_at": snapshot.cutoff_at.isoformat(),
    }
    if not full or len(known) != len(rows):
        return unavailable(
            rows,
            len(known),
            len(rows) if full else None,
            "unknown_readiness" if full else "incomplete_queue",
            details=details,
        )
    return Metric(rows, sum(known), len(rows), len(rows), details=details)
