"""Ephemeral server-side credentials. Neither client nor worker transfers a PAT by URL."""

import os
import stat
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.db.models import ImportSecret
from app.integrations.github import server_token
from app.integrations.github_errors import GitHubError

TTL = timedelta(hours=2)
CHECK_TTL = timedelta(minutes=5)


def _cipher() -> Fernet:
    directory = Path(
        os.environ.get(
            "REVIEW_SECRET_DIR", Path.home() / ".local/share/review-analyzer"
        )
    )
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = directory.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
    ):
        raise PermissionError("Требуется личный каталог с правами 0700")
    path = directory / "import.key"
    if not path.exists():
        # An atomic link prevents the two processes from observing a partial key.
        with NamedTemporaryFile(dir=directory) as tmp:
            tmp.write(Fernet.generate_key())
            tmp.flush()
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise PermissionError("Требуется личный ключ с правами 0600")
    return Fernet(path.read_bytes())


def clear(session: Session, public_id: UUID):
    session.execute(delete(ImportSecret).where(ImportSecret.public_id == public_id))


def purge(session: Session, now: datetime):
    session.execute(delete(ImportSecret).where(ImportSecret.expires_at <= now))


def store(session, public_id, owner, token, now, *, pending=False):
    row = session.get(ImportSecret, (public_id, pending), with_for_update=True)
    if row and row.owner_hash != owner:
        raise PermissionError
    if row is None:
        row = ImportSecret(public_id=public_id, pending=pending, owner_hash=owner)
        session.add(row)
    data = f"{public_id}:{owner}:{int(pending)}:{token}".encode()
    row.ciphertext = _cipher().encrypt_at_time(data, int(now.timestamp()))
    row.expires_at = now + (CHECK_TTL if pending else TTL)
    if not pending:
        session.execute(
            delete(ImportSecret).where(
                ImportSecret.public_id == public_id, ImportSecret.pending.is_(True)
            )
        )


def read(session, public_id, owner, now, *, pending=False):
    row = session.get(ImportSecret, (public_id, pending))
    if row and row.owner_hash == owner and row.expires_at > now:
        try:
            lifetime = CHECK_TTL if pending else TTL
            data = _cipher().decrypt_at_time(
                row.ciphertext, int(lifetime.total_seconds()), int(now.timestamp())
            )
            prefix = f"{public_id}:{owner}:{int(pending)}:".encode()
            if data.startswith(prefix):
                return data[len(prefix) :].decode()
        except (InvalidToken, OSError, ValueError):
            pass
    raise GitHubError("missing_token", "credentials")


def credential(session, public_id, owner, mode, now):
    if mode == "personal":
        return read(session, public_id, owner, now)
    if mode == "server":
        token = server_token()
        if not token:
            raise GitHubError("missing_token", "credentials")
        return token
    return ""
