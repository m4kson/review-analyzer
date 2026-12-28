"""Find the target branch transition, independently of coverage or a profile."""

from dataclasses import dataclass

from app.integrations.github_mapping import sha

AMBIGUOUS = "ambiguous_integration"


@dataclass(frozen=True)
class Integration:
    number: int
    after: str | None
    base: str | None
    head: str | None
    commits: tuple[str, ...]
    event_sha: str | None
    merged_at: str | None
    event_id: int | None


def resolve(client, repo, item: Integration, *, cursor=None, save_cursor=None):
    """Return only verified parents. A PR's base.sha may predate the merge."""
    after = sha(item.after)
    evidence = {
        "merged_at": item.merged_at,
        "pr_base": item.base,
        "pr_head": item.head,
        "merge_sha": after,
        "event_sha": item.event_sha,
        "commits": list(item.commits),
        "method": "unknown",
    }
    if (
        not item.event_id
        or not item.merged_at
        or not after
        or (item.event_sha and sha(item.event_sha) != after)
    ):
        return None, evidence
    parents = cursor["parents"] if cursor else client.commit_parents(repo, after)
    evidence["parents"] = parents
    if len(parents) == 2:
        # GitHub merges the PR head into the target. Its second parent anchors
        # the PR and the first is the tip actually replaced, even on a busy branch.
        if parents[1] == item.head and parents[0] != parents[1]:
            evidence["method"] = "merge"
            return parents[0], evidence
        return None, evidence
    if len(parents) != 1 or not item.commits or item.commits[-1] != item.head:
        return None, evidence
    parent = parents[0]
    if len(item.commits) == 1:
        # Squash and a one-commit rebase have the same endpoints.
        evidence["method"] = "single"
        return parent, evidence
    if parent == item.base and parent not in item.commits:
        evidence["method"] = "squash"
        return parent, evidence
    # Rebase rewrites SHAs. Every predecessor in the linear chain must be
    # either the original PR commit or tied to this merged PR by GitHub.
    chain = [after]
    if cursor:
        chain = list(cursor["chain"])
        parent = cursor["next"]
    evidence["chain"] = chain
    for original in reversed(item.commits[: -len(chain)]):
        if save_cursor:
            # One durable step per confirmed predecessor. No transaction spans HTTP.
            save_cursor({"parents": parents, "chain": list(chain), "next": parent})
        if parent in chain or parent == item.base:
            return None, evidence
        if parent != original and not client.introduced_by(
            repo, parent, item.number, after
        ):
            return None, evidence
        chain.append(parent)
        older = client.commit_parents(repo, parent)
        if len(older) != 1:
            return None, evidence
        parent = older[0]
    if parent != item.base or parent in chain:
        return None, evidence
    evidence["method"] = "rebase"
    return parent, evidence


def available(report, cutoff):
    return (
        report.report_status == "valid"
        and report.report_at is not None
        and report.report_at <= cutoff
    )


def compare(before, after, cutoff, repo):
    """Return a machine-readable exclusion or None. Never use the fetch time."""
    for report in (before, after):
        if report.report_status != "valid":
            return report.reason_code or "missing_report"
        if report.raw_payload.get("repository") != repo:
            return "codecov_repo_mismatch"
        if report.report_at is None:
            return "unknown_report_time"
        if report.report_at > cutoff:
            return "report_not_available_at_cutoff"
    if before.scope_key != after.scope_key or not before.scope_key.startswith(
        "overall:"
    ):
        return "incomparable_reports"
    return None
