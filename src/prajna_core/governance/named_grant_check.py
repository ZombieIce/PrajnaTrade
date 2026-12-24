"""Low-level immutable grant checks shared by named operator and store transactions."""
import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, sha256_text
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
    current_owner = owner_workspace_reference(roots)
    if (digest(record) != row[1] or record["candidate_digest"] != identity
            or record["authorization_id"] != authority.authorization_id
            or record["owner"] != current_owner or record["operator_uid"] != os.geteuid()
            or bundle["candidate"]["runtime_identity"]["workspace_ref"] != current_owner
            or bundle["named_reference"]["owner"] != current_owner
            or bundle["candidate"]["runtime_identity"]["data_kind"] != "synthetic"
            or bundle["candidate"]["runtime_identity"]["engine"] != "prajna-named-etf-validation-v1"
            or record["data_kind"] != "synthetic" or record["purpose"] != "synthetic_validation_rehearsal"
            or bundle["candidate"]["execution_rules"]["validation_mode"] != "ordinary"
            or digest(bundle["named_reference"]) != record["reference_digest"] or expiry(record["expires_at"]) <= datetime.now(UTC)):
        raise ValueError("Named Validation authorization no longer covers these inputs")
    return record

