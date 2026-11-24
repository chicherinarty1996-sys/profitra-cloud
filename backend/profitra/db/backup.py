"""Database backup and restore with local retention and optional free offsite copy."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from profitra.config import Settings, get_settings
from profitra.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class BackupResult:
    path: Path
    sha256: str
    size_bytes: int
    uploaded: bool


class BackupManager:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def backup(self) -> BackupResult:
        self.settings.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        url = self.settings.database_url
        if url.startswith("sqlite"):
            path = await asyncio.to_thread(self._sqlite_backup, url, stamp)
        elif url.startswith("postgresql"):
            path = await asyncio.to_thread(self._postgres_backup, stamp)
        else:
            raise ValueError(f"unsupported database URL for backup: {url.split(':')[0]}")
        digest = await asyncio.to_thread(self._sha256, path)
        uploaded = False
        if self.settings.backup_rclone_remote:
            uploaded = await self._offsite(path)
        await asyncio.to_thread(self._rotate)
        return BackupResult(path=path, sha256=digest, size_bytes=path.stat().st_size, uploaded=uploaded)

    def _sqlite_backup(self, url: str, stamp: str) -> Path:
        db_path = url.split("///", 1)[-1].split("?", 1)[0]
        target = self.settings.backup_dir / f"profitra_{stamp}.sqlite"
        source = sqlite3.connect(db_path)
        destination = sqlite3.connect(target)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        return target

    def _postgres_backup(self, stamp: str) -> Path:
        target = self.settings.backup_dir / f"profitra_{stamp}.dump"
        # Credentials are injected by the runtime environment, never passed on the CLI.
        proc = __import__("subprocess").run(
            ["pg_dump", "--format=custom", "--file", str(target), "--dbname", "profitra"],
            check=True, capture_output=True, text=True,
        )
        if proc.stderr:
            logger.debug("pg_dump stderr", extra={"detail": proc.stderr[:200]})
        return target

    async def _offsite(self, path: Path) -> bool:
        remote = self.settings.backup_rclone_remote
        proc = await asyncio.create_subprocess_exec(
            "rclone", "copyto", str(path), f"{remote}/{path.name}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            logger.error("offsite backup failed", extra={"error": stderr.decode(errors="replace")[:200]})
            return False
        return True

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _rotate(self) -> None:
        cutoff = datetime.now(UTC) - timedelta(days=self.settings.backup_retention_days)
        for item in self.settings.backup_dir.glob("profitra_*"):
            try:
                mtime = datetime.fromtimestamp(item.stat().st_mtime, tz=UTC)
            except OSError:
                continue
            if mtime < cutoff:
                item.unlink(missing_ok=True)

    async def restore(self, path: Path, *, confirm: bool) -> None:
        """Restore is destructive: must be called explicitly with confirmation."""
        if not confirm:
            raise ValueError("restore requires confirm=True")
        if not path.exists():
            raise FileNotFoundError(path)
        url = self.settings.database_url
        if url.startswith("sqlite"):
            db_path = Path(url.split("///", 1)[-1].split("?", 1)[0])
            backup_db = sqlite3.connect(path)
            target_db = sqlite3.connect(db_path)
            try:
                backup_db.backup(target_db)
            finally:
                target_db.close()
                backup_db.close()
        else:
            raise NotImplementedError("PostgreSQL restore must be run by the operator with pg_restore")
        logger.warning("database restored", extra={"source": path.name})
