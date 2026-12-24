"""Reserved named operator metadata and authority verification, no Data opener."""

from contextlib import closing

from prajna_core.contracts.schema import sha256_text

from .named_grant_identity import (
    NamedValidationAuthority,
    check_record_for_routing,
    named_validation_profile,
)
from .observed_store_io import (
    observed_store_path,
    open_observed_store_connection,
    read_frozen_bundle,
)


def reserved_named_binding(roots, authority):
    """Return reserved operator metadata only; Data must check actual source custody."""
    if type(authority) is not NamedValidationAuthority:
        raise ValueError("Expected a reserved named Validation authority")
    identity = sha256_text(authority.candidate_digest, "named Validation candidate")
    path = observed_store_path(roots.data, read_only=True)
    with closing(open_observed_store_connection(path, read_only=True)) as db, db:
        db.execute("BEGIN")
        bundle = read_frozen_bundle(db, identity)
        record = check_record_for_routing(db, roots, authority, bundle, reserved=True)
    ref = bundle["named_reference"]
    mode, _, _ = named_validation_profile(bundle)
    count = bundle["candidate"]["execution_rules"]["warmup_sessions"]
    prior = ref["warmup"] + ref["development"]
    return {
        "reference": ref, "warmup": prior[-count:] if count else [], "validation": ref["validation"],
        "candidate_digest": identity, "authorization_id": authority.authorization_id,
        "operator": record["approved_by"], "mode": mode, "data_kind": ref["data_kind"],
    }

