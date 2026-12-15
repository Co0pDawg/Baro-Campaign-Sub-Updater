"""The plain-text merge report."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field


@dataclass
class Report:
    """Everything the merge did and why, for the user to review."""

    mode: str = "two-way"
    base_note: str = ""
    base_notes: list[str] = field(default_factory=list)  # candidates skipped or ignored
    up_to_date: bool = False
    auto_base: bool = False  # the base was chosen automatically: end with a hint
    inputs: dict[str, Counter[str]] = field(default_factory=dict)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    moved: list[str] = field(default_factory=list)
    attribute_changes: list[str] = field(default_factory=list)
    boxes_replaced: list[str] = field(default_factory=list)
    player_removed: list[str] = field(default_factory=list)
    player_kept: list[str] = field(default_factory=list)
    unmatched_dropped: list[str] = field(default_factory=list)
    leftovers: Counter[str] = field(default_factory=Counter)
    crates: int = 0
    stock_skipped: Counter[str] = field(default_factory=Counter)
    references_removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def design_change_count(self) -> int:
        """Return how many design changes the merge made.

        Counts everything added, removed (wires included), moved, changed or
        replaced, the campaign items dropped and the leftover crates created.
        """
        lists = (
            self.added,
            self.removed,
            self.moved,
            self.attribute_changes,
            self.boxes_replaced,
            self.unmatched_dropped,
        )
        return sum(len(items) for items in lists) + self.crates

    def render(self) -> str:
        """Return the report as plain text."""
        lines: list[str] = [f"Sub update report ({self.mode} merge)"]
        if self.base_note:
            lines.append(f"Base: {self.base_note}")
        lines.extend(self.base_notes)
        if self.up_to_date:
            lines.append("Status: already up to date with this design (base equals new)")
        lines.append("")
        lines.append("Input counts:")
        for name, counts in self.inputs.items():
            parts = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
            lines.append(f"  {name}: {parts}")
        _section(lines, "Design changes applied: added", self.added)
        _section(lines, "Design changes applied: removed", self.removed)
        _section(lines, "Design changes applied: moved", self.moved)
        _section(lines, "Design changes applied: attribute changes", self.attribute_changes)
        _section(lines, "Design changes applied: circuit boxes replaced", self.boxes_replaced)
        _section(lines, "Player changes respected: removed by the player", self.player_removed)
        _section(
            lines, "Player changes respected: campaign items kept (reason given)", self.player_kept
        )
        _section(
            lines, "Campaign design items not in the new design (dropped)", self.unmatched_dropped
        )
        _counter(lines, f"Leftovers ({self.crates} crate(s) at the cargo spawn)", self.leftovers)
        _counter(lines, "Designer stock skipped (not imported)", self.stock_skipped)
        _section(lines, "References removed", self.references_removed)
        _section(lines, "Warnings", self.warnings)
        if self.auto_base:
            lines.append("")
            lines.append(
                "The base was chosen automatically. To ignore it, run again with --base none"
            )
        return "\n".join(lines) + "\n"


def _section(lines: list[str], title: str, items: list[str]) -> None:
    lines.append("")
    lines.append(f"{title}: {len(items)}")
    lines.extend(f"  {item}" for item in items)


def _counter(lines: list[str], title: str, counts: Counter[str]) -> None:
    lines.append("")
    lines.append(f"{title}: {sum(counts.values())}")
    lines.extend(f"  {name} x{n}" for name, n in sorted(counts.items()))
