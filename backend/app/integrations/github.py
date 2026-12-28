"""Synchronous read-only GitHub REST client. No database or application requests."""

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import httpx
from dotenv import dotenv_values

from app.db.connection import ROOT
from app.integrations.github_errors import GitHubError, classify

API_VERSION = "2026-03-10"
API = "https://api.github.com"
PR_ENDPOINTS = {
    "timeline": "issues/{}/timeline",
    "reviews": "pulls/{}/reviews",
    "issue_comments": "issues/{}/comments",
    "review_comments": "pulls/{}/comments",
    "commits": "pulls/{}/commits",
    "assignments": "pulls/{}/requested_reviewers",
}


def parse_repository(value: str) -> str:
    match = re.fullmatch(
        r"(?:https://github\.com/)?([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)/([A-Za-z0-9_.-]{1,100})/?",
        value.strip(),
    )
    if not match or match[2] in (".", ".."):
        raise ValueError("Ожидается owner/repo или https://github.com/owner/repo")
    return f"{match[1]}/{match[2]}"


def utc_now() -> datetime:
    return datetime.now(UTC)


def server_token() -> str:
    if "GITHUB_TOKEN" in os.environ:
        return os.environ["GITHUB_TOKEN"].strip()
    return (dotenv_values(ROOT / ".env").get("GITHUB_TOKEN") or "").strip()


# Clean even strings inside issue text. Never store request or response headers.
_PRIVATE_KEY = re.compile(
    r"authorization|cookie|secret|password|token|api[_-]?key|headers", re.IGNORECASE
)
_PRIVATE_TEXT = re.compile(
    r"https?://(?:[^\s/]*@|[^\s<>]*[?&](?:[\w-]*token|key|[\w-]*signature|api_key)=)[^\s<>]*"
    r"|(?:github_pat_|gh[pousr]_)[a-z0-9_]+|\bbearer\s+[\w.+=/-]+"
    r"|\b(?:authorization|[\w-]*token|password|secret|api_key)\s*[:=]\s*[^\r\n]+",
    re.IGNORECASE,
)


def _clean(value, token: str):
    if isinstance(value, dict):
        return {
            k: _clean(v, token)
            for k, v in value.items()
            if not _PRIVATE_KEY.search(k)
            and not _PRIVATE_TEXT.search(k)
            and not (token and token in k)
        }
    if isinstance(value, list):
        return [_clean(v, token) for v in value]
    if isinstance(value, str):
        value = value.replace("\x00", "")
        value = _PRIVATE_TEXT.sub("[redacted]", value)
        return value.replace(token, "[redacted]") if token else value
    return value


@dataclass
class Pages:
    items: list[dict]
    pages: int
    error: GitHubError | None = None
    bounded: bool = False


def _next(response: httpx.Response, page: int) -> bool:
    # GitHub sometimes uses /repositories/{id} links. Only inspect the page
    # number. Rebuild every URL locally with the original route and filters.
    link = response.links.get("next")
    if link is None:
        if re.search(
            r'rel\s*=\s*"?next', response.headers.get("link", ""), re.IGNORECASE
        ):
            raise ValueError
        return False
    url = urlsplit(link["url"])
    if (
        url.scheme != "https"
        or url.netloc != "api.github.com"
        or parse_qs(url.query).get("page") != [str(page + 1)]
    ):
        raise ValueError
    return True


class GitHubClient:
    def __init__(
        self,
        *,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], None] = time.sleep,
        retries: int = 2,
        max_wait: float = 5,
    ):
        self.remaining = self.reset_at = None
        self.clock, self.sleep = clock, sleep
        self.retries, self.max_wait = retries, max_wait
        if not 0 <= retries <= 5 or max_wait < 0:
            raise ValueError("Недопустимые параметры повторов")
        self._token = server_token() if token is None else token
        if self._token and not re.fullmatch(r"[a-zA-Z0-9_.-]+", self._token):
            raise ValueError("Проверьте формат GITHUB_TOKEN")
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "review-analyzer",
            "X-GitHub-Api-Version": API_VERSION,
        }
        if self._token:
            headers["Authorization"] = "Bearer " + self._token
        self._http = httpx.Client(
            headers=headers,
            transport=transport,
            follow_redirects=False,
            timeout=15,
            trust_env=False,
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self._http.close()

    def _get(self, repo, path, source, number=None, page=1, **params):
        url = (
            f"{API}/repos/{parse_repository(repo)}{path}"
            if repo
            else f"{API}/rate_limit"
        )
        if "per_page" in params:
            params["page"] = page
        for attempt in range(self.retries + 1):
            status = retry_at = None
            try:
                response = self._http.get(url, params=params)
            except httpx.TimeoutException:
                code = "timeout"
            except httpx.RequestError:
                code = "network_error"
            else:
                status = response.status_code
                try:
                    self.remaining = int(response.headers["x-ratelimit-remaining"])
                    self.reset_at = datetime.fromtimestamp(
                        int(response.headers["x-ratelimit-reset"]), UTC
                    )
                except (KeyError, ValueError, OverflowError, OSError):
                    self.remaining = self.reset_at = None
                if status == 200:
                    try:
                        return _clean(response.json(), self._token), response
                    except (ValueError, RecursionError):
                        code = "invalid_response"
                else:
                    code, retry_at = classify(response, self.clock())
            delay = (
                max(0, (retry_at - self.clock()).total_seconds())
                if retry_at
                else 2**attempt
            )
            if (
                attempt == self.retries
                or delay > self.max_wait
                or code
                not in {
                    "timeout",
                    "network_error",
                    "server_error",
                    "primary_limit",
                    "secondary_limit",
                }
            ):
                raise GitHubError(
                    code,
                    source,
                    status=status,
                    number=number,
                    page=page,
                    retry_at=retry_at,
                )
            self.sleep(delay)

    def repository(self, repo: str) -> dict:
        repo = parse_repository(repo)
        item, _ = self._get(repo, "", "repository")
        if not isinstance(item, dict) or not isinstance(item.get("owner"), dict):
            raise GitHubError("invalid_response", "repository")
        if (
            item.get("private") is not False
            or item.get("visibility", "public") != "public"
        ):
            raise GitHubError("not_public", "repository")
        if (
            type(item.get("id")) is not int
            or item["id"] <= 0
            or f"{item['owner'].get('login')}/{item.get('name')}".lower()
            != repo.lower()
        ):
            raise GitHubError("repository_mismatch", "repository")
        return item

    def commit_parents(self, repo: str, commit: str) -> list[str]:
        if not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", commit):
            raise GitHubError("invalid_response", "commit")
        data, _ = self._get(repo, f"/commits/{commit}", "commit")
        if (
            isinstance(data, dict)
            and data.get("sha") == commit
            and isinstance(data.get("parents"), list)
        ):
            parents = [
                p.get("sha") if isinstance(p, dict) else None for p in data["parents"]
            ]
            if all(
                isinstance(p, str)
                and len(p) == len(commit)
                and re.fullmatch("[a-f0-9]+", p)
                and p != commit
                for p in parents
            ):
                return parents
        raise GitHubError("invalid_response", "commit")

    def introduced_by(self, repo, commit, number, merge_sha):
        data, response = self._get(
            repo, f"/commits/{commit}/pulls", "commit_prs", per_page=100
        )
        if not isinstance(data, list) or "next" in response.links:
            return False
        merged = [p for p in data if isinstance(p, dict) and p.get("merged_at")]
        return (
            len(merged) == 1
            and merged[0].get("number") == number
            and merged[0].get("merge_commit_sha", merge_sha) == merge_sha
        )

    def quota(self):
        data, _ = self._get(None, "", "quota")
        try:
            core = data["resources"]["core"]
            self.remaining = int(core["remaining"])
            self.reset_at = datetime.fromtimestamp(int(core["reset"]), UTC)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise GitHubError("invalid_response", "quota") from None
        return self.remaining, self.reset_at

    def page(self, repo: str, source: str, number: int | None, page: int) -> Pages:
        """A single durable unit. 'bounded' means a following page exists."""
        params = {}
        if source == "pr_listing":
            path = "/pulls"
            params = {"state": "all", "sort": "created", "direction": "desc"}
        elif source == "branches":
            path = "/branches"
        elif source in PR_ENDPOINTS and type(number) is int and number > 0:
            path = "/" + PR_ENDPOINTS[source].format(number)
        else:
            raise ValueError("Некорректный источник или номер PR")
        if type(page) is not int or page < 1:
            raise ValueError("Некорректная страница")
        data, response = self._get(
            repo, path, source, number, page, per_page=100, **params
        )
        if source == "assignments":
            if not isinstance(data, dict) or not all(
                isinstance(data.get(k), list) for k in ("users", "teams")
            ):
                raise GitHubError("invalid_response", source, page=page, number=number)
            data = [
                {"subject": subject, "team": kind == "teams"}
                for kind in ("users", "teams")
                for subject in data[kind]
            ]
        if not isinstance(data, list) or not all(isinstance(v, dict) for v in data):
            raise GitHubError("invalid_response", source, page=page, number=number)
        try:
            more = _next(response, page)
            if more and not data:
                raise ValueError
        except (ValueError, KeyError):
            return Pages(
                data,
                1,
                GitHubError(
                    "incomplete_pagination", source, page=page + 1, number=number
                ),
            )
        return Pages(data, 1, bounded=more)

    def _pages(self, repo, source, number=None, *, stop=None):
        items = []
        page = 1
        while True:
            try:
                batch = self.page(repo, source, number, page)
            except GitHubError as exc:
                if exc.interrupts:
                    raise
                return Pages(items, page - 1, exc)
            items.extend(batch.items)
            if not batch.bounded:
                return Pages(items, page, batch.error)
            if stop and stop(batch.items):
                return Pages(items, page, bounded=True)
            page += 1

    def branches(self, repo: str) -> list[str]:
        result = self._pages(repo, "branches")
        if result.error:
            raise result.error
        if not all(isinstance(b.get("name"), str) for b in result.items):
            raise GitHubError("invalid_response", "branches")
        return list(dict.fromkeys(b["name"] for b in result.items))

    def pulls(self, repo: str, *, stop=None) -> Pages:
        return self._pages(repo, "pr_listing", stop=stop)

    def pull(self, repo: str, number: int) -> dict:
        if type(number) is not int or number <= 0:
            raise ValueError("Некорректный номер PR")
        item, _ = self._get(repo, f"/pulls/{number}", "detail", number)
        if not isinstance(item, dict) or item.get("number") != number:
            raise GitHubError("invalid_response", "detail", number=number)
        return item

    def history(self, repo: str, number: int, source: str) -> Pages:
        if type(number) is not int or number <= 0 or source not in PR_ENDPOINTS:
            raise ValueError("Некорректный источник или номер PR")
        return self._pages(repo, source, number)
