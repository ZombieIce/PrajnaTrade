"""Low-level immutable grant checks shared by named operator and store transactions."""
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.workspace.roots import read_workspace_state
from prajna_core.workspace.setup import owner_workspace_reference


def expiry(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("Authorization expiry requires a timezone")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class NamedValidationAuthority:
    candidate_digest: str
    authorization_id: str


def named_validation_profile(bundle):
    """Select the immutable named mode; real is personal research only."""
    candidate = bundle["candidate"]
    runtime, rules = candidate["runtime_identity"], candidate["execution_rules"]
    mode, kind = rules.get("validation_mode"), runtime.get("data_kind")
    if runtime.get("engine") != "prajna-named-etf-validation-v1":
        raise ValueError("Expected a named ETF Validation candidate")
    if mode == "ordinary" and kind == "synthetic":
        return mode, kind, "synthetic_validation_rehearsal"
    if (mode == "personal_validation" and kind in ("synthetic", "real")
            and runtime.get("historical_runtime_status") == "unknown"
            and runtime.get("execution_provenance") == "current_managed_installation_only"
            and "runtime_sha256" not in runtime):
        return mode, kind, "personal_historical_validation"
    raise ValueError("Unsupported named Validation profile; real strict authorization remains disabled")


def needs_source_lineage(bundle, current_owner):
    """Only a personal assessment may refer to the exact verified original owner."""
    mode, _, _ = named_validation_profile(bundle)
    if bundle["named_reference"]["owner"] == current_owner:
        return False
    if mode != "personal_validation":
        raise ValueError("Named Validation authorization no longer covers these inputs")
    return True


def check_operator_source(roots, bundle, current_owner):
    """Current operator and runtime stay same-generation; origin needs actual Data proof."""
    runtime = bundle["candidate"]["runtime_identity"]
    if runtime["workspace_ref"] != current_owner:
        raise ValueError("Named Validation candidate differs from the current workspace runtime")
    if needs_source_lineage(bundle, current_owner):
        from prajna_core.data.etf_personal_dataset import require_active_personal_validation_reference

        if read_workspace_state(roots.root)["revision"] != runtime["revision"]:
            raise ValueError("Named Validation candidate runtime revision differs")
        require_active_personal_validation_reference(roots, bundle["named_reference"])


def check_record(db, roots, authority, bundle, *, reserved):
    """Read the grant under the caller's actual reservation transaction."""
    identity = sha256_text(authority.candidate_digest, "named Validation candidate")
    row = db.execute("SELECT candidate_digest,fingerprint,payload FROM named_authorizations WHERE authorization_id=?",
                     (authority.authorization_id,)).fetchone()
    revoked = db.execute("SELECT 1 FROM named_revocations WHERE authorization_id=?", (authority.authorization_id,)).fetchone()
    use = db.execute("SELECT candidate_digest FROM uses WHERE authorization_id=?", (authority.authorization_id,)).fetchone()
    completed = db.execute("SELECT 1 FROM reports WHERE authorization_id=?", (authority.authorization_id,)).fetchone()
    if row is None or revoked or row[0] != identity or (reserved and (use != (identity,) or completed)):
        raise ValueError("Named Validation authorization missing, revoked, or not reserved for this candidate")
    record = json.loads(row[2])
    mode, kind, purpose = named_validation_profile(bundle)
    current_owner = owner_workspace_reference(roots)
    if (digest(record) != row[1] or record["candidate_digest"] != identity
            or record["authorization_id"] != authority.authorization_id
            or record["owner"] != current_owner or record["operator_uid"] != os.geteuid()
            or bundle["candidate"]["runtime_identity"]["workspace_ref"] != current_owner
            or record["data_kind"] != kind or record["purpose"] != purpose
            or (mode == "personal_validation" and record.get("validation_mode") != mode)
            or (mode == "ordinary" and "validation_mode" in record)
            or bundle["named_reference"]["data_kind"] != kind
            or digest(bundle["named_reference"]) != record["reference_digest"] or expiry(record["expires_at"]) <= datetime.now(UTC)):
        raise ValueError("Named Validation authorization no longer covers these inputs")
    check_operator_source(roots, bundle, current_owner)
    return record
