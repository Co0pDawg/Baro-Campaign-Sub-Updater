"""Merge a new sub design into a campaign's copy of the sub.

Three-way with a base (the design the campaign started from), two-way without.
See README.md for the rules; the spec's ownership table is in `_decide_items`.
"""

from __future__ import annotations

import copy
import math
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from subupdater import leftovers, subxml, units, validate
from subupdater import model as m
from subupdater.errors import MergeError
from subupdater.match import (
    MOVE_LIMIT,
    Matching,
    match,
    match_internals,
    match_keyed,
    match_wires,
)
from subupdater.report import Report
from subupdater.state import (
    ROOT_STATE_ATTRIBUTES,
    STATE_ATTRIBUTES,
    is_soft_state,
    is_state_attribute,
    is_state_child,
)

MAP_TAGS = frozenset({"Structure", "Hull", "Gap", "WayPoint"})
# Below this share of the campaign's map keys found in new, the new sub is
# taken for a different sub and refused (unless --force).
SAME_SUB_SHARE = 0.5


@dataclass(frozen=True)
class MergeOptions:
    """Switches that change the merge."""

    # Drop every unmatched campaign design item and campaign-only wire, both modes.
    drop_unmatched: bool = False
    # Two-way: keep every campaign-only wire with at least one surviving end.
    keep_player_wires: bool = False
    force: bool = False  # skip the wrong-sub check


@dataclass
class MergeResult:
    """The merged sub and what happened."""

    root: ET.Element
    report: Report
    crate_ids: frozenset[int]


@dataclass
class _Pair:
    """A campaign entity kept and merged with its new counterpart."""

    new_id: int
    base: ET.Element | None
    base_to_new: Mapping[int, int]
    # True when the campaign element stands in for the base (two-way, and map
    # structure, which new owns): new wins wherever it differs, but new cannot
    # express a removal, so an attribute or child missing from new keeps the
    # campaign's.
    base_is_campaign: bool = False


@dataclass
class _Plan:
    pairs: dict[int, _Pair] = field(default_factory=dict)
    imports: set[int] = field(default_factory=set)
    dropped: set[int] = field(default_factory=set)
    replaced_boxes: set[int] = field(default_factory=set)


def merge(
    campaign: ET.Element,
    new: ET.Element,
    base: ET.Element | None = None,
    options: MergeOptions | None = None,
) -> MergeResult:
    """Merge `new` into `campaign`, using `base` when given.

    Args:
        campaign: The campaign's sub root (not modified).
        new: The new design's root (not modified).
        base: The design the campaign started from, or None for two-way.
        options: Merge switches.

    Returns:
        The merged root, its report and the leftover crate IDs.

    Raises:
        MergeError: An input has duplicate, missing or zero entity IDs, an input
            embeds a LinkedSubmarine, the new sub doesn't look like the
            campaign's (unless forced), IDs run out, or the result fails
            validation.
    """
    opts = options or MergeOptions()
    for name, root in (("campaign", campaign), ("new", new), ("base", base)):
        if root is not None:
            validate.check_input_ids(name, root)
    return _Merger(campaign, new, base, opts).run()


class _Merger:
    def __init__(
        self,
        campaign: ET.Element,
        new: ET.Element,
        base: ET.Element | None,
        options: MergeOptions,
    ) -> None:
        self.c = m.SubModel.build(campaign)
        self.n = m.SubModel.build(new)
        self.b = m.SubModel.build(base) if base is not None else None
        for name, model in (("campaign", self.c), ("new", self.n), ("base", self.b)):
            if model is not None and model.has_linked_submarine():
                raise MergeError(
                    f"the {name} sub embeds a LinkedSubmarine (a docked shuttle); "
                    "v1 cannot merge subs with linked submarines"
                )
        self.opts = options
        self.report = Report(mode="three-way" if self.b is not None else "two-way")
        self.plan = _Plan()
        self.id_map: dict[int, int] = {}
        self.campaign_only_kept: set[int] = set()
        self._upgraded: set[tuple[str, str]] = set()
        self.cn = Matching()
        self.bn = Matching()
        self.bc = Matching()

    # ------------------------------------------------------------------ run
    def run(self) -> MergeResult:
        self._count_inputs()
        self.cn = match_keyed(self.c, self.n)
        self._check_same_sub()
        if self.b is not None:
            self.bn = match(self.b, self.n)
            self.bc = match(self.b, self.c)
        self._warn_count_diffs()
        self._decide_items()
        self._pair_moves()
        if self.b is not None:
            # A wire whose ends the designer moved is the same wire in base and new.
            match_wires(self.b, self.n, self.bn)
        match_wires(self.c, self.n, self.cn)
        match_internals(self.c, self.n, self.cn)
        self._decide_rest()
        self._decide_boxes()
        self._assign_ids()
        out = self._build()
        crate_ids = leftovers.place(out, self.c, self.n, self.report, self._next_id)
        self._remove_dangling(out)
        self._merge_root(out)
        subxml.set_tails(out)
        validate.validate_or_raise(out, self.c, frozenset(crate_ids))
        return MergeResult(root=out, report=self.report, crate_ids=frozenset(crate_ids))

    def _check_same_sub(self) -> None:
        """Refuse a new sub whose hull layout hardly matches the campaign's (unless forced)."""
        if self.opts.force:
            return
        camp_map = [cid for cid in self.c.ids_of(m.DESIGN) if self._cel(cid).tag in MAP_TAGS]
        if not camp_map:
            return
        share = sum(1 for cid in camp_map if cid in self.cn.a_to_b) / len(camp_map)
        if share < SAME_SUB_SHARE:
            raise MergeError(
                f"the new sub doesn't look like this campaign's sub ({share:.0%} of the hull "
                "layout matches); pass --force to merge anyway"
            )

    def _count_inputs(self) -> None:
        for name, model in (("campaign", self.c), ("new", self.n), ("base", self.b)):
            if model is None:
                continue
            counts: Counter[str] = Counter()
            for eid in model.order:
                counts[model.by_id[eid].tag] += 1
                counts[f"({model.kind[eid]})"] += 1
            self.report.inputs[name] = counts
        for eid in self.n.order:
            if self.n.is_cargo(eid):
                self.report.stock_skipped[self.n.by_id[eid].get("identifier", "")] += 1

    def _warn_count_diffs(self) -> None:
        for label, matching in (("campaign/new", self.cn), ("base/new", self.bn)):
            for key, a, b in matching.count_diffs:
                self.report.warnings.append(
                    f"key {key} occurs {a} time(s) vs {b} time(s) ({label}); paired in order"
                )

    # ------------------------------------------------------------- decisions
    def _cel(self, cid: int) -> ET.Element:
        return self.c.by_id[cid]

    def _nel(self, nid: int) -> ET.Element:
        return self.n.by_id[nid]

    def _decide_items(self) -> None:
        """Apply the ownership table to non-wire design entities.

        B = in base, N = in new, C = in campaign:
        B N C -> merge; - N C -> keep campaign; - N - -> import;
        B N - -> player removed (map structure is still imported);
        B - C -> designer removed; - - C -> kept (two-way: see _decide_rest).
        Map structure (Structure, Hull, Gap, WayPoint) is owned by new.
        """
        three = self.b is not None
        for nid in self.n.ids_of(m.DESIGN, m.BOX):
            el = self._nel(nid)
            cid = self.cn.b_to_a.get(nid)
            bid = self.bn.b_to_a.get(nid) if three else None
            if cid is not None:
                self.plan.pairs[cid] = self._pair_for(cid, nid, bid, el.tag)
            elif bid is not None and el.tag not in MAP_TAGS:
                self.report.player_removed.append(m.key_text(el))
            else:
                self.plan.imports.add(nid)

    def _pair_for(self, cid: int, nid: int, bid: int | None, tag: str) -> _Pair:
        if tag in MAP_TAGS:
            # New owns map structure: compare new with the campaign itself.
            return _Pair(nid, self._cel(cid), self.cn.a_to_b, base_is_campaign=True)
        if self.b is None:
            # Two-way: new wins for every attribute except campaign state.
            return _Pair(nid, self._cel(cid), self.cn.a_to_b, base_is_campaign=True)
        if bid is not None:
            return _Pair(nid, self.b.by_id[bid], self.bn.a_to_b)
        # Three-way, not in base: the same addition on both sides; keep the campaign's.
        return _Pair(nid, None, {})

    def _unmatched_campaign_items(self) -> list[int]:
        return [
            cid
            for cid in self.c.ids_of(m.DESIGN, m.BOX)
            if cid not in self.cn.a_to_b and self._cel(cid).tag == "Item"
        ]

    def _pair_moves(self) -> None:
        """Pair a campaign-only item with a new-only one of the same identifier.

        In three-way only items the designer changed qualify: the campaign item
        must be in base and the new item must not. Nearest pairs first, and only
        within MOVE_LIMIT, unless the identifier has exactly one unmatched
        instance on each side.
        """
        camp = self._unmatched_campaign_items()
        if self.b is not None:
            camp = [cid for cid in camp if cid in self.bc.b_to_a]
        new_ids = [
            nid
            for nid in self.plan.imports
            if self._nel(nid).tag == "Item" and (self.b is None or nid not in self.bn.b_to_a)
        ]
        candidates: list[tuple[float, int, int]] = []
        for cid in camp:
            c_el = self._cel(cid)
            c_pos = subxml.centre_of(c_el)
            for nid in new_ids:
                n_el = self._nel(nid)
                if n_el.get("identifier") != c_el.get("identifier"):
                    continue
                n_pos = subxml.centre_of(n_el)
                if c_pos is None or n_pos is None:
                    continue
                candidates.append((math.dist(c_pos, n_pos), cid, nid))
        c_count = Counter(self._cel(cid).get("identifier") for cid in camp)
        n_count = Counter(self._nel(nid).get("identifier") for nid in new_ids)
        used_c: set[int] = set()
        used_n: set[int] = set()
        for dist, cid, nid in sorted(candidates):
            if cid in used_c or nid in used_n:
                continue
            ident = self._cel(cid).get("identifier")
            if dist > MOVE_LIMIT and not (c_count[ident] == 1 and n_count[ident] == 1):
                continue
            used_c.add(cid)
            used_n.add(nid)
            self.plan.imports.discard(nid)
            self.cn.pair(cid, nid)
            bid = self.bc.b_to_a.get(cid) if self.b is not None else None
            if self.b is not None and bid is not None:
                if bid not in self.bn.a_to_b:
                    self.bn.pair(bid, nid)  # the designer moved it: base and new agree
                pair = _Pair(nid, self.b.by_id[bid], self.bn.a_to_b)
            else:
                pair = _Pair(nid, self._cel(cid), self.cn.a_to_b, base_is_campaign=True)
            self.plan.pairs[cid] = pair
            self.report.moved.append(
                f"{m.key_text(self._cel(cid))} -> rect {self._nel(nid).get('rect', '')}"
            )

    def _decide_rest(self) -> None:
        """Decide matched and new wires, campaign-only entities, then the wires left."""
        three = self.b is not None
        for nid in self.n.ids_of(m.WIRE):
            cid = self.cn.b_to_a.get(nid)
            bid = self.bn.b_to_a.get(nid) if three else None
            if cid is not None:
                self.plan.pairs[cid] = self._pair_for(cid, nid, bid, "Item")
            elif bid is not None:
                self.report.player_removed.append(m.key_text(self._nel(nid)))
            else:
                self.plan.imports.add(nid)
        candidates: list[int] = []
        for cid in self.c.ids_of(m.DESIGN, m.BOX):
            if cid in self.plan.pairs:
                continue
            el = self._cel(cid)
            label = m.key_text(el)
            if el.tag in MAP_TAGS:
                self.plan.dropped.add(cid)
                self.report.removed.append(f"{label} (not in the new design)")
            elif three and cid in self.bc.b_to_a:
                self.plan.dropped.add(cid)
                self.report.removed.append(f"{label} (in base, removed by the designer)")
            elif self.opts.drop_unmatched:
                self.plan.dropped.add(cid)
                self.report.unmatched_dropped.append(f"{label} (--drop-unmatched)")
            elif three:
                self.report.player_kept.append(f"{label} (not in base: added in the campaign)")
            elif m.is_attachable(el):
                self.report.player_kept.append(f"{label} (attachable)")
            else:
                candidates.append(cid)
        self._keep_referenced(candidates)
        self._decide_wires()

    def _new_end_survives(self, nid: int) -> bool:
        cid = self.cn.b_to_a.get(nid)
        return nid in self.plan.imports or (cid is not None and cid not in self.plan.dropped)

    def _decide_wires(self) -> None:
        """Decide new and campaign-only wires once every item is decided.

        A wire with no surviving end is dropped in every mode. Three-way follows
        the ownership table. Two-way drops a campaign wire missing from new when
        its surviving ends are all matched design items (the designer owns that
        wiring) and keeps it when an end is a kept campaign-only item.
        """
        three = self.b is not None
        for nid in self.n.ids_of(m.WIRE):
            ends = self.n.wire_ends.get(nid, [])
            if nid in self.plan.imports and not any(self._new_end_survives(i) for i, _ in ends):
                self.plan.imports.discard(nid)
                self.report.removed.append(
                    f"{m.key_text(self._nel(nid))} (new wire with no surviving end; not imported)"
                )
        for cid in self.c.ids_of(m.WIRE):
            if cid in self.plan.pairs:
                continue
            label = m.key_text(self._cel(cid))
            alive = [i for i, _ in self.c.wire_ends.get(cid, []) if i not in self.plan.dropped]
            drop: str | None = None
            if not alive:
                drop = "wire with no surviving end"
            elif three and cid in self.bc.b_to_a:
                drop = "in base, removed by the designer"
            elif self.opts.drop_unmatched:
                self.plan.dropped.add(cid)
                self.report.unmatched_dropped.append(f"{label} (--drop-unmatched)")
            elif three:
                self.report.player_kept.append(f"{label} (not in base: added in the campaign)")
            elif self.opts.keep_player_wires:
                self.report.player_kept.append(f"{label} (wire, --keep-player-wires)")
            elif any(i not in self.plan.pairs for i in alive):
                self.report.player_kept.append(f"{label} (wire to a player-placed item)")
            else:
                drop = "wire not in new design"
            if drop is not None:
                self.plan.dropped.add(cid)
                self.report.removed.append(f"{label} ({drop})")

    def _keep_referenced(self, candidates: list[int]) -> None:
        """Two-way: keep a candidate that an entity kept in the output references.

        A reference is `linked`, a ConnectionPanel link or a container's
        `contained`. This keeps items a machine spawns during play (linked from
        the machine) without naming any item. References from map structure
        (WayPoint `ladders`, `linkedto`, `gap`, map `linked`) don't count: new
        owns map structure and rewrites those references from its own.
        """
        referrers: dict[int, list[int]] = {}
        for eid in self.c.order:
            if self._cel(eid).tag in MAP_TAGS:
                continue
            for _, ref in subxml.iter_refs(self._cel(eid)):
                referrers.setdefault(ref, []).append(eid)
        pending = set(candidates)
        kept = set(self.c.order) - self.plan.dropped - pending
        changed = True
        while changed:
            changed = False
            for cid in [c for c in candidates if c in pending]:
                source = next((r for r in referrers.get(cid, []) if r in kept), None)
                if source is not None:
                    pending.discard(cid)
                    kept.add(cid)
                    changed = True
                    self.report.player_kept.append(
                        f"{m.key_text(self._cel(cid))} (referenced by "
                        f"{m.key_text(self._cel(source))})"
                    )
        for cid in candidates:
            if cid in pending:
                self.plan.dropped.add(cid)
                self.report.unmatched_dropped.append(
                    f"{m.key_text(self._cel(cid))} (not attachable, not a wire, not referenced)"
                )

    def _decide_boxes(self) -> None:
        """Keep or replace each circuit box unit by comparing layouts, not play state.

        Three-way compares the base unit with the new one (a box not in base
        counts as unchanged); two-way compares the campaign unit with the new
        one. Same layout: the campaign unit stays (IDs, memory) and each
        component item merges with its counterpart by `<Component>` id when
        every component on both sides has a unique one, else by Component order.
        Different layout: the unit is replaced from new.
        """
        boxes = [
            (cid, pair)
            for cid, pair in self.plan.pairs.items()
            if self.c.kind[cid] == m.BOX and self.n.kind.get(pair.new_id) == m.BOX
        ]
        for cid, pair in boxes:
            nid = pair.new_id
            new_layout = units.layout_signature(self.n, nid)
            bid: int | None = None
            if self.b is not None:
                bid = self.bn.b_to_a.get(nid, self.bc.b_to_a.get(cid))
                changed = bid is not None and units.layout_signature(self.b, bid) != new_layout
            else:
                changed = units.layout_signature(self.c, cid) != new_layout
            if changed:
                self.plan.replaced_boxes.add(cid)
                self.report.boxes_replaced.append(m.key_text(self._cel(cid)))
            else:
                self._pair_components(cid, nid, bid)
        for cid in self.c.ids_of(m.INTERNAL):
            box = self.c.box_of[cid]
            if box in self.plan.dropped or box in self.plan.replaced_boxes:
                self.plan.dropped.add(cid)
        for nid in self.n.ids_of(m.INTERNAL):
            box = self.n.box_of[nid]
            camp_box = self.cn.b_to_a.get(box)
            if box in self.plan.imports or camp_box in self.plan.replaced_boxes:
                self.plan.imports.add(nid)

    def _pair_components(self, cid: int, nid: int, bid: int | None) -> None:
        c_items = units.component_items(self.c, cid)
        n_items = units.component_items(self.n, nid)
        if len(c_items) != len(n_items):
            self.report.warnings.append(
                f"box {m.key_text(self._cel(cid))}: component count differs (campaign "
                f"{len(c_items)}, new {len(n_items)}); designer component settings not applied"
            )
            return
        b_items: list[int | None] = []
        if self.b is not None and bid is not None:
            b_items = units.component_items(self.b, bid)
            b_items = _by_component_id(self.b, bid, b_items, units.component_ids(self.n, nid))
        c_items = _by_component_id(self.c, cid, c_items, units.component_ids(self.n, nid))
        for i, (c_item, n_item) in enumerate(zip(c_items, n_items, strict=True)):
            if c_item is None or n_item is None:
                continue
            if self.b is None:
                pair = _Pair(n_item, self._cel(c_item), self.cn.a_to_b, base_is_campaign=True)
            elif len(b_items) == len(n_items) and b_items[i] is not None:
                b_item = b_items[i]
                assert b_item is not None
                pair = _Pair(n_item, self.b.by_id[b_item], self.bn.a_to_b)
            else:
                pair = _Pair(n_item, None, {})
            self.plan.pairs[c_item] = pair

    # ------------------------------------------------------------------ IDs
    def _assign_ids(self) -> None:
        for cid, pair in self.plan.pairs.items():
            self.id_map[pair.new_id] = cid
        for nid, cid in self.cn.b_to_a.items():
            if cid not in self.plan.dropped and nid not in self.plan.imports:
                self.id_map.setdefault(nid, cid)
        self._next = self.c.max_id() + 1
        for nid in self.n.order:
            if nid in self.plan.imports:
                self.id_map[nid] = self._next_id()

    def _next_id(self) -> int:
        value = self._next
        if value > subxml.MAX_ID:
            raise MergeError(f"out of entity IDs: the merged sub needs an ID above {subxml.MAX_ID}")
        self._next += 1
        return value

    # ---------------------------------------------------------------- build
    def _build(self) -> ET.Element:
        self.campaign_only_kept = {
            cid
            for cid in self.c.order
            if cid not in self.plan.dropped and cid not in self.plan.pairs
        }
        out = ET.Element(self.c.root.tag, dict(self.c.root.attrib))
        self.origin_c: dict[int, ET.Element] = {}
        self.origin_n: dict[int, ET.Element] = {}
        for child in self.c.root:
            if child.tag not in subxml.ENTITY_TAGS:
                out.append(copy.deepcopy(child))
                continue
            cid = subxml.entity_id(child)
            if cid in self.plan.dropped:
                continue
            pair = self.plan.pairs.get(cid)
            if cid in self.plan.replaced_boxes and pair is not None:
                el = self._replaced_box(cid, pair.new_id)
            else:
                el = copy.deepcopy(child)
                if pair is not None and pair.base is not None:
                    self._merge_entity(el, pair)
            self.origin_c[cid] = child
            if pair is not None:
                self.origin_n[cid] = self._nel(pair.new_id)
            out.append(el)
        for nid in self.n.order:
            if nid not in self.plan.imports:
                continue
            src = self._nel(nid)
            el = copy.deepcopy(src)
            new_id = self.id_map[nid]
            el.set("ID", str(new_id))
            subxml.map_refs(el, self._import_mapper(m.key_text(src)))
            self.origin_n[new_id] = src
            out.append(el)
            if self.n.kind[nid] not in (m.INTERNAL,):
                self.report.added.append(m.key_text(src))
        self._rebuild_wiring(out)
        self._drop_unlinked_wires(out)
        return out

    def _drop_unlinked_wires(self, out: ET.Element) -> None:
        """Remove design wires left with no link (a pin they used is gone).

        Otherwise the game would load them as loose wire items (cargo).
        """
        linked = {
            subxml.to_int(link.get("w"))
            for el in out
            for pin in subxml.pins(el)
            for link in pin.findall("link")
        }
        for el in list(out):
            if el.tag != "Item" or not m.is_wire_item(el):
                continue
            eid = subxml.entity_id(el)
            if eid in linked:
                continue
            camp_src = self.origin_c.get(eid)
            new_src = self.origin_n.get(eid)
            if camp_src is not None:
                kind = self.c.kind.get(eid)
            else:
                kind = self.n.kind.get(subxml.entity_id(new_src)) if new_src is not None else None
            if kind != m.WIRE:
                continue  # cargo wire, or a box's inner wire (box wires have no pin links)
            out.remove(el)
            label = m.key_text(el)
            if camp_src is None and label in self.report.added:
                self.report.added.remove(label)
            self.report.removed.append(f"{label} (wire lost all its links)")

    def _import_mapper(self, label: str) -> Callable[[int, str], int | None]:
        def mapper(ref: int, kind: str) -> int | None:
            if kind == "link":
                return ref  # links are rebuilt from scratch
            if ref in self.id_map:
                return self.id_map[ref]
            if self.n.is_cargo(ref):
                return None  # designer stock is never imported
            self.report.references_removed.append(f"{label}: {kind} -> new ID {ref}")
            return None

        return mapper

    def _replaced_box(self, cid: int, nid: int) -> ET.Element:
        camp = self._cel(cid)
        el = copy.deepcopy(self._nel(nid))
        el.set("ID", str(cid))
        for name in STATE_ATTRIBUTES:
            value = camp.get(name)
            if value is not None and name != "contained":
                el.set(name, value)
        for child in list(el):
            if is_state_child(child.tag):
                el.remove(child)
        for child in camp:
            if is_state_child(child.tag):
                el.append(copy.deepcopy(child))
        subxml.map_refs(el, self._import_mapper(m.key_text(camp)))
        return el

    # ------------------------------------------------------ attribute merge
    def _merge_entity(self, out: ET.Element, pair: _Pair) -> None:
        assert pair.base is not None
        new = self._nel(pair.new_id)
        label = m.key_text(out)
        self._merge_refs(out, pair.base, new, pair.base_to_new, label, pair.base_is_campaign)
        swapped = any(c.tag.lower() == "previousswapstate" for c in out)
        if swapped and out.get("identifier") != new.get("identifier"):
            # A purchased swap: the campaign item is another prefab than the design's,
            # so new's identifier and settings don't apply to it.
            return
        self._upgraded = _upgraded_attributes(out)
        self._merge_element(out, pair.base, new, label, "", out, pair.base_is_campaign)

    def _merge_element(
        self,
        out: ET.Element,
        base: ET.Element,
        new: ET.Element,
        label: str,
        path: str,
        entity: ET.Element,
        lenient: bool,
    ) -> None:
        names = list(out.attrib) + [k for k in new.attrib if k not in out.attrib]
        for name in names:
            if is_state_attribute(out.tag, name) or (out is entity and name == "ID"):
                continue
            if lenient and is_soft_state(out.tag, name):
                continue
            if name == "Tags":
                self._merge_tags(out, base, new, f"{label} {path}", lenient)
                continue
            if (("this" if out is entity else out.tag.lower()), name.lower()) in self._upgraded:
                continue
            if out is entity and subxml.is_ref_attribute(entity, name):
                continue
            b_val, n_val = base.get(name), new.get(name)
            if _same_value(name, b_val, n_val) or (lenient and n_val is None):
                continue
            old = out.get(name)
            if _same_value(name, old, n_val):
                continue
            if n_val is None:
                del out.attrib[name]
            else:
                out.set(name, n_val)
            self.report.attribute_changes.append(f"{label} {path}{name}: {old!r} -> {n_val!r}")
        self._merge_children(out, base, new, label, path, entity, lenient)

    def _merge_tags(
        self, out: ET.Element, base: ET.Element, new: ET.Element, label: str, lenient: bool
    ) -> None:
        """Merge `Tags` as a set, keeping the campaign's order and appending new tags.

        Two-way: the union. Three-way: the campaign's tags minus those base had and
        new dropped, plus those new added.
        """
        old = out.get("Tags")
        camp = _tag_list(old)
        new_tags = _tag_list(new.get("Tags"))
        if lenient:
            result = camp + [t for t in new_tags if t not in camp]
        else:
            base_tags = _tag_list(base.get("Tags"))
            removed = set(base_tags) - set(new_tags)
            result = [t for t in camp if t not in removed]
            result += [t for t in new_tags if t not in base_tags and t not in result]
        value = ",".join(result)
        if _same_value("Tags", old or "", value):
            return
        out.set("Tags", value)
        self.report.attribute_changes.append(f"{label}Tags: {old!r} -> {value!r}")

    def _merge_children(
        self,
        out: ET.Element,
        base: ET.Element,
        new: ET.Element,
        label: str,
        path: str,
        entity: ET.Element,
        lenient: bool,
    ) -> None:
        o_kids = _keyed_children(out)
        b_kids = _keyed_children(base)
        n_kids = _keyed_children(new)
        keys = list(o_kids) + [k for k in n_kids if k not in o_kids]
        for key in keys:
            o, b, n = o_kids.get(key), b_kids.get(key), n_kids.get(key)
            child_path = f"{path}{key[0]}[{key[1]}]/"
            if key[0] == "CircuitBox":
                if o is not None and b is not None and n is not None:
                    self._merge_box_labels(o, b, n, label, child_path, entity, lenient)
            elif o is not None and b is not None and n is not None:
                self._merge_element(o, b, n, label, child_path, entity, lenient)
            elif o is not None and b is not None and n is None and not lenient:
                out.remove(o)
                self.report.attribute_changes.append(f"{label} {child_path}: removed")
            elif o is None and b is None and n is not None:
                added = copy.deepcopy(n)
                for link in added.iter("link"):
                    link.set("w", "0")
                _insert_like(out, added, new, n)
                self._strip_new_refs(added)
                self.report.attribute_changes.append(f"{label} {child_path}: added")

    def _merge_box_labels(
        self,
        out: ET.Element,
        base: ET.Element,
        new: ET.Element,
        label: str,
        path: str,
        entity: ET.Element,
        lenient: bool,
    ) -> None:
        """Merge only the text `<Label>` notes of a kept box's CircuitBox element.

        Its components, wires and connection labels are the layout, which the
        unit comparison already found equal, so they stay as the campaign has them.
        """
        # Label counts may differ; extra labels on either side are left as they are.
        pairs = zip(out.findall("Label"), base.findall("Label"), new.findall("Label"), strict=False)
        for n, (o_label, b_label, n_label) in enumerate(pairs):
            self._merge_element(
                o_label, b_label, n_label, label, f"{path}Label[{n}]/", entity, lenient
            )

    def _strip_new_refs(self, el: ET.Element) -> None:
        for container in el.iter("ItemContainer"):
            slots = subxml.parse_contained(container.get("contained"))
            container.set(
                "contained",
                subxml.format_contained(
                    [[self.id_map[i] for i in s if i in self.id_map] for s in slots]
                ),
            )
        for pin in list(el.iter("input")) + list(el.iter("output")):
            for link in list(pin.findall("link")):
                pin.remove(link)

    def _merge_refs(
        self,
        out: ET.Element,
        base: ET.Element,
        new: ET.Element,
        base_to_new: Mapping[int, int],
        label: str,
        base_is_campaign: bool,
    ) -> None:
        def canon(ids: Iterable[int], mapping: Mapping[int, int] | None) -> Counter[object]:
            if mapping is None:
                return Counter(ids)
            return Counter(mapping.get(i, ("unmatched", i)) for i in ids)

        def translate(ids: Iterable[int], kind: str) -> list[int]:
            result: list[int] = []
            for i in ids:
                if i in self.id_map:
                    result.append(self.id_map[i])
                elif not self.n.is_cargo(i):
                    self.report.references_removed.append(f"{label}: {kind} -> new ID {i}")
            return result

        self._merge_linked(out, base, new, base_to_new, label, base_is_campaign, translate)
        if out.tag != "WayPoint":
            return
        b_to = subxml.linkedto_ids(base)
        n_to = subxml.linkedto_ids(new)
        if canon(b_to, base_to_new) != canon(n_to, None):
            subxml.set_linkedto_ids(out, translate(n_to, "linkedto"))
            self.report.attribute_changes.append(f"{label} linkedto: rewired")
        for name in ("ladders", "gap"):
            b_one = [i for i in [subxml.to_int(base.get(name))] if i > 0]
            n_one = [i for i in [subxml.to_int(new.get(name))] if i > 0]
            if canon(b_one, base_to_new) != canon(n_one, None):
                ids = translate(n_one, name)
                if ids:
                    out.set(name, str(ids[0]))
                elif name in out.attrib:
                    del out.attrib[name]
                self.report.attribute_changes.append(f"{label} {name}: rewired")

    def _merge_linked(
        self,
        out: ET.Element,
        base: ET.Element,
        new: ET.Element,
        base_to_new: Mapping[int, int],
        label: str,
        base_is_campaign: bool,
        translate: Callable[[Iterable[int], str], list[int]],
    ) -> None:
        """Merge `linked` as a set of links compared through the matching.

        Map structure (owned by new): new's links, plus links to kept campaign
        entities new has no counterpart for. Three-way: the campaign's links
        minus those the designer removed (in base, not in new), plus those the
        designer added. Two-way: the campaign's links plus new's, because a link
        missing from new may have been added in the campaign (players and mods
        link items) and nothing tells the two apart.
        """
        old = out.get("linked")
        c_ids = subxml.parse_id_list(old)
        n_ids = subxml.parse_id_list(new.get("linked"))
        c_canon = {self.cn.a_to_b.get(i, ("campaign", i)) for i in c_ids}
        if out.tag in MAP_TAGS:
            b_canon = Counter(
                base_to_new.get(i, ("base", i)) for i in subxml.parse_id_list(base.get("linked"))
            )
            if b_canon == Counter(n_ids):
                return
            ids = translate(n_ids, "linked") + [i for i in c_ids if i in self.campaign_only_kept]
        elif base_is_campaign:
            ids = c_ids + translate([n for n in n_ids if n not in c_canon], "linked")
        else:
            b_ids = subxml.parse_id_list(base.get("linked"))
            b_set = {base_to_new.get(i, ("base", i)) for i in b_ids}
            removed = b_set - set(n_ids)
            kept = [i for i in c_ids if self.cn.a_to_b.get(i, ("campaign", i)) not in removed]
            added = [n for n in n_ids if n not in b_set and n not in c_canon]
            ids = kept + translate(added, "linked")
        if ids:
            out.set("linked", ",".join(str(i) for i in ids))
        elif "linked" in out.attrib:
            del out.attrib["linked"]
        if out.get("linked") != old:
            self.report.attribute_changes.append(
                f"{label} linked: {old!r} -> {out.get('linked')!r}"
            )

    # --------------------------------------------------------------- wiring
    def _rebuild_wiring(self, out: ET.Element) -> None:
        out_ids = {subxml.entity_id(el) for el in out}
        campaign_ids = set(self.origin_c)
        imported_wires = {nid for nid in self.plan.imports if self.n.kind.get(nid) == m.WIRE}
        for el in out:
            eid = subxml.entity_id(el)
            camp_src = self.origin_c.get(eid)
            new_src = self.origin_n.get(eid)
            camp_pins = _pin_links(camp_src)
            new_pins = _pin_links(new_src)
            seen: set[str] = set()
            for pin in subxml.pins(el):
                name = pin.get("name", "")
                seen.add(name)
                for link in list(pin.findall("link")):
                    pin.remove(link)
                c_links = camp_pins.get(name, [])
                n_links = new_pins.get(name, [])
                kept = [(w, i) for w, i in c_links if w in campaign_ids and w in out_ids]
                added = [(self.id_map[w], i) for w, i in n_links if w in imported_wires]
                for w, i in kept + added:
                    link = ET.SubElement(pin, "link", {"w": str(w), "i": i})
                    link.tail = pin.text
                if len(kept) + len(added) > max(len(c_links), len(n_links)):
                    self.report.warnings.append(
                        f"{m.key_text(el)} pin {name}: {len(kept) + len(added)} links, more "
                        f"than campaign ({len(c_links)}) or new ({len(n_links)}); check the "
                        "pin's wire limit in game"
                    )
            for name, links in camp_pins.items():
                if name not in seen and any(w in out_ids for w, _ in links):
                    self.report.warnings.append(
                        f"{m.key_text(el)} lost pin {name}; its campaign wires are unlinked"
                    )

    # ------------------------------------------------------------- cleanups
    def _remove_dangling(self, out: ET.Element) -> None:
        out_ids = {subxml.entity_id(el) for el in out}
        for el in out:
            label = m.key_text(el)

            def mapper(ref: int, kind: str, label: str = label) -> int | None:
                if ref in out_ids:
                    return ref
                self.report.references_removed.append(f"{label}: {kind} -> ID {ref}")
                return None

            subxml.map_refs(el, mapper)

    def _merge_root(self, out: ET.Element) -> None:
        """Take new's root attributes, except the root state, and report the changes."""
        attrs = dict(self.n.root.attrib)
        for name in ROOT_STATE_ATTRIBUTES:
            if name in self.c.root.attrib:
                attrs[name] = self.c.root.attrib[name]
            else:
                attrs.pop(name, None)
        if "previewimage" not in self.c.root.attrib:
            attrs.pop("previewimage", None)
        if self.n.root.get("name") != self.c.root.get("name"):
            self.report.warnings.append(
                f"new design is named {self.n.root.get('name')!r}; kept the campaign's name "
                f"{self.c.root.get('name')!r} so the save still finds the sub"
            )
        camp = self.c.root.attrib
        for name in list(camp) + [k for k in attrs if k not in camp]:
            if name not in ROOT_STATE_ATTRIBUTES and camp.get(name) != attrs.get(name):
                self.report.attribute_changes.append(
                    f"Submarine {name}: {camp.get(name)!r} -> {attrs.get(name)!r}"
                )
        out.attrib.clear()
        out.attrib.update(attrs)


def _by_component_id(
    model: m.SubModel, box_id: int, items: list[int | None], new_ids: list[str] | None
) -> list[int | None]:
    """Reorder a box's component items to follow new's `<Component>` ids.

    Used when both boxes give every component a unique id and the ids are the
    same set; otherwise the items stay in Component order.

    Args:
        model: The sub holding the box.
        box_id: The box item's ID.
        items: Its component items in Component order (`units.component_items`).
        new_ids: New's component ids in Component order, or None.

    Returns:
        The items, one per new component.
    """
    own_ids = units.component_ids(model, box_id)
    if new_ids is None or own_ids is None or set(own_ids) != set(new_ids):
        return items
    by_id = dict(zip(own_ids, items, strict=True))
    return [by_id[i] for i in new_ids]


def _upgraded_attributes(entity: ET.Element) -> set[tuple[str, str]]:
    """Return (component tag, attribute) pairs an `<Upgrade>` child stores an original for.

    Upgrades keep each affected property's pre-upgrade value as
    `<Upgrade><Component><property value>`, with `This` for the entity itself (the
    layout Item.CreateSwappedItemElement reads); such properties are upgrade state,
    so they keep the campaign's value.
    Tags are lower-cased, as the game reads them.
    """
    result: set[tuple[str, str]] = set()
    for upgrade in entity:
        if upgrade.tag.lower() != "upgrade":
            continue
        for component in upgrade:
            for prop in component:
                result.add((component.tag.lower(), prop.tag.lower()))
    return result


def _tag_list(value: str | None) -> list[str]:
    result: list[str] = []
    for tag in (value or "").split(","):
        if tag and tag not in result:
            result.append(tag)
    return result


def _same_value(name: str, a: str | None, b: str | None) -> bool:
    if a is None or b is None:
        return a is b
    return units.attr_value(name, a) == units.attr_value(name, b)


def _keyed_children(el: ET.Element) -> dict[tuple[str, object], ET.Element]:
    """Key children by (tag, ordinal among same-tag siblings); pins by their name."""
    result: dict[tuple[str, object], ET.Element] = {}
    counts: Counter[str] = Counter()
    for child in el:
        if is_state_child(child.tag) or child.tag == "link":
            continue
        if el.tag == "ConnectionPanel" and child.tag in ("input", "output"):
            result[(child.tag, f"name={child.get('name', '')}")] = child
            continue
        result[(child.tag, counts[child.tag])] = child
        counts[child.tag] += 1
    return result


def _insert_like(out: ET.Element, added: ET.Element, new: ET.Element, n_child: ET.Element) -> None:
    """Insert `added` into `out` after the counterpart of its preceding sibling in new."""
    siblings = list(new)
    idx = siblings.index(n_child)
    out_kids = list(out)
    for prev in reversed(siblings[:idx]):
        same = [k for k in out_kids if k.tag == prev.tag]
        if same:
            out.insert(out_kids.index(same[-1]) + 1, added)
            return
    out.insert(0, added)


def _pin_links(el: ET.Element | None) -> dict[str, list[tuple[int, str]]]:
    result: dict[str, list[tuple[int, str]]] = {}
    if el is None:
        return result
    for pin in subxml.pins(el):
        links = [(subxml.to_int(link.get("w")), link.get("i", "0")) for link in pin.findall("link")]
        result.setdefault(pin.get("name", ""), []).extend(links)
    return result
