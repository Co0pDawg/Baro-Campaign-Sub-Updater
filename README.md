# Baro-Campaign-Sub-Updater

Update a Barotrauma campaign save's submarine to a newer version of its design, keeping the
campaign's cargo, damage and upgrades.

A campaign keeps its own copy of your submarine inside the `.save` file. When the sub's designer
publishes a new version (a Workshop update, or your own edit in the sub editor), the campaign keeps
the old design forever. This tool merges the new design into the campaign's copy. It works for any
sub: vanilla, Workshop or self-made, modded items included.

**Back up first, and close the game.** The tool never touches your save unless you pass `--apply`,
and even then it makes a backup first, but a copy of your own costs nothing.

## What it does

- Takes the new design's walls, hulls, gaps and waypoints (players can't build those).
- Adds items and wires the designer added, and removes ones the designer removed (when it can tell,
  see "Base" below).
- Moves items the designer moved, keeping the campaign's item (and what is inside it).
- Keeps everything the campaign did to the sub: cargo, item condition, upgrades, water and oxygen,
  battery charge, switch and door states, purchased item swaps, and items you attached yourself.
  An item you bought a swap for keeps all its own settings: the designer's settings describe the
  item it replaced, so none of them apply to it. When the swap changed the item's size (and so its
  outline), it is still matched with the designer's original item nearest to it (within 600 units,
  and only when exactly one is nearest), so it is neither removed nor added back.
- Replaces a circuit box as a whole when the designer changed its layout, and otherwise keeps it
  with its memory, applying the designer's component settings.
- Puts cargo that lost its place (its cabinet was removed, its room is gone, or its position can't
  be read) into metal crates at the new design's cargo spawn point (or the campaign's, or the
  middle of the first room), and lists it in the report.
- Never imports the designer's starting stock: your campaign already has its own.
- Checks the inputs first (every entity has its own ID) and the result before writing anything:
  unique IDs, no broken references, every piece of your cargo still present, wires linked at most
  twice and every pin link pointing at a wire, every circuit box component's backing item readable,
  circuit boxes in loadable order.

## What it doesn't do

- Docked shuttles (subs with a `LinkedSubmarine`) are refused.
- Multiplayer saves use the same file format but are untested.
- It doesn't know pin wire limits or item sizes (that needs game data): the report warns when a pin
  ends up with more wires than before, and every leftover goes into a crate.
- Modded items need their mods enabled in game, as for any sub.

## Install

Python 3.10 or newer, no other dependencies.

    pip install .
    baro-sub-update --help

or run it from this folder without installing:

    python -m subupdater --help

## Where saves live

- Windows: `%LOCALAPPDATA%/Daedalic Entertainment GmbH/Barotrauma`
- Linux: `~/.local/share/Daedalic Entertainment GmbH/Barotrauma`
- macOS: `~/Library/Application Support/Daedalic Entertainment GmbH/Barotrauma`

Multiplayer saves are in the `Multiplayer/` folder inside it. A custom save path set in the game's
settings overrides these.

## Usage

    baro-sub-update list "My Campaign.save"
    baro-sub-update update "My Campaign.save" --new "path/to/New Version.sub" --sub "My Sub.sub"
    baro-sub-update update "My Campaign.save" --new "path/to/New Version.sub" --sub "My Sub.sub" --apply

File names use the save's name without `.save` (its stem). For `My Campaign.save`:

- the dry run writes `My Campaign.updated.save`;
- `--apply` backs up to `My Campaign.before-sub-update-2026-12-13_193000.save` (date and time);
- the stored base goes to `My Campaign.subupdater/My Sub.sub`, with `My Sub.sub.json` beside it;
- while `--apply` runs it holds the lock file `My Campaign.subupdater.lock`.

- `list` shows the save's files, and for each sub its name and entity counts. A sub it can't read is
  shown as `sub: unreadable (<reason>)`; the rest is still listed, and it exits with `1`.
- `update` is a dry run by default: it writes `<stem>.updated.save` beside the original and prints a
  report. Read the report, then run it again with `--apply` to replace the original.
- `--sub` is needed when the save holds several subs (every sub you own is in the save).
- `--apply` refuses while the game is running, takes the lock file (a second update on the same save
  stops with "another update is running on this save"; if no update is running, the lock is stale:
  delete it), backs the save up to `<stem>.before-sub-update-<date_time>.save` (adding `-2`, `-3`, ...
  rather than overwriting an existing backup), checks the save hasn't changed since it was read,
  writes it atomically, checks the written file and then stores the base. When it can't tell whether
  the game is running (the process list can't be read), it refuses unless you close the game and
  add `--assume-closed`. If the save can't be written (for example the game still holds it), it
  stops with an error that names the backup. If the save was written but the base (or `--out`)
  could not be, the error says the save was updated and names the backup.
- `--out` and `--report` can't name the save, `--new`, `--base` or each other, or sit under a file
  instead of a folder (checked before anything is read); an output that can't be written is a usage
  error (exit 2). For `update` they also can't be a backup of the save (named
  `<stem>.before-sub-update-*.save` beside it, or the same file as one), anything in its base folder
  `<stem>.subupdater/`, or its lock file `<stem>.subupdater.lock`, with or without `--apply`. With
  `--apply`, `--out`'s folder is created before the save is replaced, and if `--out` turns out to
  be the backup just made, the tool stops before the save is touched.
- `--report <file>` also writes the report to a file (before `--apply` replaces the save).
- `--drop-unmatched` removes every campaign item and wire the new design doesn't have, in both
  modes: attachable items, items something still points at, wires to items you placed, and, with a
  base, even items and wires the base shows you added. Their contents go to crates. By default
  they are kept (see below).
- `--keep-player-wires` (two-way) keeps every campaign wire the new design lacks, as long as an item
  it connects is still there (by default only wires to items you placed are kept, see below).
- `--force` merges even when the new sub doesn't look like the campaign's: by default the tool stops
  when less than half of the campaign's hull layout (walls, hulls, gaps, waypoints) is in the new sub.
- Save files whose entry names could point outside the save folder (`..`, `/`, `\`, `:`) are refused.
- `merge --campaign <sub> --new <sub> [--base <sub>] --out <file>` does the same merge on bare `.sub`
  or XML files. The output is gzipped when `--out` ends in `.sub`, plain XML otherwise.

## Base: the old design

The merge is better with a **base**: the version of the design your campaign started on. With it,
the tool can tell what the designer changed from what you changed (three-way merge). Without it, it
has to guess (two-way merge).

Most players have no base: Steam replaces the Workshop copy when the sub updates. So:

1. **Take snapshots.** Run this once now, and again before you subscribe to updates:

       baro-sub-update snapshot

   It copies every sub in your installed Workshop mods (and, with `--game-dir <game folder>`, your
   `LocalMods` and the vanilla subs in `Content/Submarines`) into `SubUpdater/snapshots/` in the
   game data folder (the folder in "Where saves live" above; `--data-dir <folder>` picks another,
   and `update` and `merge` take the same `--data-dir`), with an `index.json` saying where and
   when (in UTC) each came from. It's cheap, and it keeps every version you ever had. A damaged
   snapshot is rewritten, and an unreadable `index.json` is kept as `index.json.bad-<date_time>`
   and rebuilt from the cached subs.
2. **The stored base.** After a successful `--apply`, the tool stores the new design as
   `<stem>.subupdater/<sub>.sub`, so the next update has a base. Beside it, `<sub>.sub.json`
   records the campaign it produced; if you restore or replace the save, the campaign no longer
   matches and the stored base is skipped ("skipped stored base ...: the campaign no longer
   matches what was applied"). It also records the campaign's design from before each update that
   changed it (the last 20), so a save restored from any of its backups is caught even when the
   update changed only settings or links between items. An item you bought a swap for is compared by the design's
   original item identifier, but a swap to an item of a different size moves its outline, so the
   stored base is then skipped and the tool falls back to the snapshots or a two-way merge (which
   resets settings you changed on design items). Pass `--base <file>` with the design you last
   applied to keep them.
3. **Automatic choice.** Without `--base`, the tool scores the stored base and the snapshots of the
   same sub by how closely each matches your campaign's design (the lower of the share of the
   campaign found in it and the share of it found in the campaign, leaving out attachable items).
   The stored base is trusted: when it scores at least 98% it is used, ahead of every snapshot.
   Otherwise (or when it can't be read) the report says so ("skipped stored base") and the tool uses
   the best snapshot scoring at least 98%, the oldest on equal scores. The report says which base it
   used, or "no base found: two-way merge", lists any snapshot it couldn't read or whose entity IDs
   are repeated or missing ("skipped candidate"; a stored base like that is "skipped stored base"),
   and ends with a hint when it picked a base itself: run again with `--base none` to
   ignore it.
4. **Already up to date.** When the stored base is identical to the new design (including its
   wiring), the report says "already up to date with this design", and the three-way merge keeps
   whatever you changed since (a wire you added, a setting you changed). Running an applied update
   again is therefore safe. A snapshot identical to the new design proves nothing by itself: one taken
   after Steam updated the sub looks just the same. So the tool first runs a two-way merge of your
   campaign against the new design, and uses that snapshot ("already up to date") only when the merge
   changes nothing. Otherwise it reports "ignored candidate ...: identical to the new design, but the
   campaign still differs from it (N changes)" and uses an older snapshot, or a two-way merge.
   Snapshots taken before you update still give the best result (a three-way merge).

You can also give a base by hand with `--base <old.sub>`: an old copy from
`WorkshopMods/Installed/<id>` before it updates, or one from the sub's git history.

### What a two-way merge can't know

- Without a base, "the designer removed this item" looks the same as "the player added this item".
  A campaign item that isn't in the new design is kept when you could have placed it (an attachable
  item) or when something kept still points at it (for example a core a machine spawned and linked
  to itself); it is listed as "kept" with the reason. Other campaign items that aren't in the new
  design are removed, and their contents go to crates. A link from a waypoint or a wall doesn't
  count: the new design owns those and rewrites their links. With a base, an item the base doesn't
  have is always kept (unless `--drop-unmatched`), and one the designer removed is removed.
- Wires are decided after items. A wire left with nothing to connect is removed in every mode.
  Without a base, a campaign wire the new design lacks is removed when both its ends are items the
  new design also has (the designer rewired them), and kept when it connects an item you placed.
- Without a base, the new design's settings win on every matched item, except campaign state (damage,
  charge, water, switch states, purchased swaps, and anything an upgrade changed) and soft state:
  values you or signals change in play but a designer also sets (door messages, recharge speeds,
  planter water, signal and memory component values), which keep the campaign's. Without a base,
  other settings you changed in play, such as a label's text, go back to the designer's. With a
  base, soft state takes the designer's value only where the designer changed it.
- Item tags are merged as a set: tags mods or play added stay, and the designer's new tags are added.
- Links between items (`linked`) are merged: the campaign keeps its own links and gains the
  designer's new ones.
- An attachable item you removed comes back only if the designer still has it.
- A circuit box is compared by its layout (components, their places, its wires and connection
  labels). With the same layout the campaign's box stays, memory included, and the designer's
  component settings apply, each to the component with the same component id (or, when the ids
  aren't all distinct, in component order); with a different layout the designer's box replaces it, which resets the
  values its memory components learned in play.
- An item the designer moved is matched only within 600 units, unless it is the only one of its kind
  missing on each side; otherwise it counts as removed and added. With a base, a wire whose end the
  designer moved is still the same wire, so one you removed stays removed.

## Report

The report lists the input counts, design changes applied (added, removed, moved, attribute changes,
the sub's own settings such as its price or description included, circuit boxes replaced), player
changes respected, leftovers by item, designer stock skipped, references removed and warnings.
Read it before `--apply`.

## Exit codes

`0` success; `1` the merge or its validation failed, `--apply` refused (the game is running, the
save changed, the lock is taken) or failed (the message says whether the save was updated, and
names the backup), or `list` found an unreadable sub; `2` bad usage, an input that isn't a save
or a sub, or an output path that can't be used (a backup, base file or lock file of the save, a
folder that can't be created, or an `--out` that is the backup `--apply` just made; each stops
before the save is touched).

## Development

    python -m unittest discover -s tests -v

An opt-in acceptance test runs on a real save when `SUBUPDATER_ACCEPT_DIR` points at a folder holding
`campaign.save`, `base.sub`, `new.sub` and `expected.sub`. Never commit game, campaign or save files.

## License

MIT for the code (see `LICENSE`).
