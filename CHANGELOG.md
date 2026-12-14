# Changelog

## 0.1.0

First release.

- `list`, `update`, `merge` and `snapshot` commands (`baro-sub-update`, or `python -m subupdater`).
- Two-way merge (no base) and three-way merge (with a base): the new design owns map structure, the
  campaign keeps its cargo, damage, upgrades, water, charge and swaps.
- Moved items are paired by identifier and nearest position, within 600 units unless there is one
  of a kind on each side. Campaign-only items are kept when not in the base, or (without a base)
  when attachable or referenced by a kept entity.
- Wires are decided after items: a wire with no surviving end is dropped; without a base, a
  campaign wire between items the new design also has is dropped (`--keep-player-wires` keeps it).
- Soft state (door messages, recharge speeds, planter water, signal and memory values) keeps the
  campaign's value without a base; tags merge as a set; a purchased swap keeps its identifier and
  settings (the design's describe another prefab).
- Circuit boxes are compared by layout: the same layout keeps the campaign's box and memory and
  merges component settings; a different layout replaces the unit. Wiring is rebuilt; cargo that
  loses its place goes into crates at the cargo spawn.
- Automatic base: the stored base from the last `--apply` is trusted when it scores high enough (a
  rerun keeps the player's changes since and says "already up to date"); otherwise the report says
  why and snapshot-cache copies of the same sub are scored both ways. A snapshot identical to the new
  design (wiring included) is used, as "already up to date", only when a two-way merge of the
  campaign changes nothing; otherwise it is ignored and the report says why. Unreadable candidates
  are listed, and an automatic choice ends the report with a hint to run again with `--base none`.
- A new sub whose hull layout mostly differs from the campaign's is refused unless `--force`.
- Save entry names that could escape the save folder are refused.
- `--apply` refuses while the game runs (or when that can't be told, unless `--assume-closed`),
  backs the save up, re-checks its hash and writes atomically. A failed write (such as the game
  holding the file) is a clear error naming the backup.
- Reports and `list` print on any console (characters it can't show become `?`).
- Validation before anything is written: IDs, references, containers, cargo conservation, wires,
  circuit box order and an XML round trip. Inputs with duplicate, missing or zero entity IDs, or a
  circuit box component with a malformed `backingitemid`, are refused.
- Corrupt input (bad gzip or zlib data, an undecodable or repeated entry name, an empty save) is a
  clear error, never a traceback; `list` marks an unreadable sub and exits 1 after listing the rest.
- `--out` and `--report` may not name the save, an input or each other (checked before reading).
- `--apply` holds a lock file, never overwrites a backup (`-2`, `-3`, ...), stages the stored base
  before replacing the save and moves it in after, and says the save was updated when a later step
  fails. The stored base records a hash of the campaign it produced (a purchased swap counts as the
  design's original item) and the campaign's design before each update (the last 20), and is
  skipped when the save was restored from any backup or replaced. Rolling back to an earlier design
  keeps it trusted.
- The snapshot cache writes blobs and `index.json` atomically, rewrites a damaged blob, rebuilds an
  unreadable index (keeping it as `index.json.bad-<date_time>`), records `time` (UTC) and `seq` so
  equal scores go to the oldest snapshot, lists unreadable `filelist.xml` files and retries them, and with
  `--game-dir` also snapshots the vanilla subs in `Content/Submarines`.
- Root attribute changes (such as price or description) are reported, counted as design changes and
  part of the design fingerprint. Two-way merges no longer keep a campaign-only item only because a
  waypoint or wall links to it. A kept circuit box whose component count differs from the new one is
  a report warning. Leftover crates go to the new design's cargo spawn.
- `update` never writes `--out` or `--report` over the save's own files: a backup-named path (or
  one hard-linked to a backup), anything in `<stem>.subupdater/` and the lock file are refused
  before anything is read, with or without `--apply`, and an `--out` that turns out to be the new
  backup stops the update before the save is replaced. With `--apply`, `--out`'s folder is created
  before the save is replaced. An output under a file, or that can't be written, is a usage error
  naming the path.
- A purchased swap that changed the item's size is matched with the nearest design item of its
  original identifier (unambiguous, within 600 units) instead of being removed and re-imported.
- The design fingerprint covers links between design entities, so a save restored after a
  link-only update is caught. With a base, a wire whose end the designer moved is still matched, so
  a wire the player removed stays removed.
- Every circuit box in the result has its components' `backingitemid` checked, and every pin link
  must point at a wire item. Snapshot candidates and the stored base with repeated or missing
  entity IDs are skipped with a note. A kept box pairs its components by component id when every
  one has a distinct id.
