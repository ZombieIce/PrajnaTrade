"""Compatibility for exact source revisions preserving legacy ETF behavior.

The report revision adds read-only evidence access; the cost-policy revision
adds an opt-in execution policy. The stock revision uses a separate frozen
universe while retaining the ETF defaults. Other runtime dependencies remain
checked; later source edits disable these exceptions.
"""

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_PRE_REPORT_EXPERIMENT = "877e75e115cf41a5705dd84a3662d2a7c384b80b73fac8077d8bd2a6e915f918"
PROGRESS_EXPERIMENT = "d3753fb747743174495af3bf89fc5e64cc6798b929ddc39b13ad1c27e9d8a733"
_COMPATIBLE_EXPERIMENTS = frozenset({
    PROGRESS_EXPERIMENT,
    "a9d3a3ffdc971d214e978639d11e7b1e5f248c241b0bc4f8b7346be40df0bf9d",
    "3d30832c2a4332bfefc67e826a493c2251d8ca16addffea10a6d77d1a4a4e337",
})

# Exact source-only transitions for ETF runs, verified against CLI artifacts
# from bcf337f and its integration parent c5c0517. Neither tuple admits a stock run.
_STOCK_RUNTIME = {
    "snapshot.py": "0a7387ffa83aa58804bf310c2a2aab378fb8c9e3c77d9544e5ff611b1a992a01",
    "experiment.py": "3de4d42a02ac11d664bd7483b03f9a1565e462903c005e83b5ccc2b10498da69",
    "decision_window.py": "4b6e074b6c5e09cb986e1207ac8635ee2a9b4feef609b34ed074f20ec62b4f63",
    "snapshot_baseline.py": "e1eeb9f15bb2a6d85ec6748bf2f282e124a502ec8fff57e697dc5a7e6ad55fb2",
}
_BEFORE_PURPOSE_RUNTIME = {
    **_STOCK_RUNTIME,
    "lot_execution.py": "107b28bcfeef1fe90b7c0b0aee273972e4e297abab5c4947b8e7790ba73d3a90",
}
# Purpose lots, frozen stock constraints, settlement and opening accounts are stock-only.
# Preserve ETF fingerprints from 2bd3dcf only for this exact integrated source.
_MERGED_STOCK_RUNTIME = {
    "snapshot.py": "c647278b25dcc223bb9dfb4f3a343e95c480b0c7566fccfa04b38ec8025c1e18",
    "experiment.py": "19e27e45b889e5b63a661c166f60f04e8576d3ac15eda5c9de1369fb65866b8b",
    "decision_window.py": "40087b90bb60786ef533bc2336bea9d62757669d870572b2512007d34a574e9c",
    "snapshot_baseline.py": "f0514efe5b94397c10ddc2f1d7ce5d6a602b8b997cdc8309b9dbb9075c9bca50",
    "lot_execution.py": "f48312eb9b6c044fa1e9d04e64ed21d64a36372dd81caef0af5d93d46e554268",
    "shadow.py": "9beba210baafc0a87e90ebdc98c8a0cc04d718404d3404ea2df95da061af6305",
    "stock_dividends.py": "59b53cc2f5281317c6d67588d75164ba573cc02300e34a9396e4b90a7198b105",
    "dividend_facts.py": "9f24694649e60a86b99b22209102b06174e569f68145f98b6a92c7150d005713",
    "stock_income.py": "fe0877ef41ef3087ce0d873c00acba73891d02dd2797d91ea73b2a0e8884fc08",
    "opening_account.py": "26e1d3ad32e9717be006fd27bc8a162197fb79545d96df757c38eb6bc0d24980",
}
_FORMAL_STOCK_RUNTIME = {
    **_MERGED_STOCK_RUNTIME,
    "experiment.py": "2ff50633de1f818117c2c91bc138f219d9f420a2be17e249ec570bd14360528a",
    "snapshot_baseline.py": "c5ad47d719608665492612ea6453d0c91b47a140797596069b66ad5cddc4f9dd",
    "stock_dividends.py": "b0665427d166fba90bcef46f2d62570251a4d56e63e9996266ef03b1b8e77062",
    "stock_income.py": "e9af41d9bb4b1cb24d544892b821416d3be68035e776de8969f117c3b1d8a03d",
}
_STOCK_DAILY_STATE_RUNTIME = {
    **_FORMAL_STOCK_RUNTIME,
    "snapshot_baseline.py": "b1c54bfa8839e081a2cf05f91ebfa4c89498f5d5676c585ad47f2c3c93ba96bb",
}
_STOCK_REVIEW_RUNTIME = {
    **_STOCK_DAILY_STATE_RUNTIME,
    "snapshot.py": "9ffc07c45f1f4ef634094ef4bbfa61aebfdbc75da687272c6b51df9a73ff70fd",
    "experiment.py": "8b6ca0a188af55414f36564c86148adfd4e0d027dbbd3bcbd15a371cab2b006d",
    "snapshot_baseline.py": "ae021ace6b326e104d23571f0157b13be492c1ffc21da5799a66d760e6190146",
    "shadow.py": "3d0b58f865cc4f051832f90e265ece3850f1ecf44ed7445079ab512bc56b18df",
    "stock_dividends.py": "049af3c861d287acf20032afdd1dc4e07b304f2a53c3b585374622b1ebec7555",
    "dividend_facts.py": "be900cd5574aac7f4d48085d671d53617446e5bb5f38aacc5f3dbbacc0059d6d",
    "opening_account.py": "4f90d30b63375c06f4f92f0d9e4b2b4439647fffd54775f3ee28162f5c879413",
    "stock_validation.py": "726b064870466b04ad0002d21444bcf343347c3e390499f175691fca7094334f",
    "research_loop.py": "fb1d17cb990a8e4020ba5fde2f9422964483ef89dfe8d8da60df5c8c7e88ff8f",
}
# The data replay Snapshot codec and term resolver changes are stock-only.
_STOCK_PIT_DATA_RUNTIME = {
    **_STOCK_REVIEW_RUNTIME,
    "snapshot.py": "07ee4d06eeafa4f801ccaf71242e502beb6c23ee934f8cb50a30af922fbd9976",
    "stock_dividends.py": "1f885687f87c5c2ce2c1d2b08aa0d0b1dfcdef80d391355dfdfb963b20c69dcd",
    "dividend_facts.py": "c0da3b968b143aab012d701ac23f7e4998184150acc18d7a008e28a5ec8f6713",
}
# Provider snapshots opt in to a stock-only sealed execution precheck.
_STOCK_MARKET_RUNTIME = {
    **_STOCK_PIT_DATA_RUNTIME,
    "snapshot.py": "b2aff7a74d1ae9adba0068ef174931184af571262821ac69fff470e4eb5f0016",
    "research_loop.py": "f862be2b57c7d5030c68727f4ae534215384aab817ed267eb61d0ed68b48d37e",
}
# The source-backed dividend and market precheck corrections are stock-only.
_STOCK_EVIDENCE_RUNTIME = {
    **_STOCK_MARKET_RUNTIME,
    "snapshot.py": "f86ba283ad2a17aa3e4bb3250f01184cae300b56c760994ba483b1d1cc4c279a",
    "stock_dividends.py": "4e6c51f44352a6ad2bf2a094bbe147d32c097e11a1b8f8b9b9efb60c8f6dad3f",
    "research_loop.py": "58791463e35a66a9e1212294b2229cc06f62e4d8b2601e401a8ef77c8650898e",
}
# The stock_pool asset_class contract only widens accepted pool metadata.
_ETF_POOL_RUNTIME = {
    **_STOCK_EVIDENCE_RUNTIME,
    "snapshot.py": "8372afb6e90ba9b91056b75feb9b1013b398dcbcf84a74879fe2fc0811965357",
}
# Custom ETF Shadow admission, settlement and valuation; the five-ETF path
# and default A-share execution are unchanged only for this exact tuple.
_ETF_SHADOW_RUNTIME = {
    **_ETF_POOL_RUNTIME,
    "experiment.py": "b9534901a4b4915861ed25512a53c14e9098d7e50440d9d4f80a4df4103c9185",
    "shadow.py": "51fb258859d6f66f6ed5f2f446e1893f83263c0e96e4c37eecc2f0bf726dac4a",
    "snapshot_baseline.py": "f6a35985e73782d345adec4472d008e547287923a7fee80f269c0fde559c8ab2",
    "opening_account.py": "f30948750af3bc81f49bc09567fc45bcff164a9eb9937d738302cb13d2567f0e",
    "stock_dividends.py": "a0a857d29895478c14949d666ff7b7f3aa8d15aa1b05ff084e9d903c74f63453",
    "valuation.py": "319382e2972ae144ddce1bad93066d6b091b0b59c1bb263ab0e9a095f005835d",
}
# Personal stock history is an explicit, non-sealable research view. Its
# clock, selection and account additions preserve the original formal paths.
# Admit only this reviewed source tuple, not arbitrary changes to these files.
_PERSONAL_STOCK_RUNTIME = {
    **_ETF_SHADOW_RUNTIME,
    "snapshot.py": "a49c30525bd3be00876631f95646665b68f0daf25e5b8810d0f6685c3b2f1f7e",
    "decision_window.py": "18437b54ba223e67699c4fed5d517470432b0c11b823426a49e6438542d5663b",
    "snapshot_baseline.py": "ca06cd7753f8d357b4ddcb1a08dc9a466471e038661a1d0bfd92c2c555fe1cf7",
    "lot_execution.py": "e84ea57543c2948fff9dab54e6b5149e5ff0103732c7e4b036af92e447a79604",
    "stock_dividends.py": "c3d2f4b628184c52ecd9b092a88cf30f32272e9751a334b3f3518e88163a4a58",
    "valuation.py": "b877248ec2ade0eccd84bee89043783798d59e798287a3bd333c3649b32e5d09",
}
_PRE_ETF_SHADOW_VALUATION = "481e54a7222bd3a2e8556071496c56f44248ba41417eddc0e658239868945a65"
_BEFORE_STOCK_EXECUTION = {
    "experiment.py": "31eec3070c2a0861fb66a2eeabc2c307e93ba7bad80fa1a8d76c51dd91fdaa7c",
    "decision_window.py": "e6ba957fdc2e0f5b2fbfc2b6a840d5b96f35d6d6ec8923d8a99d8fdd7ae08ce3",
    "snapshot_baseline.py": "55656e108aefe3a45799c9640cab917b5656aeb4b546c48af7378c6425c331f8",
}
_BEFORE_STOCK_SNAPSHOT = {
    **_BEFORE_STOCK_EXECUTION,
    "snapshot.py": "ffc302de86c1cc03772329434d8261784f06d1f4300407820cd631ffae7c6034",
    "experiment.py": PROGRESS_EXPERIMENT,
}


def experiment_runtime_source(source_hash: str) -> str:
    """Preserve the engine identity only for known compatible revisions."""
    return _PRE_REPORT_EXPERIMENT if source_hash in _COMPATIBLE_EXPERIMENTS else source_hash


def _source_hash(name: str) -> str:
    return hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()


def _pre_asset_class_dependencies(dependencies: dict[str, str]) -> dict[str, str]:
    """Keep the pre-asset_class stock identity for the exact source tuple adding that contract."""
    actual = {
        name: dependencies[name] if name in dependencies else _source_hash(name)
        for name in _ETF_SHADOW_RUNTIME
        if name != "lot_execution.py" or name in dependencies
    }
    if any(
        all(actual.get(name, digest) == digest for name, digest in expected.items())
        for expected in (_ETF_SHADOW_RUNTIME, _PERSONAL_STOCK_RUNTIME)
    ):
        return {
            name: _STOCK_EVIDENCE_RUNTIME.get(name, digest)
            if name != "valuation.py" else _PRE_ETF_SHADOW_VALUATION
            for name, digest in dependencies.items()
        }
    if all(actual.get(name, digest) == digest for name, digest in _ETF_POOL_RUNTIME.items()):
        return {**dependencies, "snapshot.py": _STOCK_EVIDENCE_RUNTIME["snapshot.py"]}
    return dependencies


def etf_runtime_dependencies(
    dependencies: dict[str, str], execution_rules: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Keep the predecessor's identity only for the verified ETF source tuple."""
    if "stock_universe" in (execution_rules or {}):
        return _pre_asset_class_dependencies(dependencies)
    actual = {
        name: dependencies[name] if name in dependencies else _source_hash(name)
        for name in _ETF_SHADOW_RUNTIME
        if name != "lot_execution.py" or name in dependencies
    }
    if not any(
        all(actual.get(name, digest) == digest for name, digest in expected.items())
        for expected in (
            _MERGED_STOCK_RUNTIME, _FORMAL_STOCK_RUNTIME, _STOCK_DAILY_STATE_RUNTIME,
            _STOCK_REVIEW_RUNTIME, _STOCK_PIT_DATA_RUNTIME, _STOCK_MARKET_RUNTIME,
            _STOCK_EVIDENCE_RUNTIME, _ETF_POOL_RUNTIME, _ETF_SHADOW_RUNTIME, _PERSONAL_STOCK_RUNTIME,
        )
    ):
        return dependencies
    # The personal-only transition preserves even components not remapped by
    # the older ETF aliases; reconstruct the immediate predecessor first.
    if all(actual.get(name, digest) == digest for name, digest in _PERSONAL_STOCK_RUNTIME.items()):
        dependencies = {name: _ETF_SHADOW_RUNTIME.get(name, digest) for name, digest in dependencies.items()}
    return {
        name: _BEFORE_PURPOSE_RUNTIME.get(name, digest)
        if name != "valuation.py" else _PRE_ETF_SHADOW_VALUATION
        for name, digest in dependencies.items()
    }


def pre_stock_dependencies(
    dependencies: dict[str, str], execution_rules: Mapping[str, Any] | None,
) -> tuple[dict[str, str], ...]:
    """Reconstruct verified predecessor ETF fingerprints without bypassing drift."""
    if "stock_universe" in (execution_rules or {}):
        return ()
    missing = etf_runtime_dependencies(
        {name: _source_hash(name) for name in _STOCK_RUNTIME if name not in dependencies},
        execution_rules,
    )
    actual_sources = {**missing, **dependencies}
    for name, digest in _STOCK_RUNTIME.items():
        if actual_sources[name] != digest:
            return ()
    return tuple(
        {name: previous.get(name, digest) for name, digest in dependencies.items()}
        for previous in (_BEFORE_STOCK_EXECUTION, _BEFORE_STOCK_SNAPSHOT)
    )
