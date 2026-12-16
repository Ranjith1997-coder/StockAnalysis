"""Archive-before-delete for research data (INT-3).

A day directory is compressed into ``{dest}/{YYYY-MM}/{day}.tar.xz`` with a
manifest (file list, sizes, parquet row counts, SHA-256). The archive is
re-opened and verified before the hot source is deleted; any failure leaves
the source untouched.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tarfile
from datetime import date, datetime, timedelta
from pathlib import Path

from lib.logging_util import get_logger

logger = get_logger("archive")


class ArchiveError(RuntimeError):
    pass


def _parquet_rows(path: Path):
    try:
        import pyarrow.parquet as pq
        return int(pq.ParquetFile(path).metadata.num_rows)
    except Exception as exc:
        logger.debug("[archive] row count unavailable for %s: %s", path, exc)
        return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _collect(base: Path, dirs: list[Path]):
    entries = []
    for directory in dirs:
        if not directory.exists():
            continue
        for file in sorted(p for p in directory.rglob("*") if p.is_file()):
            arcname = str(file.relative_to(base))
            entries.append((file, arcname))
    return entries


def archive_paths(base: Path, dirs: list[Path], day: str, dest_root: Path) -> Path:
    """Archive ``dirs`` (under ``base``) into one day archive, verify, delete."""
    base = Path(base)
    dest_root = Path(dest_root)
    entries = _collect(base, dirs)
    if not entries:
        return None
    month = day[:7]
    out_dir = dest_root / month
    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{day}.tar.xz"
    manifest_path = out_dir / f"{day}.manifest.json"
    tmp_archive = archive.with_suffix(".partial")

    files_meta = []
    with tarfile.open(tmp_archive, "w:xz") as tar:
        for file, arcname in entries:
            tar.add(file, arcname=arcname)
            files_meta.append({
                "path": arcname, "size": file.stat().st_size,
                "rows": _parquet_rows(file) if file.suffix == ".parquet" else None,
            })
    tmp_archive.replace(archive)
    sha = _sha256(archive)

    names_expected = {arc for _, arc in entries}
    with tarfile.open(archive, "r:xz") as tar:
        names_found = {m.name for m in tar.getmembers() if m.isfile()}
    if names_found != names_expected:
        raise ArchiveError(f"archive verification failed for {day}: member mismatch")

    manifest = {"day": day, "archive": archive.name, "sha256": sha,
                "created_at": datetime.now().isoformat(), "files": files_meta}
    tmp_manifest = manifest_path.with_suffix(".partial")
    tmp_manifest.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    tmp_manifest.replace(manifest_path)

    # Verified: now remove the hot source directories.
    for directory in dirs:
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=False)
    logger.info("[archive] %s -> %s (%d files, %d bytes)", day, archive, len(entries), archive.stat().st_size)
    return archive


def restore_archive(archive: Path, dest: Path) -> None:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:xz") as tar:
        tar.extractall(dest, filter="data")


def find_day_dirs(root: Path) -> dict[str, list[Path]]:
    """All leaf directories named like an ISO date, grouped by date."""
    found: dict[str, list[Path]] = {}
    root = Path(root)
    if not root.exists():
        return found
    for path in root.rglob("*"):
        if not path.is_dir():
            continue
        try:
            date.fromisoformat(path.name)
        except ValueError as exc:
            logger.debug("[archive] skipping non-date dir %s: %s", path.name, exc)
            continue
        found.setdefault(path.name, []).append(path)
    return found


def archive_old(root: Path, dest_root: Path, keep_days: int,
                today: date | None = None, dry_run: bool = False) -> int:
    root = Path(root)
    today = today or date.today()
    cutoff = today - timedelta(days=keep_days)
    archived = 0
    for day, dirs in sorted(find_day_dirs(root).items()):
        try:
            d = date.fromisoformat(day)
        except ValueError as exc:
            logger.debug("[archive] skipping unparseable day %s: %s", day, exc)
            continue
        if d >= cutoff:
            continue
        if dry_run:
            logger.info("[archive] dry-run would archive %s (%d dirs)", day, len(dirs))
            archived += 1
            continue
        archive_paths(root, dirs, day, dest_root)
        archived += 1
    return archived
