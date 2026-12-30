"""Data preparation and read-only resolution through a live named ETF view."""

from functools import partial

from prajna_core.data.etf_income_sources import collect_fixture_income, fixture_income_revision
from prajna_core.data.etf_income_store import IncomeScopeError
from prajna_core.data.etf_prepared_income import prepare_assets, resolve


def _source(view):
    source = view.income_scope()
    kind, recipe = source["data_kind"], source["fixture_recipe"]
    try:
        revision = fixture_income_revision(recipe) if kind == "synthetic" else None
    except ValueError as exc:
        raise IncomeScopeError("The selected fixture has no explicit synthetic income companion") from exc
    return source, revision


def prepare_named(roots, name, *, score_start=None, score_end=None):
    """Ingestion alone prepares immutable income. No strategy or real transport."""
    from prajna_core.data.etf_personal_dataset import open_personal_discovery

    if (score_start is None) != (score_end is None):
        raise IncomeScopeError("Supply both scoring bounds or neither")
    with open_personal_discovery(roots, name) as view:
        if score_start is not None:
            view = view.for_scoring(score_start, score_end)
        source, revision = _source(view)
        recipe, kind = source["fixture_recipe"], source["data_kind"]
        collect = partial(collect_fixture_income, recipe=recipe)
        evidence = prepare_assets(roots, source["source_version_id"], source["symbols"], source["days"],
                                  kind, collect, view.checkpoint, source_revision=revision)
        meta = view.metadata
        view.checkpoint()
        return {"scope": "named_etf_private_distribution_preparation",
                "status": "ready" if evidence["complete"] else "partial",
                "prepared_version": evidence["version"], "data_kind": kind,
                "warmup_sessions": len(meta["warmup"]), "scoring_sessions": len(meta["dev_calendar"]),
                "score_start": meta["dev_calendar"][0], "score_end": meta["dev_calendar"][-1],
                "assets_prepared": evidence["assets_prepared"], "assets_reused": evidence["assets_reused"],
                "coverage": evidence["coverage"], "missing_event_sessions": evidence["missing_event_sessions"],
                "tier": "personal_research_only", "formal_validation_eligible": False, "shadow_eligible": False}


def resolve_named(roots, view, symbols, days, kind):
    """Disclosure facts only: no acquisition, normalization or write fallback."""
    source, revision = _source(view)
    if (sorted(symbols) != sorted(source["symbols"]) or list(days) != source["days"]
            or kind != source["data_kind"]):
        raise IncomeScopeError("Prepared ETF income selection differs from the verified Development view")
    evidence = resolve(roots, source["source_version_id"], symbols, days, kind,
                       source_revision=revision, checkpoint=view.checkpoint)
    if not evidence["complete"] or not evidence["version"]:
        affected = set(evidence["uncovered_symbols"]) | {r["symbol"] for r in evidence["missing_event_sessions"]}
        labels = ", ".join(sorted(affected.intersection(symbols))) or "basket"
        raise IncomeScopeError(f"Incomplete prepared research income for {labels}, {days[0]} to {days[-1]}; "
                               "prepare the matching evidence in PrajnaData before continuing")
    return evidence
