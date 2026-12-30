"""Source-bound, immutable synthetic income preparation and bounded consumption.

The existing explicit packet path is independent. The caller must hold a live
verified named Development view; no real distribution source is configured.
"""

import re
from datetime import date, timedelta
from hashlib import sha256

from prajna_core.contracts.schema import digest, session, sha256_text
from prajna_core.data.etf_income_research import compile_asset, income_seam_witness, select_basket
from prajna_core.data.etf_income_store import IncomeScopeError, income_store
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.workspace.setup import owner_workspace_reference


def _scope(roots, source, symbol, kind):
    validate_market_roots(roots)
    if kind != "synthetic" or not re.fullmatch(r"[0-9]{6}", symbol):
        raise IncomeScopeError("No configured source for this prepared ETF income kind")
    return {"schema": "prepared-personal-etf-income-v1", "source": sha256_text(source, "ETF source"),
            "owner": owner_workspace_reference(roots), "symbol": symbol, "kind": kind}


def _validate(symbols, days, kind):
    if (kind not in ("real", "synthetic") or not 1 <= len(symbols) <= 16 or len(set(symbols)) != len(symbols)
            or any(not re.fullmatch(r"[0-9]{6}", s) for s in symbols)
            or not days or list(days) != sorted(set(days)) or any(session(d, "income session") != d for d in days)):
        raise ValueError("Invalid prepared ETF research scope")


def _missing(first, last, reason):
    return {"from": first, "through": last, "status": "incomplete", "notices": [],
            "reasons": [reason], "source_replay": "not_available"}


def _result(assets, symbols, days, kind, keys):
    return select_basket(assets, symbols, days, kind, digest({"selected_income_versions": keys}) if keys else None)


def _day_range(first, last):
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    return ((start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1))


def _next_day(day):
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


def _segments(store, scope, first, last):
    """Return non-overlapping current components, plus the first missing suffix day."""
    versions = {}
    for key, body in store.versions():
        if body["scope"] != scope:
            raise IncomeScopeError("Prepared ETF income source did not match")
        versions[key] = body
    superseded = set()
    for body in versions.values():
        previous = body.get("supersedes")
        if previous is not None:
            if previous not in versions:
                raise IncomeScopeError("Prepared ETF income revision lost its original version")
            old = versions[previous]
            same_interval = (old["from"], old["through"]) == (body["from"], body["through"])
            spanning = (body.get("spanning_revision") == {"previous": previous, "from": old["from"], "through": old["through"]}
                        and old["from"] == body["from"] and old["through"] < body["through"]
                        and old["source_revision"] != body["source_revision"])
            if not (same_interval or spanning):
                raise IncomeScopeError("Prepared ETF income revision changed the original coverage interval")
            superseded.add(previous)
    relevant = {key for key, body in versions.items() if first <= body["through"] and body["from"] <= last}
    active = sorted(((key, body) for key, body in versions.items() if key in relevant and key not in superseded),
                    key=lambda pair: (pair[1]["from"], pair[1]["through"], pair[0]))
    if relevant and not active:
        raise IncomeScopeError("Prepared ETF income revision chain has no current version")
    cursor = first
    for i, (_, body) in enumerate(active):
        if i and body["from"] < cursor:
            raise IncomeScopeError("Ambiguous prepared ETF income versions; reconcile competing source evidence")
        if body["from"] > cursor:
            raise IncomeScopeError("ETF income partially covered; left expansion or an interior gap needs reconciliation")
        cursor = _next_day(body["through"])
    return active, cursor if cursor <= last else None


def _component_keys(segments):
    keys = [key for key, _ in segments]
    return keys[0] if len(keys) == 1 else keys


def _require_no_crossing(notices, seam, *, prefix):
    # Do not guess entitlement across independently attested intervals.
    # A correction chain itself must not span publication across the seam.
    groups = {}
    for notice in notices:
        groups.setdefault(notice["event_id"], []).append(notice)
        if ((prefix and notice["pay_date"] >= seam)
                or (not prefix and notice["record_date"] < seam)):
            raise IncomeScopeError("ETF income partially covered; cash entitlement crosses the incremental seam")
    if not prefix and any(min(row["date"] for row in chain) < seam <= max(row["date"] for row in chain)
                          for chain in groups.values()):
        raise IncomeScopeError("ETF income correction chain crosses the incremental seam")


def _valid_seam(witness):
    return (isinstance(witness, dict) and set(witness) == {"scope", "left", "right"}
            and witness["scope"] == "synthetic_income_seam_v1"
            and all(witness[key] in ("clear", "blocked", "unknown") for key in ("left", "right")))


def _require_seam(body, side):
    # Old single-interval snapshots remain valid for their original scope.
    # A missing/unknown boundary flag cannot prove a new composite interval.
    witness = body.get("seam")
    if not _valid_seam(witness) or witness[side] == "unknown":
        raise IncomeScopeError("Prepared ETF income lacks verified seam evidence for an incremental join")
    if witness[side] != "clear":
        raise IncomeScopeError("ETF income partially covered; known cash entitlement or correction chain crosses the incremental seam")


def _require_bounded_tail(material, first, last):
    """Old all-history companions cannot claim a new segment without new evidence."""
    if not isinstance(material, dict) or (material.get("from"), material.get("through")) != (first, last):
        raise IncomeScopeError("Incremental ETF income needs an independently captured exact tail interval")
    # Reconciliation checks each official report's *own* dates. A wide
    # report would silently cause the already-normalized prefix to be checked
    # again. An independent tail source must supply complete bounded reports.
    try:
        bounded = all(first <= session(row["start"], "income report start") <=
                      session(row["end"], "income report end") <= last for row in material["info"]["reports"])
    except (KeyError, TypeError, ValueError):
        raise IncomeScopeError("Incremental ETF income lacks valid independent tail reports") from None
    if not bounded:
        raise IncomeScopeError("Incremental ETF income report crosses its exact tail interval")


def _normalize(scope, first, last, material):
    symbol = scope["symbol"]
    if (material["kind"] != "synthetic" or material["symbol"] != symbol
            or (material["permission"], material["capture_rights"]) != ("synthetic_only", "synthetic_only")
            or not material["from"] <= first <= last <= material["through"] <= material["collected_on"]):
        raise IncomeScopeError("Synthetic distribution source does not match the requested scope")
    capture, documents, info = material["capture"], material["documents"], material["info"]
    if (set(capture) != {"history", "hfq"} or not isinstance(documents, dict)
            or any(not isinstance(raw, bytes) or not raw for raw in (*capture.values(), *documents.values()))
            or sum(len(raw) for raw in (*capture.values(), *documents.values())) > 16 * 1024 * 1024):
        raise ValueError("incomplete_source_response")

    def verify(key):
        if key not in documents or sha256(documents[key]).hexdigest() != key:
            raise ValueError("issuer_document_bytes_not_verified")

    for key in documents:
        verify(key)
    collected = session(material["collected_on"], "income collection")
    row = compile_asset(symbol, first, last, collected, info, capture, verify_document=verify)
    if row["status"] == "verified_zero" and row.get("zero_basis") != "issuer_reports_with_factor_check":
        row = {**row, "status": "incomplete", "reasons": ["explicit_zero_distribution_report_required"]}
    if any("document_sha256" not in notice for notice in row["notices"]):
        row = {**row, "status": "incomplete", "notices": [], "reasons": ["issuer_distribution_terms_unverified"]}
    witness = (income_seam_witness(info, symbol, first, last, collected, verify)
               if row["status"] != "incomplete" else
               {"scope": "synthetic_income_seam_v1", "left": "unknown", "right": "unknown"})
    return {**row, "source_replay": "synthetic_companion_normalized", "seam": witness}


def _publication(roots, scope, row, revision, checkpoint, *, spanning_revision=None):
    # The manifest is metadata. Date-addressed notice components ensure short
    # consumption never opens raw captures or later unannounced economic facts.
    by_day, refs, groups = {}, {}, {}
    for notice in row["notices"]:
        groups.setdefault(notice["event_id"], []).append(notice)
    for chain in groups.values():
        start = max(row["from"], min(n["record_date"] for n in chain))
        end = min(row["through"], max(n["pay_date"] for n in chain))
        for day in _day_range(start, end):
            known = [n for n in chain if n["date"] < day]
            if known:
                by_day.setdefault(day, []).extend(known)
    with income_store(roots, {**scope, "object": "notices"}, write=True) as store:
        seen = set()
        for day, facts in by_day.items():
            key = digest(facts)
            if key not in seen:
                checkpoint()
                store.publish(facts)
                seen.add(key)
            refs[day] = key
    # Retain only the normalized proof receipt, not the captured originals.
    provenance = {key: value for key, value in row.items() if key != "notices"}
    provenance.update(data_kind="synthetic", symbol=scope["symbol"], source_revision=revision,
                      originals_retained=False, tier="personal_research_only")
    if spanning_revision is not None:
        provenance["spanning_revision"] = spanning_revision
    checkpoint()
    with income_store(roots, {**scope, "object": "provenance"}, write=True) as store:
        provenance_id = store.publish(provenance)
    return {"scope": scope, "from": row["from"], "through": row["through"], "status": row["status"],
            "reasons": row["reasons"], "source_replay": row["source_replay"], "source_revision": revision,
            "provenance": provenance_id, "normalization": digest(row), "day_refs": refs,
            **({"spanning_revision": spanning_revision} if spanning_revision is not None else {}),
            **({"seam": row["seam"]} if "seam" in row else {}),
            **({"zero_basis": row["zero_basis"]} if "zero_basis" in row else {})}


def _verify_provenance(roots, scope, body, checkpoint):
    # Normalization evidence remains in the private owner/source scope. Even
    # zero-distribution coverage has a required receipt, not just an absence
    # of notice objects. Verify that receipt without exposing it to Discovery.
    checkpoint()
    try:
        with income_store(roots, {**scope, "object": "provenance"}) as store:
            provenance = store.read(body.get("provenance"))
    except IncomeScopeError:
        raise
    except (OSError, ValueError) as exc:
        raise IncomeScopeError("Published ETF income normalized provenance is unavailable or invalid") from exc
    expected = {key: body[key] for key in ("from", "through", "status", "reasons", "source_replay", "source_revision")}
    expected.update(symbol=scope["symbol"], data_kind=scope["kind"], originals_retained=False,
                    tier="personal_research_only")
    if (not isinstance(provenance, dict) or any(provenance.get(key) != value for key, value in expected.items())
            or provenance.get("spanning_revision") != body.get("spanning_revision")
            or provenance.get("zero_basis") != body.get("zero_basis")
            or ("seam" in provenance) != ("seam" in body)
            or provenance.get("seam") != body.get("seam")
            or ("seam" in body and not _valid_seam(body["seam"]))):
        raise IncomeScopeError("Prepared ETF income provenance does not match its coverage manifest")
    checkpoint()


def _project(roots, scope, body, first, last, checkpoint):
    _verify_provenance(roots, scope, body, checkpoint)
    if body["status"] == "incomplete":
        return {**_missing(first, last, body["reasons"][0]), "reasons": body["reasons"],
                "source_replay": body["source_replay"], "provenance_id": body["provenance"]}
    ids = {key for day, key in body["day_refs"].items() if first <= day <= last}
    notices = {}
    if ids:
        with income_store(roots, {**scope, "object": "notices"}) as store:
            for key in sorted(ids):
                checkpoint()
                for row in store.read(key):
                    if row["symbol"] != scope["symbol"] or row["date"] >= last:
                        raise IncomeScopeError("Prepared income notice outside the selected scope")
                    if row["ex_date"] <= last:
                        notices[digest(row)] = row
    checkpoint()
    return {"from": first, "through": last, "source_replay": body["source_replay"],
            "status": "events" if notices else "verified_zero", "reasons": [],
            "provenance_id": body["provenance"],
            **({"zero_basis": body["zero_basis"]} if "zero_basis" in body else {}),
            "notices": sorted(notices.values(), key=lambda n: (n["date"], n["event_id"]))}


def _project_segments(roots, scope, segments, first, last, checkpoint):
    if len(segments) == 1:
        return _project(roots, scope, segments[0][1], first, last, checkpoint)
    rows, components = [], []
    for key, body in segments:
        row = _project(roots, scope, body, max(first, body["from"]), min(last, body["through"]), checkpoint)
        rows.append(row)
        components.append({"version": key, "provenance_id": row["provenance_id"],
                           "from": row["from"], "through": row["through"]})
    if any(row["status"] == "incomplete" for row in rows):
        reasons = sorted({reason for row in rows for reason in row["reasons"]})
        return {**_missing(first, last, reasons[0]), "reasons": reasons, "components": components}
    for i, (left, right) in enumerate(zip(rows, rows[1:], strict=False)):
        seam = right["from"]
        _require_no_crossing(left["notices"], seam, prefix=True)
        _require_no_crossing(right["notices"], seam, prefix=False)
        # _project has already verified each private witness against its
        # content-addressed manifest and provenance receipt. Neither is
        # disclosed in the strategy-facing coverage.
        _require_seam(segments[i][1], "right")
        _require_seam(segments[i + 1][1], "left")
    notices = sorted((notice for row in rows for notice in row["notices"]),
                     key=lambda n: (n["date"], n["event_id"]))
    return {"from": first, "through": last, "status": "events" if notices else "verified_zero",
            "source_replay": "synthetic_companion_normalized", "reasons": [], "notices": notices,
            "components": components,
            **({"zero_basis": "issuer_reports_with_factor_check"}
               if not notices and all(row.get("zero_basis") == "issuer_reports_with_factor_check" for row in rows) else {})}


def _source_revisions(symbols, value):
    if isinstance(value, dict):
        if set(value) != set(symbols):
            raise IncomeScopeError("Income source revisions must match the exact selected securities")
        return {symbol: sha256_text(value[symbol], "income source revision") for symbol in symbols}
    return {symbol: sha256_text(value, "income source revision") for symbol in symbols}


def _require_spanning_revision(old, row, seam):
    """Rebuild only a known cross-seam entitlement with a verified linked correction."""
    original = {n["document_sha256"]: n for n in old["notices"] if n.get("document_sha256")}
    crossing = {key: notice["event_id"] for key, notice in original.items() if notice["pay_date"] >= seam}
    if not crossing:
        raise IncomeScopeError("No known unsettled entitlement crosses the requested rebuild seam")
    if row["status"] == "incomplete":
        # No economic facts are emitted from a failed reconciliation. Preserve
        # the prior publication; never convert a withdrawal/conflict to zero.
        return
    facts = {n["document_sha256"]: n for n in row["notices"]}
    if (len(original) != len(old["notices"]) or len(facts) != len(row["notices"])
            or any(facts.get(key) != notice for key, notice in original.items())):
        raise IncomeScopeError("The new interval does not preserve every original prefix notice")
    corrected = False
    for key, notice in sorted(facts.items(), key=lambda pair: pair[1]["date"]):
        if key in original:
            continue
        if notice["date"] < seam:
            raise IncomeScopeError("The new interval would backfill an unverified prefix notice")
        if notice["record_date"] < seam:
            # Only a later, formally linked correction of an already known,
            # unsettled claim may extend the original prefix's economic facts.
            if notice["stage"] != "correction" or crossing.get(notice.get("corrects")) != notice["event_id"]:
                raise IncomeScopeError("The new interval introduces an unrelated prefix notice")
            crossing[key] = notice["event_id"]
            corrected = True
    if not corrected:
        raise IncomeScopeError("An issuer-linked cross-seam correction is required for rebuilding")


def resolve(roots, source_version, symbols, days, kind, *, source_revision, checkpoint):
    """Read only prepared scope and selected date references; no collection."""
    _validate(symbols, days, kind)
    first, last = days[0], days[-1]
    assets, keys = {}, {}
    revisions = _source_revisions(symbols, source_revision) if kind == "synthetic" else {}
    for symbol in sorted(symbols):
        checkpoint()
        if kind != "synthetic":
            assets[symbol] = _missing(first, last, "no_licensed_local_dividend_source")
            continue
        scope = _scope(roots, source_version, symbol, kind)
        revision = revisions[symbol]
        try:
            with income_store(roots, scope) as store:
                try:
                    segments, suffix = _segments(store, scope, first, last)
                    if not segments or suffix is not None:
                        assets[symbol] = _missing(first, last, "prepared_income_suffix_missing" if segments
                                                  else "no_prepared_income_evidence")
                    elif any(body["source_revision"] != revision for _, body in segments):
                        assets[symbol] = _missing(first, last, "prepared_source_revision_changed")
                    else:
                        keys[symbol] = _component_keys(segments)
                        assets[symbol] = _project_segments(roots, scope, segments, first, last, checkpoint)
                except FileNotFoundError as exc:
                    raise IncomeScopeError("Published ETF income evidence lost a required object") from exc
        except FileNotFoundError:
            assets[symbol] = _missing(first, last, "no_prepared_income_evidence")
    checkpoint()
    return _result(assets, symbols, days, kind, keys)


def prepare_assets(roots, source_version, symbols, days, kind, collect, checkpoint, *, source_revision, rebuild_symbols=()):
    """Prepare once; explicitly rebuild only selected synthetic crossing entitlements."""
    _validate(symbols, days, kind)
    first, last = days[0], days[-1]
    keys, assets, prepared, reused = {}, {}, 0, 0
    rebuild = set(rebuild_symbols)
    if rebuild and (kind != "synthetic" or not isinstance(source_revision, dict) or not rebuild <= set(symbols)):
        raise IncomeScopeError("A synthetic correction rebuild requires explicit per-security revisions")
    revisions = _source_revisions(symbols, source_revision) if kind == "synthetic" else {}
    for symbol in sorted(symbols):
        checkpoint()
        if kind != "synthetic":
            assets[symbol] = _missing(first, last, "no_licensed_local_dividend_source")
            continue
        scope = _scope(roots, source_version, symbol, kind)
        revision = revisions[symbol]
        with income_store(roots, scope, write=True) as store:
            segments, suffix = _segments(store, scope, first, last)
            supersedes = None
            spanning_prior = None
            spanning_revision = None
            if rebuild and symbol not in rebuild and (not segments or suffix is not None
                    or any(body["source_revision"] != revision for _, body in segments)):
                raise IncomeScopeError("Unaffected income securities must reuse their exact prepared revisions")
            if symbol in rebuild and not segments:
                raise IncomeScopeError("A correction rebuild requires the original prepared interval")
            if any(body["source_revision"] != revision for _, body in segments):
                if symbol in rebuild and len(segments) == 1 and suffix is not None and segments[0][1]["from"] == first:
                    previous = segments[0][1]
                    prior = _project(roots, scope, previous, first, previous["through"], checkpoint)
                    if (prior["status"] == "incomplete" or previous.get("seam", {}).get("right") != "blocked"
                            or not any(n.get("document_sha256") and n["pay_date"] >= suffix for n in prior["notices"])):
                        raise IncomeScopeError("A correction rebuild requires a known blocked original seam")
                    spanning_prior = (prior, suffix)
                    spanning_revision = {"previous": segments[0][0], "from": previous["from"], "through": previous["through"]}
                elif len(segments) != 1 or suffix is not None or (
                        segments[0][1]["from"], segments[0][1]["through"]) != (first, last):
                    raise IncomeScopeError("Prepare the original coverage interval before selecting changed evidence")
                supersedes = segments[0][0]
                segments, suffix = [], first
            if suffix is not None:
                if segments:
                    prior = _project_segments(roots, scope, segments, first, segments[-1][1]["through"], checkpoint)
                    if prior["status"] == "incomplete":
                        assets[symbol] = _missing(first, last, "incomplete_prepared_income_prefix")
                        continue
                    _require_no_crossing(prior["notices"], suffix, prefix=True)
                    _require_seam(segments[-1][1], "right")
                try:
                    material = collect(symbol, suffix, last, kind=kind)
                except (ValueError, OSError, RuntimeError):
                    # A missing capture never establishes zero, and should
                    # not prevent independent known assets from preparation.
                    assets[symbol] = _missing(first, last, "distribution_source_unavailable")
                    continue
                checkpoint()
                if segments or spanning_prior is not None:
                    _require_bounded_tail(material, suffix, last)
                row = _normalize(scope, suffix, last, material)
                if spanning_prior is not None:
                    _require_spanning_revision(spanning_prior[0], row, spanning_prior[1])
                if segments and row["status"] != "incomplete":
                    _require_no_crossing(row["notices"], suffix, prefix=False)
                    _require_seam(row, "left")
                body = _publication(roots, scope, row, revision, checkpoint, spanning_revision=spanning_revision)
                if supersedes is not None:
                    body["supersedes"] = supersedes
                checkpoint()
                key = store.publish(body)
                segments.append((key, body))
                prepared += 1
            else:
                reused += 1
            keys[symbol] = _component_keys(segments)
            assets[symbol] = _project_segments(roots, scope, segments, first, last, checkpoint)
    checkpoint()
    return {**_result(assets, symbols, days, kind, keys), "assets_prepared": prepared,
            "assets_reused": reused, "formal_validation_eligible": False, "shadow_eligible": False}
