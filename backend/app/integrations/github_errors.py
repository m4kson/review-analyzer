"""Safe, serializable failure context for the next import worker."""

from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

import httpx


class GitHubError(Exception):
    """Never include authorization, URLs, response bodies or transport messages."""

    def __init__(
        self,
        code: str,
        source: str,
        *,
        page: int = 1,
        number: int | None = None,
        status: int | None = None,
        retry_at: datetime | None = None,
    ):
        self.code = code
        self.retry_at = retry_at
        self.status = status
        self.checkpoint = {"source": source, "page": page, "pr_number": number}
        if retry_at is not None:
            self.checkpoint["retry_at"] = retry_at.isoformat()
        if status:
            self.checkpoint["http_status"] = status
        super().__init__(f"GitHub: {code} ({source}, page {page})")

    @property
    def interrupts(self) -> bool:
        return self.code in ("unauthorized", "primary_limit", "secondary_limit") or (
            self.retry_at is not None and self.status is not None
        )


def _deadline(value: str, now: datetime, *, epoch=False) -> datetime | None:
    try:
        if epoch:
            return datetime.fromtimestamp(int(value), UTC)
        if value.isdigit():
            return now + timedelta(seconds=int(value))
        stamp = parsedate_to_datetime(value)
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except (ValueError, OverflowError, TypeError, OSError):
        return None


def classify(response: httpx.Response, now: datetime) -> tuple[str, datetime | None]:
    status = response.status_code
    headers = response.headers
    after = _deadline(headers.get("retry-after", ""), now)
    if status == 401:
        return "unauthorized", None
    if status == 404:
        return "not_found", None
    if status in (403, 429):
        message = response.text[:2048].lower()
        primary = headers.get("x-ratelimit-remaining") == "0"
        secondary = "secondary rate" in message or "abuse" in message
        primary = primary or "api rate limit exceeded" in message
        if status == 403 and not (primary or secondary or after):
            return "forbidden", None
        reset = (
            _deadline(headers.get("x-ratelimit-reset", ""), now, epoch=True)
            if primary
            else None
        )
        reason = "primary_limit" if primary and not secondary else "secondary_limit"
        deadline = max(
            (t for t in (after, reset) if t and t > now),
            default=now + timedelta(minutes=1),
        )
        return reason, deadline
    if status >= 500 or status == 408:
        return "server_error", after
    return "http_error", None
