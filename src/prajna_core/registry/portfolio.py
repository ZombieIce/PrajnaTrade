"""Materialize an editable, isolated strategy; never import the user's decision code."""

import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from prajna_core.contracts import TargetAllocationIntent
from prajna_core.contracts.schema import canonical_json

from .defaults import CASH_SETTINGS, package_defaults
from .define import define_manifest
from .packages import package_from_sources, scan_packages, strategies_root
from .portfolio_example import group_targets

PORTFOLIO_DEFAULTS = {"initial_cash": 1_000_000, "transaction_cost_bps": 1, "slippage_bps": 2}


def portfolio_options(root, package, request=None):
    """Use the existing precedence rules without changing historical 5/5 bp defaults."""
    if request is not None and (not isinstance(request, dict) or request.keys() - set(CASH_SETTINGS)):
        raise ValueError("Only initial_cash, transaction_cost_bps and slippage_bps are configurable")
    values, origins = package_defaults(root, package, request or {})
    return {k: v if origins[k] == "platform" else values[k] for k, v in PORTFOLIO_DEFAULTS.items()}


def preview_portfolio_package(name, symbols, *, template="permanent", parameters=None):
    """Build a complete in-memory package without touching a research directory."""
    symbols = tuple(symbols)
    if not symbols or len(set(symbols)) != len(symbols) or not all(
        isinstance(s, str) and re.fullmatch(r"[0-9]{6}", s) for s in symbols
    ):
        raise ValueError("Use distinct six-digit ETF codes, not CASH or exchange prefixes")
    manifest = define_manifest(symbols, "1d", strategy_id=name, date_axis="authority").to_json()
    params = {"template": template, "frequency": "band" if template == "permanent" else "monthly"}
    schema = {
        "template": {"const": template},
        "frequency": {"enum": ["hold", "monthly", "quarterly", "band"]},
    }
    risk = template in ("erc", "inverse_volatility")
    if template in ("permanent", "fixed"):
        members = (*symbols, "CASH") if template == "permanent" else symbols
        params["weights"] = dict.fromkeys(members, 1 / len(members))
        schema["weights"] = {"type": "object", "additionalProperties": {"type": "number"}}
    elif risk or template == "all_weather":
        params["cash_weight"] = 0.0
        schema["cash_weight"] = {"type": "number", "minimum": 0, "exclusiveMaximum": 1}
        if risk:
            params["window"] = 60
            schema["window"] = {"type": "integer", "minimum": 2}
            schema["frequency"]["enum"].remove("band")
        else:
            schema["groups"] = {
                "type": "array", "minItems": 1, "items": {
                    "type": "object", "required": ["members", "budget"], "additionalProperties": False,
                    "properties": {
                        "members": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                        "budget": {"type": "number", "exclusiveMinimum": 0, "maximum": 1},
                        "within": {"type": "array", "minItems": 1,
                                   "items": {"type": "number", "minimum": 0, "maximum": 1}},
                    },
                },
            }
    else:
        raise ValueError("Unknown portfolio template")
    if not risk:
        params["band"] = 0.1
        schema["band"] = {"type": "number", "exclusiveMinimum": 0, "maximum": 1}
    if parameters is not None and not isinstance(parameters, dict):
        raise ValueError("Expected a portfolio parameter object")
    params.update(parameters or {})
    if risk:
        manifest.update(warmup_sessions=params["window"], history_requirements={"bars": params["window"]})
    manifest.update(
        parameter_schema={"type": "object", "properties": schema, "required": list(schema),
                          "additionalProperties": False},
        schedule_policy={"signal_note_key": "note"},
    )
    sources = {
        "manifest.yaml": yaml.safe_dump(manifest, sort_keys=False).encode(),
        "strategy/decision.py": Path(__file__).with_name("portfolio_example.py").read_bytes(),
        "config/parameters.json": canonical_json(params).encode(),
    }
    if risk:
        sources["requirements.txt"] = b"numpy>=2.0\nscipy>=1.14\n"
    package = package_from_sources(sources)
    validate_allocation(symbols, package.normalized_parameters())
    return package


def validate_allocation(symbols, params):
    if params.get("template") == "all_weather":
        weights = group_targets(symbols, params["groups"], params["cash_weight"])
    elif params.get("template") in ("permanent", "fixed"):
        weights = params["weights"]
    else:
        return
    if TargetAllocationIntent(weights=weights).assets - set(symbols):
        raise ValueError("Weights include assets outside the declared ETFs")


def create_portfolio_package(root, name, symbols, *, template="permanent", parameters=None):
    """Publish only a complete, validated package. Never replace an existing strategy."""
    package = preview_portfolio_package(name, symbols, template=template, parameters=parameters)
    root = strategies_root(root)
    destination = root / name
    if (destination.exists() or destination.is_symlink()
            or any(other.manifest.strategy_id == name for other in scan_packages(root))):
        raise ValueError(f"Strategy Package already exists: {name}")
    with TemporaryDirectory(prefix=".prajna-portfolio-", dir=root) as temporary:
        staged = Path(temporary) / name
        for entry, content in package.sources.items():
            path = staged / entry
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        shutil.copytree(staged, destination)
    return package
