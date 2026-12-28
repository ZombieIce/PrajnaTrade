"""An opt-in Data projection of stored native volume under the original frozen price cycle.

No old acquisition evidence or cut is rewritten. The separately issued ordinary
research grant is narrowed to the already-authorized original Development axis.
"""

from dataclasses import dataclass

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.etf_research_builds import materialize_native_etf_cells
from prajna_core.data.etf_research_grants import ResearchBuildError
from prajna_core.data.market_versions import member_source

_FIELDS = ["etf_close", "etf_volume", "suspended"]
_PRICE_FIELDS = ["etf_close", "suspended"]
_BASIS = "same_authenticated_daily_partition_v1"


@dataclass(frozen=True)
class NativeETFVolumeDiscovery:
    base: object
    field_access: object
    narrow_basket: bool = False

    def __post_init__(self):
        meta, grant = self.base.metadata, self.field_access.grant
        selection = grant["selection"]
        days = meta["warmup"] + meta["dev_calendar"]
        original = self.base.source_identity
        if self.narrow_basket:
            members_ok = (self.base.narrow_development
                          and selection["symbols"] == meta["selection"]["symbols"])
        else:
            members_ok = (len(selection["symbols"]) == 1
                          and selection["symbols"][0] in meta["selection"]["symbols"])
        if (not days or grant["data_kind"] != "real" or grant["archive_reference"] != PERSONAL_ARCHIVE
                or grant["purpose"] != "historical_discovery" or not grant["allow_l3"]
                or any(grant[key] != original[key] for key in ("version_id", "workspace_ref", "archive_reference",
                                                               "data_kind", "purpose", "allow_l3"))
                or self.field_access.stored["plan_id"] != original["plan_id"]
                or self.field_access.stored["calendar_sha256"] != meta["calendar_sha256"]
                or selection["fields"] != _FIELDS or not members_ok
                or selection["start"] != days[0] or selection["end"] != days[-1]
                or selection["as_of"] != meta["selection"]["as_of"]):
            raise ResearchBuildError("ETF volume requires an exact current Development field grant and original frozen price authority")
        self.checkpoint()

    @property
    def metadata(self):
        return {**self.base.metadata, "selection": self.field_access.grant["selection"]}

    def checkpoint(self):
        self.field_access.checkpoint()
        self.base.checkpoint()

    def _plan(self, **selection):
        self.checkpoint()
        narrowed = self.field_access.selection(self.metadata["selection"], **selection)
        if narrowed["fields"] != _FIELDS:
            raise ResearchBuildError("Expected the exact close, volume and status study fields")
        _, document, admitted, gaps, objects = self.base.plan_cells(**{**narrowed, "fields": _PRICE_FIELDS})
        refs = {}
        for (version, day, table), fields in objects.items():
            if table != "daily":
                continue
            if len(fields) != 1:
                raise ResearchBuildError("Stored ETF volume requires one symbol per authenticated physical partition")
            symbol, = fields
            if symbol not in narrowed["symbols"]:
                raise ResearchBuildError("ETF volume partition left the authorized symbol scope")
            close = fields[symbol].get("close")
            header = self.field_access.headers[version]
            parts = [p for p in header["partitions"] if p["table"] == "daily" and p["date"] == day]
            if (close is None or len(parts) != 1 or parts[0]["count"] != 1
                    or header["units"].get("etf_volume") != "units" or close["grade"] != "L3"
                    or header["source"] != "baostock-public-daily"):
                raise ResearchBuildError("Cannot authenticate supplemental ETF volume from the same daily partition")
            refs[version, day, table] = {"version_id": version, "symbol": symbol, "session": day,
                                         "partition_sha256": parts[0]["sha256"], "close_record_id": close["record_id"]}
        present = {(ref["symbol"], ref["session"]) for ref in refs.values()}
        volume_gaps = [{**g, "field": "etf_volume", "reason": "volume_not_read_without_qualified_close",
                        "price_reason": g["reason"]} for g in gaps
                       if g["field"] == "etf_close" and (g["symbol"], g["session"]) not in present]
        expected = {(symbol, d) for symbol in narrowed["symbols"]
                    for d in self.metadata["warmup"] + self.metadata["dev_calendar"]
                    if narrowed["start"] <= d <= narrowed["end"]}
        missing = {(g["symbol"], g["session"]) for g in volume_gaps}
        if present & missing or present | missing != expected:
            raise ResearchBuildError("Supplemental volume partition plan does not cover the authorized calendar")
        self.checkpoint()
        return narrowed, document, admitted, gaps, objects, refs, volume_gaps

    def evidence(self, **selection):
        _, document, admitted, gaps, _, refs, missing = self._plan(**selection)
        plan = {"basis": _BASIS, "refs": [refs[k] for k in sorted(refs)], "missing": missing}
        return {"evidence_id": digest({"admitted": admitted, "gaps": gaps, "volume": plan}),
                "volume_partition_plan_id": digest(plan), "exploration_only": document["exploration_only"]}

    def observations(self, **selection):
        narrowed, document, _, gaps, objects, refs, missing = self._plan(**selection)
        compact = {v for v in {key[0] for key in objects} if member_source(self.field_access.headers[v])}
        dated = {key: item for key, item in objects.items() if key[0] not in compact}
        values = materialize_native_etf_cells(self.field_access.roots.data, dated, self.checkpoint, "real",
                                              volume_refs=refs, volume_gaps=missing)
        if compact:
            # The price grant alone cannot authorize volume. Require the signed
            # volume cell from the same version, session and admitted close.
            facts, _ = self.field_access.assess(narrowed)
            qualified = self.field_access.eligible_objects([row for row in facts if row["field"] == "etf_volume"
                                                           and row["version_id"] in compact])
            selected = {}
            for key, fields in objects.items():
                if key[0] not in compact:
                    continue
                if key[2] == "status":
                    selected[key] = fields
                    continue
                ref = refs[key]
                symbol = ref["symbol"]
                volume = qualified.get(key, {}).get(symbol, {}).get("volume")
                if volume is None or volume["unit"] != "units" or volume["grade"] != "L3":
                    raise ResearchBuildError("Missing signed ETF volume for the original authorized close")
                selected[key] = {symbol: {**fields[symbol], "volume": volume}}
            for row in self.field_access.materialize(selected, before_read=self.base.checkpoint):
                if row["field"] == "etf_volume":
                    ref = refs[row["version_id"], row["session"], "daily"]
                    if type(row["value"]) is not int or not 0 < row["value"] < 2**63:
                        raise ResearchBuildError("Invalid signed ETF volume")
                    row = {**row, "volume_source": ref, "record_id": digest({
                        "basis": _BASIS, **ref, "value_sha256": row["value_sha256"]})}
                values.append(row)
        report = self.metadata
        self.checkpoint()
        return {"scope": "native_etf_discovery_projection_v1", "status": "completed", "data_kind": "real",
                **{k: report[k] for k in ("cycle_id", "frozen_id", "purpose", "build_id", "version_id", "clock")},
                **{k: [d for d in report[k] if narrowed["start"] <= d <= narrowed["end"]]
                   for k in ("dev_calendar", "warmup")},
                "exploration_only": document["exploration_only"], "selection": narrowed,
                "formal_validation_eligible": False, "shadow_eligible": False,
                "observations": sorted(values, key=lambda x: (x["session"], x["symbol"], x["field"])),
                "gaps": gaps + missing}
