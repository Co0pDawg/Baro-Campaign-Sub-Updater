"""Safely replace a save file in place (`update --apply`)."""

from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from subupdater.container import check_entry_name
from subupdater.errors import MergeError, UsageError

_TIMEOUT_SECONDS = 15
MAX_PRE_UPDATE_FINGERPRINTS = 20


def sha256_of(data: bytes) -> str:
    """Return the hex sha256 of some bytes."""
    return hashlib.sha256(data).hexdigest()


def game_running() -> bool | None:
    """Return whether Barotrauma is running here: True, False, or None when unknown.

    Unknown when the process list cannot be read: `tasklist` / `pgrep` missing,
    timing out, refused, or exiting with an error.
    """
    windows = sys.platform == "win32"
    command = (
        ["tasklist", "/FI", "IMAGENAME eq Barotrauma.exe", "/NH"]
        if windows
        else ["pgrep", "-x", "Barotrauma"]
    )
    try:
        result = subprocess.run(command, capture_output=True, timeout=_TIMEOUT_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if windows:
        if result.returncode != 0:
            return None
        # tasklist prints in the console's code page (not UTF-8 on non-English Windows).
        stdout = result.stdout
        text = stdout.decode(errors="replace") if isinstance(stdout, bytes) else str(stdout)
        return "barotrauma.exe" in text.lower()
    if result.returncode in (0, 1):  # pgrep: 0 found, 1 none found
        return result.returncode == 0
    return None


@dataclass(frozen=True)
class StoredBase:
    """The design to store as a save entry's next base after `--apply`.

    `campaign_keys_sha256` identifies the campaign the design was applied to
    (`bases.keys_hash` of the merged sub), so a restored or replaced save does
    not trust it. `pre_update_fingerprint` (`bases.fingerprint_hash` of the
    campaign before the update, set only when the update changed its design) is
    added to the `pre_update_fingerprints` already stored, which catch a save
    restored from any of its backups even after a settings-only update.
    `applied_fingerprint` (the merged campaign's) is removed from that list, so
    rolling back to an earlier design keeps the stored base trusted.
    """

    entry_name: str
    data: bytes
    campaign_keys_sha256: str
    pre_update_fingerprint: str = ""  # campaign design before the update, when it changed
    applied_fingerprint: str = ""  # campaign design after the update (never a restore)


def pre_update_fingerprints(meta: object) -> list[str]:
    """Return the pre-update fingerprints in a stored base's parsed `<entry>.json`, oldest first.

    Reads `pre_update_fingerprints` (a list of strings) or, from older
    versions, the single `pre_update_fingerprint_sha256`. Anything else
    (not an object, a wrong type, non-string entries) gives an empty list.
    """
    if not isinstance(meta, dict):
        return []
    found = meta.get("pre_update_fingerprints")
    if isinstance(found, list):
        return [value for value in found if isinstance(value, str) and value]
    legacy = meta.get("pre_update_fingerprint_sha256")
    return [legacy] if isinstance(legacy, str) and legacy else []


def _stored_meta(meta_path: Path, base: StoredBase) -> bytes:
    """Return the `<entry>.json` to store: the keys hash and the fingerprint list.

    Starts from the list in the existing file (an unreadable one counts as
    empty), appends this update's pre-update fingerprint when it changed the
    design, and keeps the newest MAX_PRE_UPDATE_FINGERPRINTS.
    """
    try:
        old: object = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = None
    prints = pre_update_fingerprints(old)
    if base.pre_update_fingerprint:
        prints.append(base.pre_update_fingerprint)
    # The design just applied is the current one, not a restore: a rollback to an
    # earlier design must not make every later rerun skip the stored base.
    prints = [p for p in prints if p != base.applied_fingerprint]
    fields = {
        "campaign_keys_sha256": base.campaign_keys_sha256,
        "pre_update_fingerprints": prints[-MAX_PRE_UPDATE_FINGERPRINTS:],
    }
    return json.dumps(fields).encode()


def backup_path(save: Path, now: datetime.datetime | None = None) -> Path:
    """Return the backup path for a save: `<stem>.before-sub-update-<time>.save`."""
    stamp = (now or datetime.datetime.now()).strftime("%Y-%m-%d_%H%M%S")
    return save.with_name(f"{save.stem}.before-sub-update-{stamp}.save")


def is_backup_name(name: str, save: Path) -> bool:
    """Return True when a file name has the form of a backup of `save` (`backup_path`)."""
    name = os.path.normcase(name)
    prefix = os.path.normcase(f"{save.stem}.before-sub-update-")
    return name.startswith(prefix) and name.endswith(os.path.normcase(".save"))


def same_file(a: Path, b: Path) -> bool:
    """Return True when two paths name the same file (a hard link counts), existing or not."""
    try:
        if os.path.samefile(a, b):
            return True
    except OSError:
        pass  # one of them does not exist yet: compare the paths
    return os.path.normcase(a.resolve()) == os.path.normcase(b.resolve())


def lock_path(save: Path) -> Path:
    """Return the lock file held while `--apply` replaces a save."""
    return save.with_name(f"{save.stem}.subupdater.lock")


def base_folder(save: Path) -> Path:
    """Return the folder holding a save's stored bases: `<stem>.subupdater`."""
    return save.parent / f"{save.stem}.subupdater"


def stored_base_path(save: Path, entry_name: str) -> Path:
    """Return where the next base for a save entry is stored.

    Raises:
        UsageError: The entry name could escape the folder.
    """
    return base_folder(save) / check_entry_name(entry_name)


def stored_meta_path(stored: Path) -> Path:
    """Return the `<entry>.json` written beside a stored base."""
    return stored.with_name(f"{stored.name}.json")


def backup(save: Path) -> Path:
    """Copy the save to a new backup file and return its path.

    The backup is created exclusively: when the timestamped name is taken,
    `-2`, `-3`, ... is added, so an existing backup is never overwritten.
    """
    first = backup_path(save)
    n = 1
    while True:
        target = first if n == 1 else first.with_name(f"{first.stem}-{n}{first.suffix}")
        n += 1
        with open(save, "rb") as src:
            try:
                out = open(target, "xb")
            except FileExistsError:
                continue
            with out:
                try:
                    shutil.copyfileobj(src, out)
                except BaseException:
                    out.close()
                    target.unlink()
                    raise
        return target


def apply(
    save: Path,
    original_hash: str,
    new_bytes: bytes,
    assume_closed: bool = False,
    base: StoredBase | None = None,
    keep_clear: Path | None = None,
) -> Path:
    """Replace a save with new bytes, safely, and store the next base.

    Refuses while the game runs, takes the save's lock file, backs the save up,
    re-checks that the save is unchanged since it was read, writes the base to
    temp files in the base folder, writes a temp file beside the save and moves
    it into place, confirms the written hash, then moves the base files into
    place. The lock is removed at the end in every case.

    Args:
        save: The save file.
        original_hash: The sha256 of the save when it was read.
        new_bytes: The new save bytes.
        assume_closed: Go ahead when it cannot be told whether the game runs.
        base: The design to store as the next base, or None.
        keep_clear: A path the caller writes next (`--out`), which must not be
            the backup.

    Returns:
        The backup's path.

    Raises:
        MergeError: The game is running (or may be), the lock is taken, the
            save changed, the backup or a write failed (an OSError, such as the
            game holding the file), or the write could not be confirmed. Once the
            save is replaced, a failure to store the base says the save was
            updated.
        UsageError: `keep_clear` is the backup just made (the save is unchanged).
    """
    running = game_running()
    if running:
        raise MergeError("Barotrauma is running; close the game before --apply")
    if running is None and not assume_closed:
        raise MergeError(
            "could not tell whether Barotrauma is running; close the game and pass "
            "--assume-closed to apply"
        )
    lock = lock_path(save)
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError as err:
        raise MergeError(
            f"another update is running on this save (or a stale lock: delete {lock})"
        ) from err
    except OSError as err:
        raise MergeError(f"could not create the lock file {lock}: {err}; nothing written") from err
    try:
        return _apply_locked(save, original_hash, new_bytes, base, keep_clear)
    finally:
        lock.unlink(missing_ok=True)


def _apply_locked(
    save: Path,
    original_hash: str,
    new_bytes: bytes,
    base: StoredBase | None,
    keep_clear: Path | None,
) -> Path:
    try:
        saved = backup(save)
    except OSError as err:
        raise MergeError(f"could not back up {save}: {err}; nothing written") from err
    if keep_clear is not None and same_file(keep_clear, saved):
        raise UsageError(
            f"--out {keep_clear} is the backup {saved}, which must be kept; the save is "
            "unchanged, pick another --out"
        )
    staged: list[tuple[Path, Path]] = []  # (temp file, target)
    made_dir: Path | None = None
    try:
        try:
            if sha256_of(save.read_bytes()) != original_hash:
                raise MergeError("the save changed since it was read; nothing written")
        except OSError as err:
            raise MergeError(f"could not re-read {save}: {err}; nothing written") from err
        if base is not None:
            target = stored_base_path(save, base.entry_name)
            if not target.parent.is_dir():
                made_dir = target.parent
            meta_target = stored_meta_path(target)
            meta = _stored_meta(meta_target, base)
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                staged.append((_temp_with(target, base.data), target))
                staged.append((_temp_with(meta_target, meta), meta_target))
            except OSError as err:
                raise MergeError(
                    f"could not write the base to {target.parent}: {err}; nothing written"
                ) from err
        try:
            write_atomic(save, new_bytes)
            written = save.read_bytes()
        except OSError as err:
            raise MergeError(
                f"could not write {save}: {err}. Close the game (or whatever holds the file) "
                f"and try again; if the save is damaged, restore it from the backup {saved}"
            ) from err
        if sha256_of(written) != sha256_of(new_bytes):
            raise MergeError(f"the written save does not match; restore it from {saved}")
        try:
            for tmp, target in staged:
                os.replace(tmp, target)
        except OSError as err:
            raise MergeError(
                f"the save was updated (backup: {saved}) but the base could not be stored: {err}"
            ) from err
        return saved
    finally:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        if made_dir is not None:
            with contextlib.suppress(OSError):  # best effort: leave no empty base folder behind
                made_dir.rmdir()


def _temp_with(target: Path, data: bytes) -> Path:
    """Write data to a new temp file beside `target` and return its path."""
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise
    return Path(name)


def write_atomic(path: Path, data: bytes) -> None:
    """Write data to a temp file beside `path` and move it into place."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()
