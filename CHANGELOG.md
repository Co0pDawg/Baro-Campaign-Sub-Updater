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
- Automatic base: the stored base from the last `--apply`, then snapshot-cache copies of the same sub,
  scored both ways. A base identical to the new design means "already up to date" (no changes).
- A new sub whose hull layout mostly differs from the campaign's is refused unless `--force`.
- Save entry names that could escape the save folder are refused.
- `--apply` refuses while the game runs (or when that can't be told, unless `--assume-closed`),
  backs the save up, re-checks its hash and writes atomically.
- Validation before anything is written: IDs, references, containers, cargo conservation, wires,
  circuit box order and an XML round trip.
