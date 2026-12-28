"""Read-only Codecov v2. Persist only allowlisted, repository-bound evidence."""

import json
import os
import re
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256

import httpx
from dotenv import dotenv_values

from app.db.connection import ROOT
from app.integrations.github import parse_repository, utc_now
from app.integrations.github_errors import _deadline
from app.integrations.github_mapping import sha
from app.services.selection import instant
from app.services.snapshot_data import ReportData

API = "https://api.codecov.io/api/v2/github"
RETRYABLE = {"codecov_quota", "codecov_pending", "codecov_temporary"}


class ReportError(Exception):
    def __init__(self, code="codecov_invalid", retry_at=None):
        self.code, self.retry_at = code, retry_at
        super().__init__(code)


def server_token():
    if "CODECOV_TOKEN" in os.environ:
        return os.environ["CODECOV_TOKEN"].strip()
    return (dotenv_values(ROOT / ".env").get("CODECOV_TOKEN") or "").strip()


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def source_key(repo, commit):
    return f"codecov:v2:{repo.lower()}:{commit}"


def empty_report(repo, commit, now, reason):
    return ReportData(
        source_key=source_key(repo, commit),
        sha=commit,
        scope_key="unknown",
        report_status="invalid"
        if reason
        in (
            "codecov_invalid",
            "codecov_sha_mismatch",
            "codecov_repo_mismatch",
            "codecov_scope",
        )
        else "unavailable",
        coverage_percent=None,
        report_at=None,
        observed_at=now,
        reason_code=reason,
        raw_payload={
            "repository": repo,
            "provider": "codecov",
            "commitid": commit,
            "url": f"https://app.codecov.io/gh/{repo}/commit/{commit}",
        },
    )


def percent(totals):
    raw = totals.get("coverage")
    if (
        type(raw) not in (int, Decimal)
        or not Decimal(raw).is_finite()
        or not 0 <= raw <= 100
    ):
        raise ReportError()
    return Decimal(raw)


def file_scope(data, expected):
    files = data.get("files")
    if isinstance(files, dict):
        names = list(files)
    elif isinstance(files, list):
        names = [
            (f.get("name") or f.get("path") or f.get("filename"))
            if isinstance(f, dict)
            else f
            for f in files
        ]
    else:
        raise ReportError("codecov_scope")
    if (
        not names
        or not all(isinstance(v, str) and v for v in names)
        or len(set(names)) != len(names)
        or len(names) != expected
    ):
        raise ReportError("codecov_scope")
    return digest(sorted(names))


class CodecovClient:
    def __init__(self, *, token=None, transport=None, clock=utc_now):
        self.clock = clock
        self.token = server_token() if token is None else token
        headers = {"Accept": "application/json", "User-Agent": "review-analyzer"}
        self.bad_token = bool(
            self.token and not re.fullmatch(r"[a-zA-Z0-9._~+/=-]+", self.token)
        )
        if self.token and not self.bad_token:
            headers["Authorization"] = "Bearer " + self.token
        self.http = httpx.Client(
            headers=headers,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=12,
        )

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def _get(self, url, **params):
        if self.bad_token:
            raise ReportError("codecov_access")
        try:
            resp = self.http.get(url, params=params)
        except httpx.RequestError:
            raise ReportError("codecov_temporary") from None
        status = resp.status_code
        now = self.clock()
        headers = resp.headers
        wait = _deadline(headers.get("retry-after", ""), now)
        if status == 429 or (
            status == 403 and (wait or headers.get("x-ratelimit-remaining") == "0")
        ):
            reset = _deadline(headers.get("x-ratelimit-reset", ""), now, epoch=True)
            raise ReportError(
                "codecov_quota",
                max(
                    (t for t in (wait, reset) if t and t > now),
                    default=now + timedelta(minutes=1),
                ),
            )
        if status in (401, 403):
            raise ReportError("codecov_access")
        if status in (404, 410):
            raise ReportError("codecov_missing")
        if status == 202:
            raise ReportError("codecov_pending", wait)
        if status >= 500 or status == 408:
            raise ReportError("codecov_temporary", wait)
        if status != 200:
            raise ReportError()
        data = json.loads(resp.content, parse_float=Decimal)
        if not isinstance(data, dict):
            raise ReportError()
        return data

    def _uploads(self, url, count, renew):
        rows = []
        page = 1
        while True:
            data = self._get(url, page=page, page_size=100)
            batch = data.get("results")
            if (
                not isinstance(batch, list)
                or not batch
                or not all(isinstance(row, dict) for row in batch)
            ):
                raise ReportError("codecov_scope")
            rows.extend(batch)
            if not data.get("next"):
                break
            if len(rows) >= count or page >= 20:
                raise ReportError("codecov_scope")
            # Never follow a server-supplied URL with credentials.
            if renew:
                renew()
            page += 1
        if len(rows) != count:
            raise ReportError("codecov_scope")
        return rows

    def report(self, repo, commit, *, renew=None):
        repo = parse_repository(repo)
        if not sha(commit) or sha(commit) != commit:
            raise ValueError("Нужен полный SHA коммита")
        owner, name = repo.split("/")
        root = f"{API}/{owner}/repos/{name}"
        url = f"{root}/commits/{commit}/"
        result = empty_report(repo, commit, self.clock(), "codecov_invalid")
        info = result.raw_payload
        try:
            data = self._get(url)
            if data.get("commitid") != commit:
                raise ReportError("codecov_sha_mismatch")
            if data.get("repository", repo) != repo:
                raise ReportError("codecov_repo_mismatch")
            state = data.get("state")
            if state in ("pending", "processing", "queued", "started"):
                raise ReportError("codecov_pending")
            if (
                state in ("skipped", "error", "failed", "deleted")
                or data.get("ci_passed") is False
            ):
                raise ReportError("codecov_failed")
            if state != "complete":
                raise ReportError()
            totals = data.get("totals")
            if totals is None or totals == {}:
                raise ReportError("codecov_missing")
            if not isinstance(totals, dict):
                raise ReportError()
            value = percent(totals)
            count = totals.get("sessions")
            files = totals.get("files")
            if (
                type(count) is not int
                or count < 1
                or type(files) is not int
                or files < 1
            ):
                raise ReportError("codecov_scope")
            info.update(state="complete", sessions=count, files=files)
            rows = self._uploads(url + "uploads/", count, renew)
            flags = []
            times = []
            for row in rows:
                if row.get("state") in ("pending", "processing", "queued", "started"):
                    raise ReportError("codecov_pending")
                if row.get("state") != "processed":
                    raise ReportError("codecov_failed")
                labels = row.get("flags")
                if not isinstance(labels, list) or not all(
                    isinstance(k, str) for k in labels
                ):
                    raise ReportError("codecov_scope")
                flags.append((row.get("upload_type"), sorted(labels)))
                times.append(instant(row.get("updated_at")))
            scope = self._get(root + "/totals/", sha=commit)
            if scope.get("commitid", commit) != commit:
                raise ReportError("codecov_sha_mismatch")
            if (
                not isinstance(scope.get("totals"), dict)
                or percent(scope["totals"]) != value
                or scope["totals"].get("sessions") != count
            ):
                raise ReportError("codecov_scope")
            # Hash configuration/flag values rather than persist arbitrary server text.
            config = {
                k: data[k]
                for k in ("config", "config_sha", "yaml", "configuration")
                if k in data
            }
            fingerprint = {
                "files_hash": file_scope(scope, files),
                "uploads_hash": digest(sorted(flags, key=str)),
                "config_hash": digest(config) if config else None,
            }
            info.update(
                fingerprint,
                flags_count=len({k for _, labels in flags for k in labels}),
                scope="overall",
            )
            direct = instant(data.get("published_at"))
            updated = max(times) if all(times) else None
            if data.get("published_at") is not None and not direct:
                raise ReportError()
            if direct and updated and direct < updated:
                raise ReportError("codecov_scope")
            result.report_at = direct or updated
            info["time_basis"] = (
                "publication"
                if direct
                else "processed_uploads"
                if updated
                else "unknown"
            )
            if updated:
                info["last_upload_at"] = updated.isoformat()
            result.scope_key = "overall:" + digest(fingerprint)
            result.report_status = "valid"
            result.coverage_percent = value
            result.reason_code = None
        except ReportError as exc:
            result = empty_report(repo, commit, self.clock(), exc.code)
            result.raw_payload.update(info)
            if exc.retry_at:
                result.raw_payload["retry_at"] = exc.retry_at.isoformat()
        except (ValueError, TypeError, ArithmeticError, RecursionError):
            result = empty_report(repo, commit, self.clock(), "codecov_invalid")
        result.observed_at = self.clock()
        return result
