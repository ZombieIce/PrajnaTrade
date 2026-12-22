"""Resolve one inherited member layout within a live, already-verified subset view."""

from prajna_core.contracts.schema import sha256_text
from prajna_core.data.etf_members import layout
from prajna_core.data.market_versions import market_lake, read_pack_receipt
from prajna_core.data.native_cycle_guard import PERSONAL_DATASET_CYCLE, shared_native_cycle_records


def subset_member_indexes(data, *, parents, interval, symbols, workspace_ref, warmup, development, validation, checkpoint,
                          prefer_frozen=False, with_layout=False):
    """Return selected immutable index IDs, never a wider selection or new read authority."""
    checkpoint()
    if len(parents) != 1:
        return None  # A general date view is not a single-parent frozen subset.
    parent_id, = parents
    # _load_source verified the child's derived receipt from this exact parent;
    # retain the frozen-parent, interval and membership restrictions of #438.
    parent = read_pack_receipt(data, parent_id)
    parent_plan = parent["plan"]
    wanted, parent_symbols = set(symbols), set(parent_plan["etf_symbols"])
    if not wanted < parent_symbols or interval != parent_plan["interval"]:
        return None
    records = shared_native_cycle_records(market_lake(data), before_read=checkpoint)
    matching = [r for r in records if r.get("scope") == PERSONAL_DATASET_CYCLE and r["version_id"] == parent_id]
    if len(matching) != 1:
        raise ValueError("Cannot verify the exact frozen parent of the named ETF subset")
    frozen, = matching
    if (frozen["workspace_ref"] != workspace_ref or warmup != frozen["warmup"]
            or development != frozen["development"] or validation != frozen["validation"]
            or "date_view" in parent_plan):
        raise ValueError("ETF subset does not match its original frozen parent")
    checkpoint()
    pins = None
    if prefer_frozen:
        from prajna_core.data.etf_frozen_layout import frozen_layout

        pins = frozen_layout(data, frozen)
    kind = "frozen_columns" if pins is not None else "member_file"
    if pins is None and "member_indexes" in parent:
        pins = parent["member_indexes"]
    elif pins is None:
        pins = layout(data, parent_id)
        if pins is None:
            return None  # Verified legacy parent has no derived member layout.
    if not isinstance(pins, dict) or not wanted <= pins.keys():
        raise ValueError("Incomplete frozen ETF parent member indexes")
    selected = {symbol: sha256_text(pins[symbol], "frozen ETF member index") for symbol in sorted(wanted)}
    return (selected, kind) if with_layout else selected
