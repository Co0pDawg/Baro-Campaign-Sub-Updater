"""Find a base design automatically: the stored base and the snapshot cache.

`snapshot` copies every installed Workshop and local-mod `.sub` into
`<data dir>/SubUpdater/snapshots/<sha256>.sub` and records it in `index.json`,
so a player keeps every version of a sub they ever had. Without `--base`, the
updater scores each candidate against the campaign (see `score`) and uses the
best one scoring at least BASE_THRESHOLD. On equal scores a snapshot identical to
the new design loses (attribute-only updates score the old and new design alike),
and otherwise the earlier candidate wins (the stored base first, then snapshots
oldest first). A candidate identical to
the new design is a valid base: the campaign is then already up to date.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from subupdater import model as m
from subupdater import subxml, units
from subupdater.errors import UsageError

BASE_THRESHOLD = 0.98
_GAME_DATA = Path("Daedalic Entertainment GmbH") / "Barotrauma"


def default_data_dir() -> Path:
    """Return the game's per-OS data folder (where saves and Workshop mods live)."""
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        root = Path(local) if local else Path.home() / "AppData" / "Local"
        return root / _GAME_DATA
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / _GAME_DATA
    return Path.home() / ".local" / "share" / _GAME_DATA


def snapshot_dir(data_dir: Path) -> Path:
    """Return the snapshot cache folder under a data folder."""
    return data_dir / "SubUpdater" / "snapshots"


@dataclass(frozen=True)
class SnapshotResult:
    """What a snapshot run found and stored."""

    found: int
    added: int
    skipped: list[str]


def _mod_info(mod_dir: Path) -> tuple[str, str]:
    filelist = mod_dir / "filelist.xml"
    try:
        root = ET.fromstring(filelist.read_bytes())
    except (OSError, ET.ParseError):
        return "", ""
    return root.get("name", ""), root.get("modversion", "")


def _sources(data_dir: Path, game_dir: Path | None) -> list[tuple[Path, Path]]:
    roots = [data_dir / "WorkshopMods" / "Installed"]
    if game_dir is not None:
        roots.append(game_dir / "LocalMods")
    found: list[tuple[Path, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for mod_dir in sorted(p for p in root.iterdir() if p.is_dir()):
            for sub in sorted(mod_dir.rglob("*.sub")):
                found.append((mod_dir, sub))
    return found


def take_snapshot(data_dir: Path, game_dir: Path | None = None) -> SnapshotResult:
    """Copy every installed mod `.sub` into the snapshot cache.

    Args:
        data_dir: The game's data folder.
        game_dir: The game's install folder (for LocalMods), or None.

    Returns:
        Counts of subs found and newly stored, and the files skipped.
    """
    cache = snapshot_dir(data_dir)
    cache.mkdir(parents=True, exist_ok=True)
    index_path = cache / "index.json"
    index = load_index(cache)
    added = 0
    skipped: list[str] = []
    sources = _sources(data_dir, game_dir)
    today = datetime.date.today().isoformat()
    for mod_dir, sub in sources:
        try:
            data = sub.read_bytes()
            name = subxml.parse_sub(data).get("name", sub.stem)
        except (OSError, UsageError) as err:
            skipped.append(f"{sub}: {err}")
            continue
        digest = hashlib.sha256(data).hexdigest()
        target = cache / f"{digest}.sub"
        if not target.exists():
            target.write_bytes(data)
            added += 1
        if digest not in index:
            mod_name, mod_version = _mod_info(mod_dir)
            index[digest] = {
                "source": str(sub),
                "sub_name": name,
                "mod_name": mod_name,
                "mod_version": mod_version,
                "date": today,
            }
    index_path.write_text(json.dumps(index, indent=2, sort_keys=True), encoding="utf-8")
    return SnapshotResult(found=len(sources), added=added, skipped=skipped)


def load_index(cache: Path) -> dict[str, dict[str, str]]:
    """Read a snapshot cache's index, or return an empty one."""
    try:
        data = json.loads((cache / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def snapshot_candidates(data_dir: Path, sub_name: str) -> list[Path]:
    """Return cached snapshots whose sub name matches, oldest record first."""
    cache = snapshot_dir(data_dir)
    index = load_index(cache)
    found: list[tuple[str, Path]] = []
    for digest, record in index.items():
        path = cache / f"{digest}.sub"
        if record.get("sub_name") == sub_name and path.is_file():
            found.append((record.get("date", ""), path))
    return [p for _, p in sorted(found, key=lambda t: t[0])]


def _score_keys(model: m.SubModel) -> Counter[m.Key]:
    keys: Counter[m.Key] = Counter()
    for eid in model.ids_of(m.DESIGN, m.BOX):
        el = model.by_id[eid]
        if el.tag != "Item" or not m.is_attachable(el):
            keys[m.entity_key(el)] += 1
    return keys


def score(campaign: m.SubModel, candidate: m.SubModel) -> float:
    """Return how well a candidate base fits the campaign, from 0 to 1.

    The lower of the share of the campaign's design keys found in the candidate
    and the share of the candidate's found in the campaign, so a candidate newer
    than the campaign (holding the designer's later additions) scores below 1.
    Keys cover Structures, Hulls, Gaps, WayPoints and non-wire design Items,
    leaving out attachable Items (players add and remove those) on both sides.
    """
    camp = _score_keys(campaign)
    cand = _score_keys(candidate)
    camp_total = sum(camp.values())
    cand_total = sum(cand.values())
    if camp_total == 0 or cand_total == 0:
        return 0.0
    common = sum((camp & cand).values())
    return min(common / camp_total, common / cand_total)


def design_fingerprint(model: m.SubModel) -> Counter[object]:
    """Return a comparable summary of a sub's design (IDs and state ignored)."""
    result: Counter[object] = Counter()
    for eid in model.ids_of(m.DESIGN, m.BOX, m.INTERNAL):
        el = model.by_id[eid]
        result[(m.entity_key(el), units.canonical(el))] += 1
    for eid in model.ids_of(m.WIRE):
        result[("wire", model.by_id[eid].get("identifier", ""))] += 1
    return result


@dataclass(frozen=True)
class BaseChoice:
    """The base picked for a merge, or None for two-way."""

    root: ET.Element | None
    note: str


def choose_base(
    campaign: ET.Element,
    new: ET.Element,
    candidates: Sequence[Path],
    stored: Path | None = None,
) -> BaseChoice:
    """Pick the best base among candidate files.

    Args:
        campaign: The campaign sub root.
        new: The new design root.
        candidates: Candidate base files, in priority order.
        stored: The stored base among them (what the last `--apply` merged), if any;
            it is never ranked down for being identical to the new design.

    Returns:
        The chosen base and a note for the report.
    """
    camp_model = m.SubModel.build(campaign)
    new_print = design_fingerprint(m.SubModel.build(new))
    best: tuple[tuple[float, bool], Path, ET.Element] | None = None
    seen: set[str] = set()
    for path in candidates:
        try:
            data = path.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha256(subxml.decompress_if_gzip(data)).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        try:
            root = subxml.parse_sub(data)
        except UsageError:
            continue
        cand = m.SubModel.build(root)
        value = score(camp_model, cand)
        preferred = path == stored or design_fingerprint(cand) != new_print
        rank = (value, preferred)
        if value >= BASE_THRESHOLD and (best is None or rank > best[0]):
            best = (rank, path, root)
    if best is None:
        return BaseChoice(None, "no base found: two-way merge")
    (value, _), path, root = best
    return BaseChoice(root, f"{path} (score {value:.4f})")
