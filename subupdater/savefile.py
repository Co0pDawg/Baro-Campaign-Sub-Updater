"""Safely replace a save file in place (`update --apply`)."""

from __future__ import annotations

import datetime
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from subupdater.errors import MergeError

_TIMEOUT_SECONDS = 15


def sha256_of(data: bytes) -> str:
    """Return the hex sha256 of some bytes."""
    return hashlib.sha256(data).hexdigest()


def game_running() -> bool:
    """Return True when Barotrauma is running on this machine."""
    if sys.platform == "win32":
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Barotrauma.exe", "/NH"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
        return "barotrauma.exe" in result.stdout.lower()
    try:
        result = subprocess.run(
            ["pgrep", "-x", "Barotrauma"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError:
        return False
    return result.returncode == 0


def backup_path(save: Path, now: datetime.datetime | None = None) -> Path:
    """Return the backup path for a save: `<stem>.before-sub-update-<time>.save`."""
    stamp = (now or datetime.datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    return save.with_name(f"{save.stem}.before-sub-update-{stamp}.save")


def stored_base_path(save: Path, entry_name: str) -> Path:
    """Return where the next base for a save entry is stored."""
    return save.parent / f"{save.stem}.subupdater" / entry_name


def backup(save: Path) -> Path:
    """Copy the save to its timestamped backup path and return that path."""
    target = backup_path(save)
    shutil.copy2(save, target)
    return target


def apply(save: Path, original_hash: str, new_bytes: bytes) -> Path:
    """Replace a save with new bytes, safely.

    Refuses while the game runs, backs the save up, re-checks that the save is
    unchanged since it was read, writes a temp file beside it, moves it into
    place and confirms the written hash.

    Args:
        save: The save file.
        original_hash: The sha256 of the save when it was read.
        new_bytes: The new save bytes.

    Returns:
        The backup's path.

    Raises:
        MergeError: The game is running, the save changed, or the write could
            not be confirmed.
    """
    if game_running():
        raise MergeError("Barotrauma is running; close the game before --apply")
    saved = backup(save)
    if sha256_of(save.read_bytes()) != original_hash:
        raise MergeError("the save changed since it was read; nothing written")
    fd, tmp_name = tempfile.mkstemp(dir=save.parent, prefix=f".{save.stem}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(new_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, save)
    finally:
        if tmp.exists():
            tmp.unlink()
    if sha256_of(save.read_bytes()) != sha256_of(new_bytes):
        raise MergeError(f"the written save does not match; restore it from {saved}")
    return saved


def store_base(save: Path, entry_name: str, new_sub_bytes: bytes) -> Path:
    """Store the new design as the next base for this save entry."""
    target = stored_base_path(save, entry_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(new_sub_bytes)
    return target
