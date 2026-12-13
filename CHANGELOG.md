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
  merges component settings; a different layout replaces the unit. Wiring is rebuilt; cargo that loses its place goes into crates at the
  cargo spawn.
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
  holding the file) is a clear error naming the backup; `--out` can't be the save with `--apply`.
- Reports and `list` print on any console (characters it can't show become `?`).
- Validation before anything is written: IDs, references, containers, cargo conservation, wires,
  circuit box order and an XML round trip.
