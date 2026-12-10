"""Closed read-only Discovery tool; receives a published directory, never a data root."""

import json
from collections.abc import Mapping
from pathlib import Path

from prajna_core.contracts.schema import digest, freeze_json
from prajna_core.knowledge.models import (
    EvidenceReference,
    KnowledgeError,
    ResearchFinding,
    bounded_text,
    identifier,
    partition,
)


class Recall:
    def __init__(self, published: Path, *, scope: str, data_kind: str) -> None:
        partition(scope, data_kind)
        self.published = Path(published)
        self.scope = scope
        self.data_kind = data_kind

    def __call__(self, query: Mapping[str, object]) -> dict:
        if (
            not isinstance(query, Mapping)
            or not {"scope", "data_kind"} <= query.keys()
            or query.keys() - {"scope", "data_kind", "strategy_id", "hypothesis_id", "limit"}
        ):
            raise KnowledgeError("invalid_query")
        try:
            partition(query["scope"], query["data_kind"])
            for key in ("strategy_id", "hypothesis_id"):
                if key in query:
                    identifier(query[key])
        except KnowledgeError:
            raise KnowledgeError("invalid_query") from None
        limit = query.get("limit", 20)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise KnowledgeError("invalid_query")
        if (query["scope"], query["data_kind"]) != (self.scope, self.data_kind):
            raise KnowledgeError("not_authorized")
        try:
            # Each partition is a separate file so Discovery can mount only its own.
            projection = json.loads(
                (self.published / self.scope / self.data_kind / "projection.json").read_text(),
            )
            if (
                not isinstance(projection, dict)
                or projection.keys() != {"projection_version", "findings"}
                or not isinstance(projection["findings"], list)
                or projection["projection_version"] != digest(freeze_json(projection["findings"]))
            ):
                raise KnowledgeError("unavailable")
            for record in projection["findings"]:
                bounded_text(record["hypothesis_statement"])
                finding = ResearchFinding(**{
                    key: value for key, value in record.items()
                    if key not in {"hypothesis_statement", "evidence"}
                }, evidence=[EvidenceReference(**ref) for ref in record["evidence"]])
                if finding.review_state != "published" or (finding.scope, finding.data_kind) != (
                    self.scope, self.data_kind,
                ):
                    raise KnowledgeError("unavailable")
        except (OSError, ValueError, TypeError, KeyError):
            raise KnowledgeError("unavailable") from None
        return {
            "projection_version": projection["projection_version"],
            "findings": [
                record for record in projection["findings"]
                if all(query.get(key, record[key]) == record[key]
                       for key in ("strategy_id", "hypothesis_id"))
            ][:limit],
        }
