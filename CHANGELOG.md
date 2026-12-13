# Changelog

## 0.1.0

First release.

- `list`, `update`, `merge` and `snapshot` commands (`baro-sub-update`, or `python -m subupdater`).
- Two-way merge (no base) and three-way merge (with a base): the new design owns map structure, the
  campaign keeps its cargo, damage, upgrades, water, charge and swaps.
- Moved items are paired by identifier and nearest position. Campaign-only items are kept when not in
  the base, or (without a base) when attachable, a wire, or referenced by a kept entity.
- Circuit boxes are compared by layout: the same layout keeps the campaign's box and memory and
  merges component settings; a different layout replaces the unit. Wiring is rebuilt; cargo that loses its place goes into crates at the
  cargo spawn.
- Automatic base: the stored base from the last `--apply`, then snapshot-cache copies of the same sub.
- `--apply` refuses while the game runs, backs the save up, re-checks its hash and writes atomically.
- Validation before anything is written: IDs, references, containers, cargo conservation, wires,
  circuit box order and an XML round trip.
