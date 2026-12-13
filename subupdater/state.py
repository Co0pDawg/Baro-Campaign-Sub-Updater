"""Campaign state the merge always keeps from the campaign copy.

Derived from comparing a designer copy of a sub with a campaign copy of the same
sub, attribute by attribute (research notes, Q7): these values change while the
sub is played (damage, upgrades, water, power, switches, swaps), so a design
update must never overwrite them.

`ItemLabel` `Text` is deliberately absent: it follows the general rule (keep the
campaign's text unless the designer changed the label between base and new).
"""

STATE_ATTRIBUTES = frozenset(
    {
        "conditionpercentage",
        "HealthMultiplier",
        "MaxRepairConditionMultiplier",
        "MaxHealth",
        "CrushDepth",
        "water",
        "Oxygen",
        "contained",
        "Charge",
        "IsOn",
        "IsActive",
        "Voltage",
        "CurrPowerConsumption",
        "IsOpen",
        "FlowPercentage",
        "State",
        "Fertilizer",
        "QualityLevel",
        "TeamID",
        "WasDocked",
        "GeneratorId",
        "GuiFrameOffset",
        "OrderedToBeIgnored",
        "AllowSwapping",
        # Reactor runtime state.
        "FeedingRate",
        "ContainmentRate",
        "TargetFissionRate",
        "TargetTurbineOutput",
        "PowerOn",
        "AutoTemp",
        "AvailableFuel",
        "Load",
        "Temperature",
        "FissionRate",
        "TurbineOutput",
        # Root and swap state.
        "lowfuel",
        "checkval",
        "pendingswap",
        "availableswaps",
        "purchasednewswap",
    }
)

# Component attributes that change during play, as (component tag, attribute).
# Derived from circuit box components whose box layout matches, paired by
# `<Component>` order: campaign copy vs designer copy of the same sub, and an
# earlier campaign save vs the design it started on. Signals written to a
# component's set_output / set_false_output inputs overwrite these values, and
# memory and demultiplexer components store what they received.
STATE_COMPONENT_ATTRIBUTES = frozenset(
    {
        ("MemoryComponent", "Value"),  # stored signal (campaign 1, design 0)
        ("SignalCheckComponent", "Output"),  # chosen output follows the last input signal
        ("SignalCheckComponent", "FalseOutput"),  # chosen output follows the last input signal
        ("GreaterComponent", "FalseOutput"),  # chosen output follows the last input signal
        ("OrComponent", "FalseOutput"),  # chosen output follows the last input signal
        ("DemultiplexerComponent", "SelectedConnection"),  # selected by signal (4 vs 0)
    }
)

# Child elements of items and structures that are campaign state (compared
# case-insensitively: the game reads child names lower-cased).
STATE_CHILDREN = frozenset({"upgrade", "itemstats", "previousswapstate"})

# Root `<Submarine>` attributes kept from the campaign. `checkval` and `lowfuel`
# are rewritten on every save; `initialsuppliesspawned` records that the
# campaign already received its starting supplies; `name` must stay equal to
# the save entry name or the game drops the sub (SaveUtil.LoadOwnedSubmarines).
ROOT_STATE_ATTRIBUTES = ("checkval", "lowfuel", "initialsuppliesspawned", "name")


def is_state_child(tag: str) -> bool:
    """Return True when a child element tag is campaign state."""
    return tag.lower() in STATE_CHILDREN


def is_state_attribute(tag: str, name: str) -> bool:
    """Return True when attribute `name` on an element with `tag` is campaign state."""
    return name in STATE_ATTRIBUTES or (tag, name) in STATE_COMPONENT_ATTRIBUTES
