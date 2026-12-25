"""GitHub representations -> prepared snapshot objects. No network or database I/O."""

import re
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from app.integrations.github import API_VERSION, Pages
from app.services.selection import instant, reconstruct
from app.services.snapshot_data import (
    ActorData,
    AssignmentData,
    EventData,
    PRData,
    SourceData,
)

LIFECYCLE = {
    "closed": "closed",
    "merged": "merged",
    "reopened": "reopened",
    "ready_for_review": "ready_for_review",
    "convert_to_draft": "converted_to_draft",
    "converted_to_draft": "converted_to_draft",
    "base_ref_changed": "base_changed",
    "head_ref_force_pushed": "head_changed",
    "review_dismissed": "review_dismissed",
}
ACTIONS = {
    "reviews": "review_submitted",
    "issue_comments": "issue_comment",
    "review_comments": "review_comment",
}
REQUESTS = {
    "review_requested": "requested",
    "review_request_removed": "removed",
    "assigned": "requested",
    "unassigned": "removed",
}


def sha(value):
    if isinstance(value, str) and re.fullmatch(
        r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?", value
    ):
        return value.lower()
    return None


def identifier(value):
    if type(value) is int and 0 < value < 2**63:
        return value
    if (
        isinstance(value, str)
        and value.isascii()
        and value.isdigit()
        and len(value) <= 19
    ):
        return identifier(int(value))
    return None


def link(item):
    value = item.get("html_url")
    if isinstance(value, str) and value.startswith("https://github.com/"):
        url = urlsplit(value)
        return url._replace(query="").geturl()
    return None


def source(pages: Pages, observed: datetime, start=None) -> SourceData:
    error = pages.error
    status = "complete"
    if error:
        status = (
            "partial"
            if pages.pages
            else "unavailable"
            if error.status in (403, 404, 410)
            else "error"
        )
    return SourceData(
        status=status,
        collected_count=len(pages.items),
        collected_at=observed,
        reason_code=error.code if error else None,
        checkpoint=error.checkpoint if error else {},
        observation_from=start if start and start <= observed else None,
        observation_through=observed if not error else None,
        source_details={
            "api_version": API_VERSION,
            "pages": pages.pages,
            "received": len(pages.items),
        },
    )


def limit(data: SourceData, code: str):
    limitations = data.source_details.setdefault("limitations", [])
    if code not in limitations:
        limitations.append(code)
    if data.status == "complete":
        data.status = "partial"
        data.observation_through = None
        data.reason_code = code


def absent_sources(now):
    return {
        key: SourceData(status="not_requested", reason_code=reason, collected_at=now)
        for key, reason in (
            ("line_log", "no_line_log"),
            ("defects", "no_defect_registry"),
            ("codecov", "codecov_not_requested"),
        )
    }


@dataclass
class Actors:
    items: dict[str, ActorData] = field(default_factory=dict)

    def add(self, user, observed, *, team=False):
        if not isinstance(user, dict) or not (uid := identifier(user.get("id"))):
            return None
        key = f"{'team' if team else 'user'}:{uid}"
        kind = (
            "team"
            if team
            else {"Bot": "bot", "User": "human", "Organization": "organization"}.get(
                user.get("type"), "unknown"
            )
        )
        if key not in self.items or self.items[key].actor_kind == "unknown":
            self.items[key] = ActorData(
                external_key=key,
                actor_kind=kind,
                github_id=uid,
                observed_at=observed,
                login=user.get("login") or user.get("slug"),
                display_name=user.get("name"),
                classification_basis="requested_team"
                if team
                else "github_type"
                if kind != "unknown"
                else "type_unknown",
                raw_payload={
                    k: user[k]
                    for k in ("id", "type", "login", "slug", "name", "node_id")
                    if k in user
                },
            )
        return key


def _assignments(card, timeline, current, actors):
    now = card.observed_at
    data = card.sources["assignments"]
    if card.sources["timeline"].status != "complete":
        limit(data, "incomplete_timeline")
    result = {}
    for item in timeline:
        kind = item.get("event")
        if kind not in REQUESTS:
            continue
        uid = identifier(item.get("id"))
        team = item.get("requested_team")
        target = team or item.get("requested_reviewer") or item.get("assignee")
        key = actors.add(target, now, team=bool(team))
        if not uid or not key:
            limit(data, "unknown_assignment")
            continue
        occurred = instant(item.get("created_at"))
        if not occurred:
            limit(data, "unknown_assignment_time")
        role = "assignee" if kind in ("assigned", "unassigned") else "reviewer"
        ref = f"timeline:{uid}"
        result[ref] = AssignmentData(
            source_key=ref,
            event_kind=REQUESTS[kind],
            reviewer_key=key,
            occurred_at=occurred,
            requester_key=actors.add(
                item.get("review_requester") or item.get("actor"), now
            ),
            observed_at=now,
            raw_payload={"role": role, "timeline": item},
        )
    for item in current:
        key = actors.add(item["subject"], now, team=item["team"])
        if not key:
            limit(data, "unknown_assignment")
            continue
        role = item.get("role", "reviewer")
        ref = f"observed:{role}:{key}"
        result[ref] = AssignmentData(
            source_key=ref,
            event_kind="observed_requested",
            reviewer_key=key,
            observed_at=now,
            raw_payload={**item, "role": role},
        )
    card.assignments = tuple(result.values())
    if result and data.status in ("error", "unavailable"):
        data.status = "partial"
    data.collected_count = len(result)


def _actions(card, pages, actors):
    now = card.observed_at
    timeline = pages["timeline"].items
    events = {}
    actions = {s: {} for s in ACTIONS}
    dismissed = {}
    # Dedicated endpoints are authoritative. Timeline copies enrich their payload.
    for source_name in ACTIONS:
        for item in pages[source_name].items:
            if key := identifier(item.get("id")):
                actions[source_name].setdefault(str(key), {})[source_name] = item
            else:
                limit(card.sources[source_name], "missing_external_id")
    for item in timeline:
        kind = item.get("event")
        if kind == "review_dismissed":
            detail = item.get("dismissed_review") or {}
            if key := identifier(detail.get("review_id")):
                dismissed[str(key)] = detail.get("state")
        elif kind in ("reviewed", "commented"):
            name = "reviews" if kind == "reviewed" else "issue_comments"
            if key := identifier(item.get("id")):
                actions[name].setdefault(str(key), {})["timeline"] = item
            else:
                limit(card.sources[name], "missing_external_id")

    for name, rows in actions.items():
        data = card.sources[name]
        for key, payload in rows.items():
            item = payload.get("timeline", {}) | payload.get(name, {})
            state = related = None
            if name == "reviews":
                state = (item.get("state") or "unknown").lower()
                if state == "pending":
                    data.source_details.setdefault("unpublished", []).append(key)
                    continue
                if state == "dismissed" and dismissed.get(key):
                    state = dismissed[key].lower()
                if state not in (
                    "approved",
                    "changes_requested",
                    "commented",
                    "dismissed",
                ):
                    state = "unknown"
                at = instant(item.get("submitted_at"))
            else:
                at = instant(item.get("created_at"))
                if name == "review_comments" and (
                    parent := identifier(item.get("pull_request_review_id"))
                ):
                    if str(parent) in card.sources["reviews"].source_details.get(
                        "unpublished", ()
                    ):
                        data.source_details.setdefault("unpublished", []).append(key)
                        continue
                    review = events.get(("reviews", str(parent)))
                    if review:
                        related = ("reviews", str(parent))
                    # An inline comment may be written long before the review is public.
                    at = (
                        max(at, review.occurred_at)
                        if at and review and review.occurred_at
                        else None
                    )
            if at is None:
                limit(data, "unknown_publication")
            if name not in payload and data.status == "complete":
                limit(data, "timeline_only_action")
            events[name, key] = EventData(
                source_kind=name,
                source_key=key,
                event_kind=ACTIONS[name],
                actor_key=actors.add(item.get("user") or item.get("actor"), now),
                observed_at=now,
                occurred_at=at,
                time_basis="published" if at else "unknown",
                commit_sha=sha(item.get("commit_id")),
                review_state=state,
                related_event=related,
                body=item.get("body"),
                html_url=link(item),
                raw_payload=payload,
            )
        count = sum(source_name == name for source_name, _ in events)
        if count and data.status in ("unavailable", "error"):
            data.status = "partial"
        data.collected_count = count
    return events


def _events(card, pages, actors):
    now = card.observed_at
    events = _actions(card, pages, actors)
    for item in pages["timeline"].items:
        event = LIFECYCLE.get(item.get("event"))
        if not event:
            continue
        uid = identifier(item.get("id"))
        if not uid:
            limit(card.sources["timeline"], "missing_external_id")
            continue
        key = str(uid)
        at = instant(item.get("created_at"))
        related = None
        if not at and event in ("closed", "merged", "reopened"):
            limit(card.sources["timeline"], "unknown_lifecycle_time")
        if event == "review_dismissed":
            review_id = identifier(
                (item.get("dismissed_review") or {}).get("review_id")
            )
            if ("reviews", str(review_id)) in events:
                related = ("reviews", str(review_id))
            else:
                limit(card.sources["reviews"], "missing_dismissed_review")
        events["timeline", key] = EventData(
            source_kind="timeline",
            source_key=key,
            event_kind=event,
            actor_key=actors.add(item.get("actor"), now),
            observed_at=now,
            occurred_at=at,
            time_basis="lifecycle" if at else "unknown",
            commit_sha=sha(item.get("commit_id")),
            related_event=related,
            base_ref_before=item.get("base_ref_before"),
            base_ref_after=item.get("base_ref_after"),
            head_sha_before=sha(item.get("before")),
            head_sha_after=sha(item.get("after")),
            html_url=link(item),
            raw_payload=item,
        )
    # Keep a time basis even when the timeline lacks a card transition.
    for kind, at in (
        ("created", card.pr_created_at),
        ("merged", card.observed_merged_at),
        ("closed", card.observed_closed_at if not card.observed_merged_at else None),
    ):
        if not at or any(
            e.event_kind == kind and e.occurred_at == at for e in events.values()
        ):
            continue
        events["detail", kind] = EventData(
            source_kind="detail",
            source_key=kind,
            event_kind=kind,
            actor_key=card.author_key if kind == "created" else None,
            occurred_at=at,
            commit_sha=card.observed_merge_sha if kind == "merged" else None,
            time_basis="lifecycle",
            observed_at=now,
            html_url=card.html_url,
            raw_payload={f"{kind}_at": at.isoformat()},
        )
    return tuple(
        sorted(
            events.values(),
            key=lambda e: (
                e.occurred_at is None,
                e.occurred_at,
                e.source_kind,
                e.source_key,
            ),
        )
    )


def map_pull(
    detail: dict,
    pages: dict[str, Pages],
    actors: Actors,
    observed: datetime,
    cutoff: datetime,
    detail_error=None,
) -> PRData:
    created = instant(detail.get("created_at"))
    sources = {k: source(v, observed, created) for k, v in pages.items()}
    sources.update(absent_sources(observed))
    sources["detail"] = source(
        Pages([], 0, detail_error) if detail_error else Pages([detail], 1),
        observed,
        created,
    )
    base, head = detail.get("base") or {}, detail.get("head") or {}
    merged = instant(detail.get("merged_at"))
    state = "merged" if merged or detail.get("merged") is True else detail.get("state")
    card = PRData(
        pr_number=detail["number"],
        github_id=identifier(detail.get("id")),
        title=detail.get("title"),
        author_key=actors.add(detail.get("user"), observed),
        html_url=link(detail),
        pr_created_at=created,
        observed_at=observed,
        observed_state=state if state in ("open", "closed", "merged") else None,
        observed_closed_at=instant(detail.get("closed_at")),
        observed_merged_at=merged,
        observed_draft=detail.get("draft")
        if isinstance(detail.get("draft"), bool)
        else None,
        observed_base_ref=base.get("ref"),
        observed_base_sha=sha(base.get("sha")),
        observed_head_ref=head.get("ref"),
        observed_head_sha=sha(head.get("sha")),
        observed_merge_sha=sha(detail.get("merge_commit_sha")) if merged else None,
        cutoff_state="unknown",
        scope="unclassified",
        sources=sources,
        raw_payload={
            k: detail.get(k)
            for k in (
                "id",
                "number",
                "node_id",
                "state",
                "draft",
                "created_at",
                "updated_at",
                "closed_at",
                "merged_at",
                "merge_commit_sha",
                "commits",
                "comments",
                "review_comments",
            )
        },
    )
    if not created or not card.github_id or not card.observed_state:
        limit(sources["detail"], "incomplete_card")
    # The commits endpoint is capped at 250. Commit dates are not PR publication times.
    commits = sources["commits"]
    hashes = list(dict.fromkeys(sha(c.get("sha")) for c in pages["commits"].items))
    if None in hashes:
        hashes.remove(None)
        limit(commits, "invalid_sha")
    commits.source_details["shas"] = hashes
    commits.collected_count = len(hashes)
    if detail.get("commits") is None and len(hashes) >= 250:
        limit(commits, "commit_cap")
    card.events = _events(card, pages, actors)
    for name, field_name in (
        ("commits", "commits"),
        ("issue_comments", "comments"),
        ("review_comments", "review_comments"),
    ):
        expected = detail.get(field_name)
        data = sources[name]
        if type(expected) is int and expected >= 0:
            data.source_details["card_count"] = expected
            if expected >= data.collected_count:
                data.expected_count = expected
            if expected != data.collected_count:
                limit(
                    data,
                    "commit_cap"
                    if name == "commits" and expected > 250
                    else "count_mismatch",
                )
    current = list(pages["assignments"].items)
    for field_name in ("assignees", "requested_reviewers", "requested_teams"):
        for subject in detail.get(field_name) or []:
            current.append(
                {
                    "subject": subject,
                    "team": field_name == "requested_teams",
                    "role": "assignee" if field_name == "assignees" else "reviewer",
                }
            )
    _assignments(card, pages["timeline"].items, current, actors)
    reconstruct(card, cutoff)
    return card
