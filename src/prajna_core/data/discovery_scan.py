"""Named parameter sweeps over a single verified Development input."""

import json
import re
from itertools import product
from math import prod

from prajna_core.contracts.schema import canonical_json, digest

_MAX_VARIANTS = 10_000


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate --grid keys")
    return result


def _values(axis):
    if isinstance(axis, dict) and axis.keys() == {"start", "stop", "step"}:
        start, stop, step = (axis[k] for k in ("start", "stop", "step"))
        if (not all(type(v) is int for v in (start, stop, step)) or step <= 0 or stop < start
                or (stop - start) % step or (stop - start) // step >= _MAX_VARIANTS):
            raise ValueError("Use inclusive integer start/stop with a positive step, or an explicit list")
        axis = list(range(start, stop + 1, step))
    if not isinstance(axis, list) or not axis or len({canonical_json(v) for v in axis}) != len(axis):
        raise ValueError("Each scan axis needs a nonempty list of distinct values or an inclusive range")
    return axis


def preview_scan(package, grid, names, batch):
    """Validate all requested combinations without importing or editing the strategy."""
    dimensions = json.loads(grid, object_pairs_hook=_unique)
    if not isinstance(dimensions, dict) or not dimensions or not all(name.strip() for name in dimensions):
        raise ValueError("--grid needs a JSON object mapping parameter names to their values")
    axes = {name: _values(axis) for name, axis in dimensions.items()}
    count = prod(map(len, axes.values()))
    if count > _MAX_VARIANTS or len(batch) > 200:
        raise ValueError("Limit each scan to 10000 variants and the batch name to 200 characters")
    if names is not None and (
        len(names) != count or len(set(names)) != count
        or not all(re.fullmatch("[a-z0-9_-]+", name) for name in names)
    ):
        raise ValueError("--names needs one distinct lower-case nickname per combination")
    variants = []
    for index, values in enumerate(product(*axes.values())):
        overrides = dict(zip(axes, values, strict=True))
        params = package.normalized_parameters(overrides)
        slug = "_".join(f"{key}_{value}" for key, value in overrides.items())
        label = re.sub("[^a-z0-9_-]", "_", slug.lower())[:60]
        variants.append({
            "parameters": params, "research_run": f"{batch}_{index + 1:05d}",
            "variant": names[index] if names else f"{label}_{digest(params)[:10]}",
        })
    return {"status": "planned", "count": count, "axes": list(axes), "variants": variants}
