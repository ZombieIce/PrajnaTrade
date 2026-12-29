"""Development columns survive maintenance but cannot shadow an exact original."""
import json
import os
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from cli_helpers import data_report
from test_etf_independent_history_preview import independent_fixture_days
from test_etf_price_admission import organize_for_reader
from test_v2_etf_basket_continuity import invented_basket_history
from test_v2_etf_builds import no_payload
from test_v2_etf_history import history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.contracts.data import DateRange
from prajna_core.data import etf_handoff, etf_history, etf_members
from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.data.etf_threshold_reports import seal_trial
from prajna_core.workspace.roots import resolve_workspace


@pytest.fixture
def managed_root():
    # Each physical read checks all ancestors. Give the synthetic installation
    # its own short private path, independent of pytest's worker directory depth.
    with TemporaryDirectory(dir="/private/tmp" if sys.platform == "darwin" else None) as folder:
        yield Path(folder).resolve() / "managed"


def reject_at_publication(path, check, target):
    """Change a dependency only after staging, at the last storage checkpoint."""
    saved = target.with_suffix(".missing")
    assert target.is_file()

    def publish():
        if list(path.parent.glob(".pending-etf-*")):
            target.rename(saved)
        check()

    try:
        with pytest.raises((ValueError, OSError)):
            seal_trial(path, {}, {}, publish, schema="test")
        assert saved.is_file()
        assert not path.exists() and not list(path.parent.iterdir())
    finally:
        if saved.exists():
            saved.rename(target)


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.usefixtures("isolated_market_roots")
def test_migrated_parent_precedes_development_columns(tmp_path, capsys, platform, transfers, monkeypatch, managed_root):
    ws = managed_root
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    days = independent_fixture_days()
    six = ("510880", "513500", "511010", "518880", "511260", "513300")
    parent_symbols = (*six, "159985")
    # Short multi-window intake. Calendar order of the original date view
    # differs from the version-ID order of its field references.
    parts = etf_history._parts
    cut = date.fromisoformat(days[70])

    def two_windows(first, last, code):
        if first < cut <= last and code in six:
            yield from parts(first, cut - timedelta(days=1), code)
            first = cut
        yield from parts(first, last, code)

    monkeypatch.setattr(etf_history, "_parts", two_windows)
    invented_basket_history(transfers, listed=days[0])
    populate = transfers.amend

    def late_listing(packet):
        populate(packet)
        if item := packet["directory"].get("sz.159985"):
            item["rows"][0][2] = days[8]
            bars = packet["bars"]["sz.159985"]["rows"]
            bars[:] = [row for row in bars if row[0] >= days[8]]

    transfers.amend = late_listing

    def intake(symbols, name, *args):
        return history(ws, capsys, "--personal-research", "--symbols", *symbols, "--dataset", name,
                       *args, start=days[0], end=days[-1])

    def freeze(name):
        args = ("etf-dataset", "--name", name, "--warmup", "120", "--discovery-end", days[134])
        plan = data_report(ws, capsys, *args)
        data_report(ws, capsys, *args, "--confirm", plan["preview_id"])

    archive = etf_handoff.archive_pack_receipt

    def legacy_receipt(root, report):
        report.pop("member_indexes", None)
        return archive(root, report)

    with monkeypatch.context() as old:
        legacy_daily(old)
        old.setattr(etf_members, "publish", lambda *a, **kw: {})
        old.setattr(etf_handoff, "archive_pack_receipt", legacy_receipt)
        parent = intake(parent_symbols, "orchard", "--execute")["etf_handoff_version"]
    freeze("orchard")
    args = ("--independent-history", "--version", parent)
    plan = intake(six, "plum", "--preview", *args)
    intake(six, "plum", "--offline", *args, "--confirm-independent-history", plan["preview_id"])
    freeze("plum")
    pair = intake(six[:2], "pair", "--offline", "--version", parent)
    freeze("pair")
    alias = intake(six[:2], "pear", "--offline", "--version", parent)
    assert pair["etf_handoff_version"] == alias["etf_handoff_version"]
    freeze("pear")
    organize_for_reader(roots, parent_symbols, monkeypatch, "orchard", days[0], days[-1])
    with datasets.open_price_portfolio(roots, "plum", preview=False) as view:
        original_order = list(view._source.receipts)
        assert len(original_order) == 2 * len(six) and original_order != sorted(original_order)
        original_proof = view._record["projection_reference"]
        short = view.for_scoring(days[128], days[134])
        assert short.portfolio_layout() == "frozen_columns"
        assert view.portfolio_layout() == "daily_partitions+frozen_columns"
        # Both legacy windows end on the same day. Use one old-layout oracle
        # and an explicit calendar cut, independent of the migrated reader.
        full = view.portfolio_projection()
        assert full["warmup"] == days[:120] and full["dev_calendar"] == days[120:135]
        assert full["gaps"] == []
        suffix = dict(full, selection=dict(full["selection"], start=days[8]),
                      warmup=days[8:128], dev_calendar=days[128:135],
                      observations=[row for row in full["observations"] if row["session"] >= days[8]])
        assert short.metadata["selection"] == suffix["selection"]
        expected = (full, suffix)
    intake(parent_symbols, "orchard", "--offline", "--organize-source", "--version", parent)
    lake = roots.data / "market_data"
    pins = etf_members.layout(roots.data, parent)
    indexes = {s: json.loads((lake / "etf_indexes" / p[:2] / p).read_bytes()) for s, p in pins.items()}
    # Explicit offline maintenance must not repoint an older Development commitment.
    link, = (lake / "etf_frozen_links").glob("*/*")
    saved = link.read_bytes()
    datasets.organize_named_history(roots, "orchard", parent_symbols, DateRange(days[0], days[-1]))
    assert link.read_bytes() == saved
    paths = {lake / "etf_members" / i["file"][:2] / (i["file"] + ".parquet"): i
             for s, i in indexes.items() if s in six}
    assert len(paths) == 6
    real_open, real_pread = os.open, os.pread
    seen, spans = Counter(), {}
    checked = []
    reads = Counter()
    path_open = Path.open

    def count_metadata(target):
        group = target.parent.parent.name
        if group in {"daily_versions", "pack_receipts"}:
            reads[group, target.name] += 1

    def track(target, *args, **kwargs):
        count_metadata(target)
        return path_open(target, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    read_headers = etf_handoff._read_recorded_headers

    def headers(*args, **kwargs):
        checked.append(args[1]["plan_id"])
        return read_headers(*args, **kwargs)

    def guard(path, flags, *args, **kw):
        target = Path(path)
        count_metadata(target)
        assert target.parent.parent.name not in {"daily_parquet", "daily_sources", "daily_clocks"}
        if target.parent.parent.name == "etf_members":
            assert target in paths, "opened a superseded or unselected member"
            seen[target] += 1
        return real_open(path, flags, *args, **kw)

    def bounded(fd, size, offset):
        info = os.fstat(fd)
        remaining = spans[info.st_dev, info.st_ino]
        stop = offset + size
        while offset < stop:
            offset = remaining.pop(offset)
        assert offset == stop
        return real_pread(fd, size, stop - size)

    monkeypatch.setattr(os, "open", guard)
    monkeypatch.setattr(os, "pread", bounded)
    monkeypatch.setattr(etf_handoff, "_read_recorded_headers", headers)
    with datasets.open_price_portfolio(roots, "orchard", preview=True) as direct:
        assert direct.portfolio_layout() == "member_file"
    with datasets.open_price_portfolio(roots, "orchard", preview=False) as direct:
        assert direct.portfolio_layout() == "member_file"
        parent_build = direct._record["build_id"]
        reject_at_publication(tmp_path / "trial" / "direct", direct.check_admitted_inputs, next(iter(paths)))
    for name in ("orchard", "pair", "pear"):
        with datasets.open_price_portfolio(roots, name, preview=False) as ordinary:
            assert ordinary.portfolio_layout() == "member_file"
            ordinary.check_admitted_inputs()
            active = {h["acquisition"]["request_id"] for h in ordinary._source.headers.values()}
            assert {key for (group, key), _ in ordinary._source.view_bindings
                    if group == "daily_acquisition_commits"} == active
            request = next(iter(ordinary._source.headers.values()))["acquisition"]["request_id"]
            link = lake / "daily_acquisition_commits" / request[:2] / request
            reject_at_publication(tmp_path / "trial" / name, ordinary.check_admitted_inputs, link)
        with datasets.open_price_portfolio(roots, name, preview=False) as ordinary:
            reject_at_publication(tmp_path / "trial" / (name + "_build"), ordinary.check_admitted_inputs,
                                  lake / "daily_builds" / parent_build[:2] / parent_build)
    # A valid read must not attest a replacement installed immediately afterwards.
    receipt = lake / "pack_receipts" / parent[:2] / parent
    saved_receipt = receipt.with_suffix(".original")
    read = etf_handoff.read_pack_receipt

    def replace_after_read(data, version, **kw):
        result = read(data, version, **kw)
        if version == parent and not saved_receipt.exists():
            receipt.rename(saved_receipt)
            receipt.write_bytes(b"changed")
        return result

    try:
        with monkeypatch.context() as changed:
            changed.setattr(etf_handoff, "read_pack_receipt", replace_after_read)
            with pytest.raises((ValueError, OSError)):
                with datasets.open_price_portfolio(roots, "orchard", preview=False) as direct:
                    direct.check_admitted_inputs()
            assert saved_receipt.exists()
    finally:
        if saved_receipt.exists():
            saved_receipt.replace(receipt)
    assert not seen
    for first, baseline in zip((0, 8), expected, strict=True):
        seen.clear()
        checked.clear()
        reads.clear()
        for path, index in paths.items():
            info = path.stat()
            allowed = {index["footer"]: index["size"]}
            for day in days[first:135]:
                for field in ("open", "close", "suspended", "available_at", "status_available_at"):
                    left, right, _ = index["locations"][day][field]
                    allowed[left] = right
            spans[info.st_dev, info.st_ino] = allowed
        with no_payload(monkeypatch), datasets.open_price_portfolio(roots, "plum", preview=False) as view:
            refs = view._source.stored["plan"]["field_references"]
            assert list(view._source.receipts) == original_order
            assert view._record["projection_reference"] == original_proof
            assert len(refs) == 2 * len(six)
            expected_reads = Counter(("daily_versions", ref["version_id"]) for ref in refs)
            expected_reads.update(("pack_receipts", ref["receipt_id"]) for ref in refs)
            expected_reads.update(("pack_receipts", key) for key in (parent, view._record["version_id"]))
            assert reads == expected_reads
            window = view.for_scoring(days[first + 120], days[134])
            assert window.portfolio_layout() == "member_file"
            assert not seen
            assert window.portfolio_projection(expected_layout="member_file") == baseline
            assert seen == Counter(paths.keys())
            assert all(not pending for pending in spans.values())
            window.check_admitted_inputs()
            assert len(checked) == 1
            assert reads == expected_reads
            with pytest.raises(ValueError):
                window.portfolio_projection(end=days[135])
            pin = pins[six[0]]
            target = lake / "etf_indexes" / pin[:2] / pin if first else next(iter(paths))
            reject_at_publication(tmp_path / "trial" / str(first), window.check_admitted_inputs, target)
            assert seen == Counter(paths.keys())
    seen.clear()
    with no_payload(monkeypatch), datasets.open_price_portfolio(roots, "plum", preview=False) as view:
        assert view.portfolio_layout() == "member_file"
        read = datasets.read_build_manifest
        shared = datasets.shared_native_cycle_records

        def changed(lake):
            return [dict(r, coverage={}) if r.get("version_id") == parent else r for r in shared(lake)]

        with monkeypatch.context() as altered:
            altered.setattr(datasets, "shared_native_cycle_records", changed)
            with pytest.raises(ValueError, match="parent freeze"):
                view.portfolio_projection()
        with monkeypatch.context() as altered:
            altered.setattr(datasets, "read_build_manifest", lambda *a: dict(read(*a), source_id="f" * 64))
            with pytest.raises(ValueError, match="Build"):
                view.portfolio_projection()
        with pytest.raises(ValueError, match="layout changed"):
            view.portfolio_projection(expected_layout="frozen_columns")
        with pytest.raises(ValueError):
            view.portfolio_projection(symbols=["159985"])
        ref = view._source.stored["plan"]["field_references"][0]
        version, receipt = ref["version_id"], ref["receipt_id"]
        child = view._record["version_id"]
        request_id = view._source.headers[version]["acquisition"]["request_id"]
        witness = lake / "daily_acquisition_commits" / request_id[:2] / request_id
        moved = witness.with_suffix(".absent")
        witness.rename(moved)
        try:
            with pytest.raises((ValueError, OSError)):
                view.check_admitted_inputs()
        finally:
            moved.rename(witness)
    for target in (lake / "daily_versions" / version[:2] / version,
                   lake / "pack_receipts" / receipt[:2] / receipt,
                   lake / "pack_receipts" / parent[:2] / parent,
                   lake / "pack_receipts" / child[:2] / child,
                   lake / "daily_acquisitions" / request_id[:2] / request_id,
                   lake / "etf_layout_links" / parent[:2] / parent,
                   lake / "etf_indexes" / pins[six[0]][:2] / pins[six[0]]):
        # Reopen after each repair. A prior identity change must not mask a later fault.
        with no_payload(monkeypatch), datasets.open_price_portfolio(roots, "plum", preview=False) as view:
            assert view.portfolio_layout() == "member_file"
            raw = target.read_bytes()
            try:
                target.write_bytes(b"x" * len(raw))
                with pytest.raises((ValueError, OSError)):
                    view.portfolio_layout()
                if target.parent.parent.name in {"daily_versions", "pack_receipts", "daily_acquisitions"}:
                    with pytest.raises((ValueError, OSError)):
                        view.check_admitted_inputs()
            finally:
                target.write_bytes(raw)
            if target.parent.parent.name in {"daily_versions", "pack_receipts"}:
                with pytest.raises(ValueError, match="Changed admitted"):
                    view.check_admitted_inputs()
        assert not seen
    data_report(ws, capsys, "etf-dataset", "--name", "orchard", "--withdraw-source")
    with pytest.raises(ValueError), datasets.open_price_portfolio(roots, "plum", preview=False):
        pytest.fail("opened a revoked original")
    assert not seen
    assert len(transfers) == 13


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.usefixtures("isolated_market_roots")
def test_precision_predecessor_keeps_the_admitted_witnesses(tmp_path, capsys, platform, transfers, monkeypatch, managed_root):
    from test_v2_etf_history import END, START

    from prajna_core.data import acquisition
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

    ws = managed_root
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6], row[7:9] = ["2.0005"] * 4, ["1000", "2000"]

    transfers.amend = rounding
    legacy_daily(monkeypatch)
    normalize = acquisition.normalize_sdk
    with monkeypatch.context() as old:
        old.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
        first = history(ws, capsys, "--execute", "--personal-research", code=3)["etf_handoff_version"]
    parent = history(ws, capsys, "--offline", "--personal-research", "--replay-precision", first)["etf_handoff_version"]
    child = etf_handoff.publish_frozen_subset_reference(roots, ["511260"], DateRange(START, END), parent, lambda: None)
    plan = read_pack_receipt(roots.data, child)["plan"]
    version, = plan["versions"]
    prior = read_daily_version_header(roots.data, version)["acquisition"]["precision_replay_of"]
    request = read_daily_version_header(roots.data, prior)["acquisition"]["request_id"]
    lake = roots.data / "market_data"
    link = lake / "daily_acquisition_commits" / request[:2] / request
    assert (lake / "daily_acquisitions" / request[:2] / request).is_file()

    def admit():
        (_, headers, _), _, bindings = etf_handoff.read_migrated_view(roots, child, parent, lambda: None)
        return lambda: etf_handoff.check_view_bindings(roots, bindings, headers, plan)

    reject_at_publication(tmp_path / "trial" / "lost", admit(), link)
    link.unlink()
    check = admit()  # A fresh admission with one original witness is valid.
    check()
