"""Opt-in acceptance test on a real save, skipped unless SUBUPDATER_ACCEPT_DIR is set.

The folder holds `campaign.save`, `base.sub` (the design the campaign started
on), `new.sub` (the latest design) and `expected.sub` (a later copy of the same
campaign with the design changes applied by hand). Nothing from it is committed.
"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import redirect_stdout
from pathlib import Path

from subupdater import cli, container, subxml
from subupdater import model as m
from subupdater.match import match
from subupdater.state import is_soft_state, is_state_attribute, is_state_child

ACCEPT_DIR = os.environ.get("SUBUPDATER_ACCEPT_DIR")


def _design_attrs(el: ET.Element, soft: set[str] | None = None) -> dict[str, str]:
    """Return an element subtree's design attributes as path -> value.

    Soft state is left out, unless `soft` is given: then it is included and its
    paths are added to `soft`.
    """
    result: dict[str, str] = {}

    def walk(node: ET.Element, path: str) -> None:
        counts: Counter[str] = Counter()
        for name, value in node.attrib.items():
            if (
                is_state_attribute(node.tag, name)
                or name == "ID"
                or subxml.is_ref_attribute(el, name)
            ):
                continue
            if is_soft_state(node.tag, name):
                if soft is None:
                    continue
                soft.add(f"{path}@{name}")
            if name in ("Tags", "items"):
                value = ",".join(sorted(value.split(",")))
            result[f"{path}@{name}"] = value
        for child in node:
            if is_state_child(child.tag) or child.tag == "link":
                continue
            walk(child, f"{path}/{child.tag}[{counts[child.tag]}]")
            counts[child.tag] += 1

    walk(el, el.tag)
    return result


def compare_design(result: ET.Element, expected: ET.Element) -> dict[str, Counter[str]]:
    """Compare the design entities of two subs by key and design attributes.

    Args:
        result: The merged sub.
        expected: The hand-updated sub.

    Returns:
        Category -> Counter of differences.
    """
    res = m.SubModel.build(result)
    exp = m.SubModel.build(expected)
    pairs = match(res, exp)
    diffs: dict[str, Counter[str]] = {
        "only in result": Counter(),
        "only in expected": Counter(),
        "attribute differs": Counter(),
    }
    for eid in res.order:
        if res.is_design(eid) and eid not in pairs.a_to_b:
            el = res.by_id[eid]
            diffs["only in result"][f"{res.kind[eid]} {el.get('identifier', el.tag)}"] += 1
    for eid in exp.order:
        if exp.is_design(eid) and eid not in pairs.b_to_a:
            el = exp.by_id[eid]
            diffs["only in expected"][f"{exp.kind[eid]} {el.get('identifier', el.tag)}"] += 1
    for a_id, b_id in pairs.a_to_b.items():
        a_ids = subxml.parse_id_list(res.by_id[a_id].get("linked"))
        a_links = Counter(pairs.a_to_b.get(i, -i) for i in a_ids)
        b_links = Counter(subxml.parse_id_list(exp.by_id[b_id].get("linked")))
        if a_links != b_links:
            diffs["attribute differs"][f"{res.by_id[a_id].tag} linked"] += 1
        a_attrs = _design_attrs(res.by_id[a_id])
        b_attrs = _design_attrs(exp.by_id[b_id])
        for key in set(a_attrs) | set(b_attrs):
            if a_attrs.get(key) != b_attrs.get(key):
                path = key.split("/", 1)[-1] if "/" in key else key
                diffs["attribute differs"][f"{res.by_id[a_id].tag} {_strip_ordinals(path)}"] += 1
    return diffs


def missed_designer_changes(
    result: ET.Element, base: ET.Element, new: ET.Element
) -> tuple[Counter[str], Counter[str]]:
    """Count designer changes (base -> new) that the result does not carry.

    Args:
        result: The merged sub.
        base: The design the campaign started on.
        new: The new design.

    Returns:
        "tag attribute path" -> count, for matched entities whose design
        attribute differs between base and new but not as new has it in the
        result: other attributes, then soft state.
    """
    res, bas, nw = m.SubModel.build(result), m.SubModel.build(base), m.SubModel.build(new)
    bn = match(bas, nw)
    rn = match(res, nw)
    missed: Counter[str] = Counter()
    missed_soft: Counter[str] = Counter()
    for b_id, n_id in bn.a_to_b.items():
        r_id = rn.b_to_a.get(n_id)
        if r_id is None:
            continue
        soft: set[str] = set()
        b_attrs = _design_attrs(bas.by_id[b_id], soft)
        n_attrs = _design_attrs(nw.by_id[n_id], soft)
        r_attrs = _design_attrs(res.by_id[r_id], soft)
        for key in set(b_attrs) | set(n_attrs):
            if b_attrs.get(key) != n_attrs.get(key) and r_attrs.get(key) != n_attrs.get(key):
                name = f"{nw.by_id[n_id].tag} {_strip_ordinals(key.split('/', 1)[-1])}"
                (missed_soft if key in soft else missed)[name] += 1
    return missed, missed_soft


def _strip_ordinals(path: str) -> str:
    out = []
    for part in path.split("/"):
        out.append(part.split("[", 1)[0] + (part[part.index("]") + 1 :] if "]" in part else ""))
    return "/".join(out)


@unittest.skipUnless(ACCEPT_DIR, "set SUBUPDATER_ACCEPT_DIR to run the acceptance test")
class TestAcceptance(unittest.TestCase):
    """Run `update` on a real save and compare with the hand-updated copy."""

    def _run(self, base_args: list[str], snapshot: bool = False) -> tuple[ET.Element, ET.Element]:
        folder = Path(str(ACCEPT_DIR))
        new_root = subxml.load_sub_file(folder / "new.sub")
        entry_name = f"{new_root.get('name', '')}.sub"
        save_entries = container.read_save((folder / "campaign.save").read_bytes())
        campaign_entry = next(e for e in save_entries if e.name == entry_name)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "merged.save"
            buf = io.StringIO()
            if snapshot:
                for n, name in enumerate(("base.sub", "new.sub")):
                    mod = Path(tmp) / "WorkshopMods" / "Installed" / str(n)
                    mod.mkdir(parents=True)
                    (mod / entry_name).write_bytes((folder / name).read_bytes())
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(["snapshot", "--data-dir", tmp]), 0)
            with redirect_stdout(buf):
                code = cli.main(
                    [
                        "update",
                        str(folder / "campaign.save"),
                        "--new",
                        str(folder / "new.sub"),
                        "--sub",
                        entry_name,
                        "--out",
                        str(out),
                        "--data-dir",
                        tmp,
                        *base_args,
                    ]
                )
            self.assertEqual(code, 0, buf.getvalue()[-2000:])
            self.report = buf.getvalue()
            merged = container.read_save(out.read_bytes())
        merged_entry = next(e for e in merged if e.name == entry_name)
        return subxml.parse_sub(campaign_entry.data), subxml.parse_sub(merged_entry.data)

    def _check(self, label: str, base_args: list[str], snapshot: bool = False) -> None:
        folder = Path(str(ACCEPT_DIR))
        campaign, result = self._run(base_args, snapshot)
        expected = subxml.load_sub_file(folder / "expected.sub")
        diffs = compare_design(result, expected)
        print(f"\n=== {label}: design differences, result vs expected ===")
        for category, counts in diffs.items():
            print(f"{category}: {sum(counts.values())}")
            for name, n in counts.most_common():
                print(f"    {name} x{n}")
        missed, missed_soft = missed_designer_changes(
            result,
            subxml.load_sub_file(folder / "base.sub"),
            subxml.load_sub_file(folder / "new.sub"),
        )
        print(f"designer setting changes (base -> new) not in the result: {sum(missed.values())}")
        for name, n in missed.most_common():
            print(f"    {name} x{n}")
        print(f"soft-state designer changes not in the result: {sum(missed_soft.values())}")
        for name, n in missed_soft.most_common():
            print(f"    {name} x{n}")
        # Soft state may keep the campaign's value (two-way); every other designer change applies.
        self.assertEqual(missed, Counter(), f"{label}: designer changes missed")
        camp_model = m.SubModel.build(campaign)
        camp_cargo = camp_model.cargo_identifiers()
        res_model = m.SubModel.build(result)
        crates = frozenset(
            eid
            for eid in res_model.order
            if eid > camp_model.max_id()
            and res_model.by_id[eid].get("identifier") == "metalcrate"
            and res_model.is_cargo(eid)
        )
        self.assertEqual(camp_cargo, res_model.cargo_identifiers(exclude=crates))

    def test_three_way(self) -> None:
        """Three-way merge with the real base."""
        self._check("three-way", ["--base", str(Path(str(ACCEPT_DIR)) / "base.sub")])

    def test_automatic_base_from_snapshots(self) -> None:
        """With base and new both snapshotted, the base is picked automatically."""
        self._check("automatic base", [], snapshot=True)
        self.assertIn("three-way merge", self.report)
        line = next(x for x in self.report.splitlines() if x.startswith("Base:"))
        print(line.replace(str(Path(tempfile.gettempdir())), "<tmp>"))
        self.assertIn("snapshots", line)
        self.assertNotIn("already up to date", self.report)

    def test_two_way(self) -> None:
        """Two-way merge (no base), the main path for most players."""
        self._check("two-way", ["--base", "none"])


if __name__ == "__main__":
    unittest.main()
