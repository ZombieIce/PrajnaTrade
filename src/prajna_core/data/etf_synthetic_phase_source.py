"""Independent owner-bound synthetic phase source custody, never B1 authority."""

import os
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
from threading import get_ident

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.etf_forward_day_availability import (
    ConfirmedETFPhaseFactConflict,
    SyntheticClosingEvidence,
    SyntheticOpeningEvidence,
    SyntheticPhaseMissEvidence,
    phase_fields,
)
from prajna_core.data.etf_shadow_fixture import fixture_metadata, fixture_packet
from prajna_core.data.etf_shadow_forward_fixture import (
    decode_forward_drill_fixture_packet,
    forward_drill_fixture_projection,
)
from prajna_core.data.etf_shadow_observation_store import (
    day_object_name,
    observation_exists,
    observation_namespace,
    publish_observation,
    read_day_object,
    read_observation,
    source_object_name,
    withdrawal_object_name,
)
from prajna_core.data.etf_synthetic_closing_fixture import (
    CLOSING_FIXTURE_RECIPES,
    closing_packet,
    verified_closing_packet,
)
from prajna_core.data.etf_synthetic_phase_fixture import checked_opening_packet, opening_packet
from prajna_core.market.pit import observed_signal_cutoff, session_cutoff
from prajna_core.shadow.synthetic_forward_phase import (
    verified_synthetic_phase_account_in_custody,
    verified_synthetic_phase_state,
    verified_synthetic_phase_state_in_custody,
)
from prajna_core.workspace.setup import owner_workspace_reference

SYNTHETIC_OPENING_PURPOSE = "synthetic_forward_opening_only"
SYNTHETIC_CLOSING_PURPOSE = "synthetic_forward_closing_only"
SYNTHETIC_WARMUP_PURPOSE = "synthetic_forward_historical_warmup_only"
_ACTIVE = {}
_NAMESPACES = {SYNTHETIC_WARMUP_PURPOSE: "etf-shadow-phase-history",
               SYNTHETIC_OPENING_PURPOSE: "etf-shadow-phase-opening",
               SYNTHETIC_CLOSING_PURPOSE: "etf-shadow-phase-closing"}
_RECIPES = ("shadow-forward-drill-timely-v1", "shadow-forward-drill-halt-v1", "shadow-forward-drill-late-query-v1",
            "shadow-forward-drill-missing-query-v1", "shadow-forward-drill-late-receipt-v1")
_OPEN_REFS = {
    'shadow-forward-drill-timely-v1': '9e6bfe5643a908d5769d3d95bfb3953b41308c6a8f2f78ecd5c3f111d9cce62f',
    'shadow-forward-drill-halt-v1': 'be3cf22ca9f87e37077ab535676f696cba415afbb4fdf78ba3fe7f723c63ea63',
    'shadow-forward-drill-late-query-v1': '66a4b7be8f6c16bbb6dd0aae39a6ba4eb1488e9e01086c692e94c785d59c3580',
    'shadow-forward-drill-missing-query-v1': 'c2113437cbda50f655ea05a9b374d7d3dd8f58ed389c0af25c80b799130f2687',
    'shadow-forward-drill-late-receipt-v1': 'c346ac16da54ed28f7a43484ec021c4f9102b1db301ae3c642beea6169410be3',
    'shadow-forward-phase-late-opening-v1': 'f237f622ac1de02356e590cce4915efafa3cb5d1755f30132c119bf235fa9772',
    'shadow-forward-phase-missing-opening-v1': '08ec56bdb30564217ab22ebdfcd2c230a4846022e3784791866cd13268498bdb',
    'shadow-forward-phase-conflicting-opening-v1': '79220c7aa8a3f084285b5063bdf9d33f2de0521baf8bf51c5e1ebf003d25a4d4',
}
_CLOSE_REFS = {
    'shadow-forward-drill-timely-v1': 'a3858024d853cda8e7efe80d2e2f1b1a353546715f9934830ea8b0bad0ef4f7b',
    'shadow-forward-drill-halt-v1': '516bf0714eca95a165966326ed7cd54852c558702651810adf9f20be2469a452',
    'shadow-forward-drill-late-query-v1': '7ccd148c99388f876f861355475bc41c70bbcf908a35d712f4a7d6dd67ff716f',
    'shadow-forward-drill-missing-query-v1': 'f2d67014a246d7cf838f73e3d809150782bfd12eeeafa8901fb1e8cdbc803a5e',
    'shadow-forward-drill-late-receipt-v1': '67b783cbe3aee9c449061f40742cb690f156c1d7056c059b90704bfc68b570ae',
    'shadow-forward-phase-late-closing-v1': '37aa7fd9cd8c42a08bde299d8603acda22c6c5b909011e72d91acb217e87164c',
    'shadow-forward-phase-missing-closing-v1': '6134f274e5643de6b2023623d9e5bbcd7b4d14b2c829c65e8e9b1412f486c046',
    'shadow-forward-phase-closing-halt-v1': '306c5f1cdd9334450948aa7db81e8c99c144787cd0a90742f3a4de6283d7abd4',
    'shadow-forward-phase-conflicting-closing-v1': '318f538dfb91fe2543921b07e106d8d1ddabb1a481f2364fa0373991afd4d1d6',
}
_HISTORY_PREFIX_REFS = {
    'shadow-forward-drill-timely-v1': (
        '44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a',
        '69fec3ffb367de89a21e28c80aad4b2cabfbd5cc0a073eade6918ea4dbde6d8a',
        '26be35a40db7380eaf1c93a860b9bb58583964b1e8b7fd03633c12a8371f168e',
        '0177f19ff1eef4e3751a9a135eae3e809c4d10d9087c4bb6b6fd1f4477774952',
        '6b5e7b8f7e837ea62271e72ee39c4c601f1d8b8613e9497a777b9703cc943ec8',
        '577c5b07008ee3c3666e1885cafce77829a7ac4e3079aa45bd9639aa12aea790',
        '63cc69bbc4b7c1b0004d5b52eec5a1bf4642850e6b419bb0ea7af759d5dcb191',
        '6a2268757e48212174c92e78abf8dbf5767be4febf750169425f3dfc7ee0dfc3',
        '56953adbab48c0180d2a0d75fbb81e381ea63ab1c9f68ebb2e576cc077f415c4',
        '8d98bbc34f394933f52eff48c7ce566e73ba428765843283d8541068f2403602',
        'e04a71e629eb287091fca53b5b7d884a1e9b7c7a17912249d1558c7b005d5ae1',
        'edd24143e926aa65e1da176120383e04f1e50260e23f341e6917c20f3c1d5cd9',
        '45edaf9d12896cf91616872dc871104a79055f401ae36d297cccd5bbfa0bdd8a',
        '98f897d1998bea976b2c4c7211c6de5c490e6183588b7e8054c7acb92deb5393',
        '64306f92449f4694bdb555a6b47d3e42e3ce4eef1b7fd5ef43e8e046afa5e8df',
        '493cd53b46b4591d111e059f468b392329e30461cf2f3f5578a429d50b5ee69a',
        '79df48d8067ca6f88ebaf811ee721af0ea9c14627e97da30647d6dcc3187c7c5',
    ),
    'shadow-forward-drill-halt-v1': (
        '44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a',
        '73717a7a0112321cb44a88b4411ea18f996d7fdb266a112f54f32a127d3b7dcd',
        'f0ec265bb1746b9fb4a3a60de80f0d3088089a4d72b908e5b297165163c5d719',
        'c9062c5407a2a3996ae1d979bd5684c7f6d528bdd0d835b06a6c3673a945e8ef',
        'e21332475dad19ed08b96550c3672c774203336d8f816e396cb22b25ac055c1f',
        '730eced0af73005a8dd16d60d4075b62458ca3ca7b01248cda9ec3b8317afcc6',
        '2125447c45a394f065fe597e9e09787368af3f3defff7a29c96f9c3bf7b27e9e',
        'f07c311d0ad7009c5045834e11d79d1d4d101eea38c18c30b7acc6dce660d107',
        '0bac3d75cd260a74a8c71a6ab049dcd0b3f60d812bab773c348dab75bcb44c75',
        '078058f641fb39018f3044eb2f44235098c7499b863235ac098d104dcf7d684e',
        '082d1056ab057101d499e0b8d5a98c5febabf32c4be5d1817f77c764fabc64b7',
        'cb1e0f7c8acb1049bfa9083babd5935b5a292117e054150399b5b94457565906',
        'c9e31ec4dcad1f63cd8eb0cb1a4b7b1b71fe0b9ae56c84f508b9a873eaddc62b',
        '43ae436879929587cc8e78f2e79e5694cc13ae28a26db9c59d763d82ceaee8ca',
        '332a37567c36bf1ab187fd6f837642dfdc6a7591e88693201558b555cf58ce15',
        'bb96400f91e897b7a9b4e5c551af37d993c94212414eee3e7723424bcfe0b2bd',
        'b67d698058502bb2374f19d2fdf150c57724bb6b8f69c569cbb604afa13f6635',
    ),
    'shadow-forward-drill-late-query-v1': (
        '44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a',
        '129934f81726d40ce64be1e4c55c5272be3336264579eb05ee94938ea572ba81',
        '836ae0624678d6e9f2549468d56320126de213a33fa7024c2a61f644882a7b3a',
        'ae1b91bd0eebb53bc5c078489f042b09ed5d355f77a0f147114bcd800b1d7e27',
        '6e1eb103873850267edcdc0b05b3942b5b60d76435d877f0015ec7ef447480c9',
        '137ab805ab331abd1c54557ea557bf455fb4b02b30232191db4d70e3b1f906c5',
        'b03647c99e671bd3654d641679b0cd3a5e0e54b7f01e177020ca2e74083ebde3',
        'c914ea5250edff999c2e77c29996368e6977d32c45e4897481ca35a0f150e0d9',
        '6b181a9745f22a14e563dc7ed0526788fade98eafcabdad07fd28220c215c39d',
        '80b0d37205a6eb281154b644a566df2acfe62f86c1905dbb26abd66963aef2c8',
        'c7c92fdda02d2a29051aedb710b1eb1f0e999b0b0f9c73463f0c6cd14eecb86f',
        '49bb086369a6ea0a760b66422ff66f53c031f8ca1e7c33d3b2336261c7dabc47',
        '5865164421a014ecb5843686995aab9b64eaecdb48b2a2d4e1faa30eb35bd3da',
        '15c9121baf895faa0b8087bedf8c2f67f55f4d95a884db45b2b47b9c2fe1a5b1',
        'c6cda58f835010dd210f425f426d31badf2b541fb230e967f6d372339f0aa533',
        '293dcd03dc89098e920c1eead35473fdf55e63852788d522e31539485838e666',
        '34a5a475b8f582d2f14614167edd99fc8babf91c703ba7437fff7d94540575f7',
    ),
    'shadow-forward-drill-missing-query-v1': (
        '44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a',
        '99a5a440c6587096e8b3a61ee4730b77b87a86e61aae0bc38dbebd444045b896',
        'ae3996142165a73980a2abd56cbd29d2a13202c9de44430f14087a0dfef2d0b9',
        '5c4b5b47d44217b8630cd982bab367c894fcba85066f2adf87e23a2a15ab8b24',
        'ef7be03e5ef630ffdcf0aac7981e69ab0cd84de96d71533651a4f573e2248484',
        'ba908a225ac78c848847df896489733a194b0075c6dd8ace29d0811090974272',
        '670127931d39992b306a7d43b81350ad88c45c5c5df89d543362330dcf90229d',
        '946de277b9382b4584e2f584a5f1e37bd9cf352eef6aa532c196ff024dd8f44d',
        '7da69fd4d20a2daeabb6cb9a0658765eb9578888fbd1884c7abc564ead547829',
        '2e84d1c1b1b81ddb4244078f4ac6bc35ba5b484b61d1b6d281ef8178c3ee721b',
        'c452ce5094b70334cdab13ca8594cfebae715d6a02d9c1d7203588b129782b18',
        'de693759a2d5b7a2ff32851f578a319f0f7e761d5f463e429c9ab7777c10ac6f',
        'c78099cf214a8666eafa734e7741b728eb470565a79958a30e7075ab3fa86a5c',
        '7f1a37c2f8faf9d39401fd6427fccfcd26005743eaaf1b6937d3fc169c755be4',
        '09c4c5c811f607312d1d2274f177c5325a4652690753e0a4abb584025c61a838',
        '8b8c6c45e1d9cd347fa5c7bdab44f73287a7ab9cb663b874a2e21c19168fc0bb',
        'a864a82c38398ba096c1f030d7641d69588dab3e51253d33114a9bb505170356',
    ),
    'shadow-forward-drill-late-receipt-v1': (
        '44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a',
        '805c3b089055ad116aba88fc52d235ce502150ca59c27300e0b510d430f2af6d',
        '9311a884981336d3a275d00a974b2469e768d44a7e6f2f87eff5652e100556d4',
        '7a5dbadb965be0779c7af2b3b41b2e6b2833cfaaf797c0f88fcc138e96f57e53',
        'b31fffeedfd7a51c8f98a5cf08553222159355351dd6c7e668953ec8f7a66407',
        'b9d2daeff0384e42ab1e49f796bf413c908d0cf49f0195bfbabf1011a39f4bf3',
        'dec9beb902c195ca660fbc352644cc95e16d3cfb0011f7978331197bb37a3d65',
        'e4d5a9ded87911e44d7ae4ca737385f30139277b7703ec61de6207c72016b8bc',
        '23ac5c50f75dd8ccf7c9fcaf76fba89598b50430c6ffe37cfb0564b93d417471',
        '448ff5a5fa94eb90c70889b1d9a19a077ac2f585716c3239f69a23a453e3ec8d',
        'c057bd83066678afeab21dc84e1e1fb8b1799488169b0eb3ae21a229dfa04f90',
        'ca67854f46831a2eca33a5cb306a6172e72f316e1e21f73714b5a5836b737184',
        '8ff55071a9de721e84c5e05e6ea20a8f549db173fd2d077df962781322f2066a',
        '4ec460196f6017fe46e641234105451eec865273d679543a86c86714deafcb74',
        'fc5d452ccc0539ba67945b4c873e707d4e1234d48f9fe288b2c8ed7444e328cc',
        '97e8c9433655536b679d0913bbfc401a7fcecd91f2add0ef7e5499404c61bc47',
        '36b4b7ecd3ff239b66a662da1e0a0ca57c03e1e0eac92c6c1ec6f9b6fe22ba5e',
    ),
}


def _fixture_recipe(recipe):
    if recipe.startswith("shadow-forward-phase-"):
        return "shadow-replay-timely-v1"
    return recipe.replace("shadow-forward-drill-", "shadow-replay-")


def _metadata(purpose, recipe, covered_dates):
    allowed = {SYNTHETIC_OPENING_PURPOSE: (*_RECIPES, "shadow-forward-phase-late-opening-v1", "shadow-forward-phase-missing-opening-v1", "shadow-forward-phase-conflicting-opening-v1"),
               SYNTHETIC_WARMUP_PURPOSE: _RECIPES, SYNTHETIC_CLOSING_PURPOSE: CLOSING_FIXTURE_RECIPES}
    if purpose not in allowed or recipe not in allowed[purpose]:
        raise ValueError("Unknown independent synthetic phase source recipe or purpose")
    inner = _fixture_recipe(recipe)
    meta = fixture_metadata(inner)
    if (not isinstance(covered_dates, list) or covered_dates != meta["calendar"][:len(covered_dates)]
            or purpose != SYNTHETIC_WARMUP_PURPOSE and covered_dates != meta["calendar"]):
        raise ValueError("Expected exact covered source dates, not a wider historical body")
    fields = {SYNTHETIC_OPENING_PURPOSE: list(phase_fields("opening")),
              SYNTHETIC_CLOSING_PURPOSE: list(phase_fields("closing")), SYNTHETIC_WARMUP_PURPOSE: meta["fields"]}
    return {**meta, "scope": "synthetic_shadow_phase_source_v1", "purpose": purpose, "mode": "forward_drill",
            "actual_forward": False, "recipe": recipe, "fixture_recipe": inner, "covered_dates": covered_dates,
            "fields": fields[purpose]}


def _history_packet(metadata, day):
    return {"scope": "synthetic_shadow_forward_drill_day_v1", "data_kind": "synthetic", "mode": "forward_drill",
            "recipe": metadata["recipe"], "packet": fixture_packet(metadata["fixture_recipe"], day)}


def _binding(roots, identity, approval):
    from prajna_core.data.etf_personal_dataset import require_active_personal_validation_reference
    from prajna_core.governance.named_validation import verified_personal_named_release

    if (identity.get("scope"), identity.get("mode"), identity.get("data_kind"), identity.get("validation_mode")) != (
            "named_synthetic_forward_drill_account_v1", "forward_drill", "synthetic", "personal_validation"):
        raise ValueError("Independent synthetic phase source cannot use real or ordinary account")
    release, bundle, report = verified_personal_named_release(roots, identity["release_id"])
    require_active_personal_validation_reference(roots, bundle["named_reference"])
    candidate = bundle["candidate"]
    rules = candidate["execution_rules"]
    expected = {"release_id": release.release_id, "candidate_digest": release.candidate_digest,
                "validation_receipt_id": release.validation_receipt_id, "strategy_id": bundle["strategy_id"],
                "strategy_identity": candidate["strategy_code_identity"], "account_roles": rules["account_roles"],
                "cost_rules": candidate["cost_rules"], "clock": rules["clock"], "warmup_sessions": rules["warmup_sessions"],
                "source_reference_digest": digest(bundle["named_reference"]), "validation_scoring_sessions": report["scoring_sessions"]}
    if (release.data_kind != "synthetic" or any(identity.get(k) != v for k, v in expected.items())
            or approval.get("purpose") != "synthetic_forward_drill_account_only"
            or not datetime.fromisoformat(approval["approved_at"]) <= datetime.now(UTC) < datetime.fromisoformat(approval["expires_at"])):
        raise ValueError("Current synthetic phase release, identity or account approval differs")
    return {**{k: identity[k] for k in ("account_id", "release_id", "candidate_digest", "validation_receipt_id")},
            "account_approval_id": approval["id"], "account_identity_digest": digest(identity),
            "account_approval_digest": digest(approval), "workspace_ref": owner_workspace_reference(roots), "owner_uid": os.geteuid()}, bundle["named_reference"]


def _reference(source, key, identity):
    metadata = source["metadata"]
    return {"scope": "named_synthetic_phase_source_reference_v1", "purpose": metadata["purpose"], "data_kind": "synthetic",
            "mode": "forward_drill", "actual_forward": False, "source_digest": key, "source_metadata_digest": digest(metadata),
            "calendar": metadata["calendar"], "calendar_digest": digest(metadata["calendar"]), "covered_dates": metadata["covered_dates"],
            "fields": metadata["fields"], "symbols": metadata["symbols"], "warmup_sessions": identity["warmup_sessions"], **source["binding"]}


def _expected_refs(metadata):
    recipe, count = metadata["recipe"], len(metadata["covered_dates"])
    purpose = metadata["purpose"]
    if purpose == SYNTHETIC_OPENING_PURPOSE:
        return _OPEN_REFS[recipe]
    if purpose == SYNTHETIC_CLOSING_PURPOSE:
        return _CLOSE_REFS[recipe]
    if purpose == SYNTHETIC_WARMUP_PURPOSE:
        return _HISTORY_PREFIX_REFS[recipe][count]
    raise ValueError("Unknown independent synthetic phase purpose")


def _manifest(fd, key, owner, purpose, binding=None, *, allow_withdrawn=False):
    if not allow_withdrawn and observation_exists(fd, withdrawal_object_name(key)):
        raise ValueError("Independent synthetic phase source withdrawn")
    source = read_observation(fd, source_object_name(key))
    metadata = source["metadata"]
    if (digest(source) != key or set(source) != {"scope", "binding", "metadata", "day_refs"}
            or source["scope"] != "named_shadow_phase_source_v1" or source["binding"]["workspace_ref"] != owner
            or source["binding"]["owner_uid"] != os.geteuid()
            or metadata != _metadata(purpose, metadata["recipe"], metadata["covered_dates"])
            or set(source["day_refs"]) != set(metadata["covered_dates"]) or digest(source["day_refs"]) != _expected_refs(metadata)
            or binding is not None and source["binding"] != binding):
        raise ValueError("Synthetic phase source owner, scope or exact fixed references differ")
    os.fsync(fd)
    return source


def prepare_synthetic_phase_source(roots, identity, approval, *, purpose, recipe, confirm):
    """Prepare only the actual account's fixed invented prefix; never issue a grant."""
    if confirm is not True:
        raise ValueError("Explicit independent synthetic phase source preparation required")
    binding, _ = _binding(roots, identity, approval)
    baseline = verified_synthetic_phase_account_in_custody(roots, identity, approval)
    if baseline[:2] != (identity, approval):
        raise ValueError("Phase preparation differs from actual current synthetic account approval")
    base = fixture_metadata(_fixture_recipe(recipe))
    calendar = base["calendar"]
    count = identity["warmup_sessions"]
    prior = list(baseline[2])
    if (identity["clock"] != base["clock"] or identity["account_roles"]["candidate"]["members"] != base["symbols"]
            or identity["validation_scoring_sessions"][-1] >= calendar[0] or count + len(prior) >= len(calendar)
            or prior != calendar[count:count+len(prior)]):
        raise ValueError("Independent synthetic phase calendar/prior prefix differs")
    covered = calendar[:count+len(prior)] if purpose == SYNTHETIC_WARMUP_PURPOSE else calendar
    metadata = _metadata(purpose, recipe, covered)
    with observation_namespace(roots, write=True, namespace=_NAMESPACES[purpose]) as (fd, owner, current):
        if owner != binding["workspace_ref"]:
            raise ValueError("Synthetic phase source owner changed")
        refs = {}
        for day in covered:
            if verified_synthetic_phase_account_in_custody(roots, identity, approval) != baseline:
                raise ValueError("Synthetic account changed before source preparation")
            current()
            builders = {SYNTHETIC_OPENING_PURPOSE: opening_packet, SYNTHETIC_CLOSING_PURPOSE: closing_packet,
                        SYNTHETIC_WARMUP_PURPOSE: _history_packet}
            packet = builders[purpose](metadata, day)
            key = digest(packet)
            publish_observation(fd, day_object_name(key), packet)
            refs[day] = key
        if digest(refs) != _expected_refs(metadata):
            raise ValueError("Prepared synthetic phase references differ from fixed fixture")
        body = {"scope": "named_shadow_phase_source_v1", "binding": binding, "metadata": metadata, "day_refs": refs}
        key = digest(body)
        if observation_exists(fd, withdrawal_object_name(key)):
            raise ValueError("Withdrawn synthetic phase source cannot be republished")
        current()
        if verified_synthetic_phase_account_in_custody(roots, identity, approval) != baseline:
            raise ValueError("Synthetic account changed during phase source preparation")
        publish_observation(fd, source_object_name(key), body)
        return _reference(body, key, identity)


def withdraw_synthetic_phase_source(roots, source_digest, *, purpose, confirm):
    if confirm is not True or purpose not in _NAMESPACES:
        raise ValueError("Explicit independent synthetic phase source withdrawal required")
    with observation_namespace(roots, write=True, namespace=_NAMESPACES[purpose]) as (fd, owner, current):
        _manifest(fd, source_digest, owner, purpose, allow_withdrawn=True)
        if not observation_exists(fd, withdrawal_object_name(source_digest)):
            current()
            publish_observation(fd, withdrawal_object_name(source_digest), {"source_digest": source_digest, "owner": owner,
                                "withdrawn_at": datetime.now(UTC).isoformat()})
    return {"status": "withdrawn", "source_digest": source_digest, "purpose": purpose, "actual_forward": False}



def require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint, *, opening_evidence=None,
                                                  history_projection_digest=None, closing_evidence=None, miss_evidence=None):
    """An issued same-thread source checkpoint, and optionally its decoded proof."""
    live = _ACTIVE.get(checkpoint)
    if live is None or live["custody"] != (roots, get_ident(), digest(reference)):
        raise ValueError("Expected the actual live synthetic phase source checkpoint")
    checkpoint()
    if opening_evidence is not None:
        evidence = opening_evidence
        expected = {"scope": "named_synthetic_forward_opening_evidence_v1", "purpose": SYNTHETIC_OPENING_PURPOSE,
                    "data_kind": "synthetic", "actual_forward": False, "account_identity_digest": reference["account_identity_digest"],
                    "account_approval_digest": reference["account_approval_digest"], "source_digest": reference["source_digest"],
                    "source_metadata_digest": reference["source_metadata_digest"], "source_reference_digest": digest(reference),
                    "calendar_digest": reference["calendar_digest"]}
        if (not isinstance(evidence, dict) or any(evidence.get(k) != v for k, v in expected.items())
                or live["opening"] != digest(evidence)
                or digest(evidence.get("facts")) != evidence.get("facts_digest")):
            raise ValueError("Opening evidence is not the actual same-lease decoded source proof")
    if closing_evidence is not None:
        evidence = closing_evidence
        expected = {"scope": "named_synthetic_forward_closing_evidence_v1", "purpose": SYNTHETIC_CLOSING_PURPOSE,
                    "data_kind": "synthetic", "actual_forward": False, "account_identity_digest": reference["account_identity_digest"],
                    "account_approval_digest": reference["account_approval_digest"], "source_digest": reference["source_digest"],
                    "source_metadata_digest": reference["source_metadata_digest"], "source_reference_digest": digest(reference),
                    "calendar_digest": reference["calendar_digest"]}
        if (not isinstance(evidence, dict) or any(evidence.get(k) != v for k, v in expected.items())
                or live["closing"] != digest(evidence)
                or digest(evidence.get("facts")) != evidence.get("facts_digest")):
            raise ValueError("Closing evidence is not the actual same-lease decoded source proof")
    if miss_evidence is not None:
        expected = {"scope": "named_synthetic_forward_phase_miss_evidence_v1", "purpose": reference["purpose"],
                    "data_kind": "synthetic", "actual_forward": False, "terminal": True,
                    "account_identity_digest": reference["account_identity_digest"],
                    "account_approval_digest": reference["account_approval_digest"], "source_digest": reference["source_digest"],
                    "source_metadata_digest": reference["source_metadata_digest"], "source_reference_digest": digest(reference),
                    "calendar_digest": reference["calendar_digest"]}
        if (not isinstance(miss_evidence, dict) or any(miss_evidence.get(k) != v for k, v in expected.items())
                or live["miss"] != digest(miss_evidence)):
            raise ValueError("Miss evidence is not the actual same-lease decoded source proof")
    if history_projection_digest is not None and live["history"] != history_projection_digest:
        raise ValueError("Historical projection is not the actual same-lease decoded source proof")


@contextmanager
def _open_source_custody(roots, identity, approval, *, purpose, source_digest):
    """Internal actual source lock; decoder handles never leave this module."""
    if purpose not in _NAMESPACES:
        raise ValueError("Unknown independent synthetic phase purpose")
    from prajna_core.data.etf_personal_dataset import require_active_personal_validation_reference

    binding, validation_reference = _binding(roots, identity, approval)
    key = sha256_text(source_digest, "independent synthetic phase source")
    with observation_namespace(roots, namespace=_NAMESPACES[purpose]) as (fd, owner, current):
        source = _manifest(fd, key, owner, purpose, binding)
        reference = _reference(source, key, identity)
        thread, seen, live = get_ident(), set(), True

        def checkpoint():
            if not live or get_ident() != thread:
                raise ValueError("Synthetic phase source is not live on its owning thread")
            require_active_personal_validation_reference(roots, validation_reference)
            current()
            if datetime.fromisoformat(approval["expires_at"]) <= datetime.now(UTC) or _manifest(fd, key, owner, purpose, binding) != source:
                raise ValueError("Synthetic phase source or approval changed")
            for ref in sorted(seen):
                read_day_object(fd, ref)
            current()
            require_active_personal_validation_reference(roots, validation_reference)

        def read_exact(day):
            checkpoint()
            if day not in source["day_refs"]:
                raise ValueError("Independent synthetic phase body outside covered dates")
            ref = source["day_refs"][day]
            packet = read_day_object(fd, ref)
            seen.add(ref)
            checkpoint()
            return deepcopy(source["metadata"]), packet, ref

        def opening_facts(day):
            if purpose != SYNTHETIC_OPENING_PURPOSE:
                raise ValueError("Historical source has no opening phase authority")
            metadata, packet, ref = read_exact(day)
            try:
                result = checked_opening_packet(metadata, day, packet, ref)
            except ConfirmedETFPhaseFactConflict as error:
                checkpoint()
                return (), (), (), ref, error
            checkpoint()
            return (*result, ref, None)

        def closing_facts(day):
            if purpose != SYNTHETIC_CLOSING_PURPOSE:
                raise ValueError("Non-closing source has no closing phase authority")
            metadata, packet, ref = read_exact(day)
            try:
                result = verified_closing_packet(metadata, day, packet, ref)
            except ConfirmedETFPhaseFactConflict as error:
                checkpoint()
                return (), (), (), (), ref, error
            checkpoint()
            return (*result, ref, None)

        history_rows = {}

        def history_day(day):
            if purpose != SYNTHETIC_WARMUP_PURPOSE or day not in reference["covered_dates"]:
                raise ValueError("Independent historical day outside exact covered prefix")
            metadata, packet, ref = read_exact(day)
            row, _ = decode_forward_drill_fixture_packet(metadata, day, packet, ref, key)
            if row["status"] != "ready":
                raise ValueError("Independent synthetic historical prefix input unavailable")
            if history_rows.setdefault(day, (row, ref)) != (row, ref):
                raise ValueError("Historical observation differs during phase source custody")

        def historical_projection(warmup, prior):
            checkpoint()
            dates = [*warmup, *prior]
            if (purpose != SYNTHETIC_WARMUP_PURPOSE or dates != reference["covered_dates"]
                    or set(history_rows) != set(dates)):
                raise ValueError("Historical source body does not match the exact covered prefix")
            rows, refs = [history_rows[day][0] for day in dates], {day: history_rows[day][1] for day in dates}
            projection = forward_drill_fixture_projection(source["metadata"], key, warmup, prior, *rows)
            checkpoint()
            return projection, refs

        # The decoder handles belong only to the private context. Public
        # metadata and checked-body wrappers expose no raw handle.
        checkpoint()
        _ACTIVE[checkpoint] = {"custody": (roots, thread, digest(reference)), "metadata_only": False, "opening": None,
                               "history": None, "closing": None, "miss": None, "history_close_context": None, "history_last_prices": None, "rolling_context": None, "body_context": None}
        try:
            yield deepcopy(reference), checkpoint, opening_facts, history_day, historical_projection, closing_facts
        finally:
            live = False
            _ACTIVE.pop(checkpoint, None)


@contextmanager
def open_synthetic_phase_source_lease(roots, identity, approval, *, purpose, source_digest):
    """Metadata/source-only checkpoint; cannot read or register any body proof."""
    with _open_source_custody(roots, identity, approval, purpose=purpose, source_digest=source_digest) as (reference, checkpoint, _, _, _, _):
        _ACTIVE[checkpoint]["metadata_only"] = True
        yield reference, checkpoint


def _current(roots, identity, approval, purpose):
    return deepcopy(verified_synthetic_phase_state_in_custody(roots, identity, approval, purpose=purpose))


def _match(activation, state, grant, actual_reference, reference, identity, approval, *, new_opening):
    purpose = reference["purpose"]
    exact = {"scope": "named_synthetic_forward_phase_data_grant_v1", "purpose": purpose, "data_kind": "synthetic",
             "actual_forward": False, "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
             "source_digest": reference["source_digest"], "source_reference_digest": digest(reference)}
    if (actual_reference != reference or set(grant) != set(exact) | {"data_authorization_id", "approved_by", "approved_at", "expires_at", "confirmation_id"}
            or any(grant[k] != v for k, v in exact.items())
            or not datetime.fromisoformat(grant["approved_at"]) <= datetime.now(UTC) < datetime.fromisoformat(grant["expires_at"])):
        raise ValueError("No current exact independent synthetic phase Data grant")
    labels = {SYNTHETIC_OPENING_PURPOSE: "forward", SYNTHETIC_CLOSING_PURPOSE: "closing", SYNTHETIC_WARMUP_PURPOSE: "historical"}
    label = labels[purpose]
    if (activation["scope"] != "named_synthetic_forward_drill_activation_v1"
            or activation["purpose"] != "synthetic_forward_drill_activation_only"
            or activation["data_kind"] != "synthetic" or activation["actual_forward"] is not False
            or activation["account_identity_digest"] != digest(identity) or activation["account_approval_digest"] != digest(approval)
            or activation[f"{label}_grant_digest"] != digest(grant)
            or activation[f"{label}_source_reference_digest"] != digest(reference)
            or activation["calendar_digest"] != reference["calendar_digest"]
            or activation["confirmation_id"] != grant["confirmation_id"]
            or new_opening and state["opening"] is not None):
        raise ValueError("No current compatible activated synthetic opening state")


def rolling_window(calendar, completed_day, count):
    """Exact next session and its N-day prefix, independent of any caller dates."""
    if type(count) is not int or count <= 0 or completed_day not in calendar:
        raise ValueError("Invalid rolling window calendar or warmup count")
    index = calendar.index(completed_day) + 1
    if index < count or index >= len(calendar):
        raise ValueError("No next complete rolling window in independent calendar")
    return calendar[index], calendar[index-count:index]


def _target(identity, activation, state, reference):
    warmup, dates = activation["initial_warmup"], list(state["dates"])
    calendar = reference["calendar"]
    count = identity["warmup_sessions"]
    first_index = calendar.index(activation["first_forward_day"])
    index = count + len(dates)
    if (warmup != calendar[:count] or dates != calendar[count:index] or first_index < count
            or index < first_index or index >= len(calendar)
            or state["target_day"] != calendar[index] or state["last_complete_day"] != (dates[-1] if dates else None)):
        raise ValueError("Opening state is not exact next independent calendar day")
    if reference["purpose"] == SYNTHETIC_WARMUP_PURPOSE and reference["covered_dates"] != calendar[:first_index]:
        raise ValueError("Historical source no longer binds the immutable initial coverage")
    if index == first_index:
        if state["head"] != activation["prior_head"]:
            raise ValueError("Initial opening head differs from immutable activation")
        return calendar[index], warmup, dates
    if index != first_index + 1:
        raise ValueError("Only the immediately following synthetic session is supported")
    next_day, window = rolling_window(calendar, dates[-1], count)
    return next_day, window[:-1], window[-1:]


def _archived_rolling_projection(identity, approval, activation, state, reference, warmup, prior):
    """Consume actual B1 sealed D archive; no historical or forward source read."""
    last_open, last_close = state.get("last_opening"), state.get("last_closing")
    if not last_open or not last_close or len(prior) != 1 or prior[0] != activation["first_forward_day"]:
        raise ValueError("Missing immutable first-day forward archive")
    day = prior[0]
    archive = last_close.get("history_archive")
    if (not isinstance(archive, dict) or digest(archive) != last_open["history_projection_digest"]
            or digest(archive) != last_close["history_projection_digest"]
            or archive["source_digest"] != reference["source_digest"]
            or archive["warmup"] + archive["dev_calendar"] != reference["covered_dates"]
            or last_open["day"] != day or last_close["day"] != day
            or last_close["complete_head"] != state["head"]
            or last_close["opening_record_digest"] != digest(last_open)
            or last_close["opening_evidence_digest"] != digest(last_open["opening_evidence"])
            or last_close["closing_evidence_digest"] != digest(last_close["closing_evidence"])):
        raise ValueError("Immutable historical/forward archive differs from actual completed head")
    expected = {"account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                "activation_digest": digest(activation), "day": day, "prior_head": activation["prior_head"],
                "calendar_digest": reference["calendar_digest"], "data_kind": "synthetic", "actual_forward": False}
    facts, closing = last_open["opening_evidence"], last_close["closing_evidence"]
    for evidence, label, purpose in ((facts, "forward", SYNTHETIC_OPENING_PURPOSE),
                                     (closing, "closing", SYNTHETIC_CLOSING_PURPOSE)):
        if (any(evidence.get(k) != v for k, v in expected.items()) or evidence["purpose"] != purpose
                or evidence["grant_digest"] != activation[f"{label}_grant_digest"]
                or evidence["source_reference_digest"] != activation[f"{label}_source_reference_digest"]
                or digest(evidence["facts"]) != evidence["facts_digest"]):
            raise ValueError("Archived forward facts have wrong account/day/source/grant")
    if (closing["opening_record_digest"] != digest(last_open)
            or closing["opening_evidence_digest"] != digest(facts)):
        raise ValueError("Archived closing facts differ from settled opening")
    if archive["selection"]["symbols"] != reference["symbols"] or archive["selection"]["fields"] != reference["fields"]:
        raise ValueError("Archived historical scope differs from fixed grant")
    rows = [row for row in archive["observations"] if row["session"] in warmup]
    gaps = [gap for gap in archive["gaps"] if gap["session"] in warmup]
    events = [event for event in archive.get("share_events", []) if event["effective_date"] in warmup]
    open_events = {f["symbol"]: f["value"] for f in facts["facts"] if f["field"] == "share_event_coverage"}
    close_events = {f["symbol"]: f["value"] for f in closing["facts"] if f["field"] == "share_event_coverage"}
    if open_events != close_events or set(open_events) != set(reference["symbols"]):
        raise ValueError("Archived opening and closing event coverage differs")
    for values in open_events.values():
        events.extend(values)
    for evidence, phase in ((facts, "opening"), (closing, "closing")):
        cells = {(f["symbol"], f["field"]): f for f in evidence["facts"]}
        if len(cells) != len(evidence["facts"]) or set(cells) != {
                (symbol, field) for symbol in reference["symbols"] for field in phase_fields(phase)}:
            raise ValueError("Incomplete archived forward phase facts")
        for fact in cells.values():
            field = fact["field"]
            if fact["session"] != day:
                raise ValueError("Archived forward fact crosses the committed day")
            if field in ("share_event_coverage", "previous_close") or fact["value"] is None:
                continue
            rows.append({"session": day, "symbol": fact["symbol"], "field": field, "unit": fact["unit"],
                         "value": fact["value"], "record_id": fact["fact_digest"], "grade": "L1",
                         "effective_at": fact["effective_at"], "release": {"upper": fact["queryable_observed_by"]}})
    return {**archive, "warmup": warmup, "dev_calendar": prior, "observations": rows, "gaps": gaps, "share_events": events}



class SyntheticPhaseInputUnavailable(ValueError):
    """Confirmed fixed-source cutoff failure; never a technical or authorization error."""
    def __init__(self, evidence):
        super().__init__(evidence.reason_zh)
        self.evidence = evidence
        self.reason = evidence.reason_zh
        self.phase = evidence.phase
        self.missing_fields = evidence.missing_fields
        self.late_fields = evidence.late_fields
        self.conflict_fields = evidence.conflict_fields


class SyntheticClosingUnavailable(SyntheticPhaseInputUnavailable):
    """Confirmed closing cutoff or valuation input failure."""


def _body_context(activation, state, phase):
    return digest(activation), state["head"], state["target_day"], phase


def _require_current_body_context(checkpoint, activation, state, phase):
    # Same-module guard: reject a prior target's high lease before checkpoint
    # can revisit any previously seen packets. Metadata-only has no context.
    context = _ACTIVE[checkpoint]["body_context"]
    if context is not None and context != _body_context(activation, state, phase):
        raise ValueError("Synthetic phase source body lease belongs to another target or stage")


def _checked_closing_state(roots, identity, approval, current):
    activation, state, _, _ = current
    opening = state.get("opening")
    if not opening or state.get("closing"):
        raise ValueError("Closing requires a new three-purpose activation with immutable opening and no closing")
    confirmations, history = set(), None
    for purpose in (SYNTHETIC_WARMUP_PURPOSE, SYNTHETIC_OPENING_PURPOSE, SYNTHETIC_CLOSING_PURPOSE):
        other = _current(roots, identity, approval, purpose)
        if other[:2] != current[:2]:
            raise ValueError("Synthetic phase state differs across current independent permissions")
        _, _, grant, ref = other
        _match(*other, ref, identity, approval, new_opening=False)
        custody = (roots, get_ident(), digest(ref))
        live = [cp for cp, record in _ACTIVE.items() if record["custody"] == custody]
        if len(live) != 1:
            raise ValueError("Closing requires actual current custody of all three independent sources")
        # Closing must not turn a previously decoded opening lease into
        # a second body read via its source checkpoint's seen-packet audit.
        if purpose == SYNTHETIC_OPENING_PURPOSE and not _ACTIVE[live[0]]["metadata_only"]:
            raise ValueError("Closing requires a metadata-only opening source lease")
        _require_current_body_context(live[0], activation, state, "closing")
        require_live_synthetic_phase_source_checkpoint(roots, ref, live[0])
        confirmations.add(grant["confirmation_id"])
        if purpose == SYNTHETIC_WARMUP_PURPOSE:
            history = _ACTIVE[live[0]]
        if purpose == SYNTHETIC_OPENING_PURPOSE:
            day, _, _ = _target(identity, activation, state, ref)
            expected = {"scope": "named_synthetic_forward_opening_record_v1", "purpose": purpose,
                "data_kind": "synthetic", "actual_forward": False, "day": day, "phase": "opening",
                "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                "activation_digest": digest(activation), "prior_head": state["head"],
                "calendar_digest": ref["calendar_digest"], "source_digest": ref["source_digest"],
                "source_reference_digest": digest(ref), "grant_digest": digest(grant)}
            if (any(opening.get(k) != v for k, v in expected.items())
                    or opening["opening_evidence_digest"] != digest(opening["opening_evidence"])
                    or opening["facts_digest"] != opening["opening_evidence"]["facts_digest"]
                    or opening["facts_digest"] != digest(opening["opening_evidence"]["facts"])):
                raise ValueError("Immutable opening evidence does not bind the current closing account/source/grant")

    if len(confirmations) != 1 or not next(iter(confirmations)):
        raise ValueError("Closing grants do not belong to the same explicit confirmation")
    return history


def _rolling_custody(roots, identity, approval, current):
    """All original source rights still held; prior forward packets are never read."""
    history = None
    activation, state = current[:2]
    phase = "closing" if state["opening"] else "opening"
    for purpose in (SYNTHETIC_WARMUP_PURPOSE, SYNTHETIC_OPENING_PURPOSE, SYNTHETIC_CLOSING_PURPOSE):
        other = _current(roots, identity, approval, purpose)
        if other[:2] != current[:2]:
            raise ValueError("Rolling archive state differs across source permissions")
        ref = other[3]
        _match(*other, ref, identity, approval, new_opening=False)
        live = [cp for cp, record in _ACTIVE.items() if record["custody"] == (roots, get_ident(), digest(ref))]
        if len(live) != 1:
            raise ValueError("Rolling input requires actual current custody of all three sources")
        _require_current_body_context(live[0], activation, state, phase)
        require_live_synthetic_phase_source_checkpoint(roots, ref, live[0])
        if purpose == SYNTHETIC_WARMUP_PURPOSE:
            history = _ACTIVE[live[0]]
    return history


@contextmanager
def open_synthetic_phase_data_lease(roots, identity, approval, *, purpose, source_digest):
    """Same actual source checkpoint plus B1-backed narrow body read methods.

    Must be entered within A current custody, before any held write transaction.
    The returned checkpoint is the actual low-level registered object. Its
    final source-only invocation does not recursively read B1's account lock.
    """
    with _open_source_custody(roots, identity, approval, purpose=purpose, source_digest=source_digest) as (
            reference, checkpoint, read_opening, read_history_day, seal_history, read_closing):
        def checked_state(phase="opening", *, asserted_day=None, asserted_dates=None):
            current = _current(roots, identity, approval, purpose)
            _match(*current, reference, identity, approval, new_opening=phase == "opening")
            activation, state = current[:2]
            # Bind the actual target and phase before a source checkpoint can
            # reread seen body packets. This also rejects stale high leases.
            day, warmup, prior = _target(identity, activation, state, reference)
            if phase not in ("opening", "closing") or phase == "closing" and not state["opening"]:
                raise ValueError("No matching current synthetic phase state")
            if asserted_day is not None and asserted_day != day:
                raise ValueError("Asserted opening day differs from current activated account head" if phase == "opening"
                                 else "Asserted closing day differs from the actual committed opening")
            if asserted_dates is not None and list(asserted_dates) != [*warmup, *prior]:
                raise ValueError("Historical read differs from fixed warmup and previously complete prefix")
            if checkpoint not in _ACTIVE:
                raise ValueError("Expected actual live synthetic phase source checkpoint")
            _require_current_body_context(checkpoint, activation, state, phase)
            require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint)
            _ACTIVE[checkpoint]["body_context"] = _body_context(activation, state, phase)
            if phase == "closing":
                _checked_closing_state(roots, identity, approval, current)
            elif phase != "opening":
                raise ValueError("Unknown synthetic phase body purpose")
            return current

        def unavailable(phase, day, baseline, packet_digest, reason, missing=(), late=(), conflicts=()):
            activation, state, grant, _ = baseline
            if checked_state(phase, asserted_day=day) != baseline:
                raise ValueError("Synthetic account changed before confirmed phase miss")
            evidence = SyntheticPhaseMissEvidence(day=day, phase=phase, account_identity_digest=digest(identity),
                account_approval_digest=digest(approval), activation_digest=digest(activation), prior_head=state["head"],
                opening_record_digest=digest(state["opening"]) if phase == "closing" else None,
                calendar_digest=reference["calendar_digest"], source_digest=source_digest,
                source_metadata_digest=reference["source_metadata_digest"], source_reference_digest=digest(reference),
                grant_digest=digest(grant), packet_digest=packet_digest,
                cutoff=(session_cutoff(day, opening=True) if phase == "opening" else observed_signal_cutoff(day, identity["clock"])).isoformat(),
                missing_fields=tuple(missing), late_fields=tuple(late), conflict_fields=tuple(conflicts),
                reason_zh=reason, purpose=purpose)
            require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint)
            proof = digest(evidence.to_json())
            if _ACTIVE[checkpoint]["miss"] not in (None, proof):
                raise ValueError("Independent source lease already decoded another miss")
            _ACTIVE[checkpoint]["miss"] = proof
            error = SyntheticClosingUnavailable if phase == "closing" else SyntheticPhaseInputUnavailable
            raise error(evidence)

        def opening(day):
            if purpose != SYNTHETIC_OPENING_PURPOSE:
                raise ValueError("Historical authorization cannot open forward phase facts")
            baseline = checked_state(asserted_day=day)
            activation, state, grant, _ = baseline
            expected_day, _, _ = _target(identity, activation, state, reference)
            if day != expected_day:
                raise ValueError("Asserted opening day differs from current activated account head")
            if day != activation["first_forward_day"]:
                history = _rolling_custody(roots, identity, approval, baseline)
                if history["rolling_context"] != (digest(activation), state["head"], day):
                    raise ValueError("Next opening requires actual immutable archive proof before any body")
            facts, missing, late, packet_digest, conflict = read_opening(day)
            if checked_state(asserted_day=day) != baseline:
                raise ValueError("Synthetic account state changed during opening input")
            if conflict is not None:
                unavailable("opening", day, baseline, packet_digest, "已核报价、停牌或公司行为证据冲突", conflicts=conflict.fields)
            if missing or late:
                unavailable("opening", day, baseline, packet_digest, "开盘事实缺失或晚于09:30 (missing or late)", missing, late)
            evidence = SyntheticOpeningEvidence(day=day, account_identity_digest=digest(identity), account_approval_digest=digest(approval),
                        activation_digest=digest(activation), prior_head=state["head"], calendar_digest=reference["calendar_digest"],
                        source_digest=source_digest, source_metadata_digest=reference["source_metadata_digest"],
                        source_reference_digest=digest(reference), grant_digest=digest(grant), facts=facts,
                        facts_digest=digest([fact.to_json() for fact in facts]))
            # The only proof registration is after the genuine B1 state and
            # same-thread source were checked both before and after decoding.
            require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint)
            proof = digest(evidence.to_json())
            if _ACTIVE[checkpoint]["opening"] not in (None, proof):
                raise ValueError("Independent source lease already decoded another opening")
            _ACTIVE[checkpoint]["opening"] = proof
            return evidence

        def history_prefix(dates, *, phase="opening"):
            if purpose != SYNTHETIC_WARMUP_PURPOSE:
                raise ValueError("Forward opening grant cannot read historical prefix")
            baseline = checked_state(phase, asserted_dates=dates)
            activation, state, grant, _ = baseline
            _, warmup, prior = _target(identity, activation, state, reference)
            if list(dates) != [*warmup, *prior]:
                raise ValueError("Historical read differs from fixed warmup and previously complete prefix")
            if state["target_day"] == activation["first_forward_day"]:
                for day in dates:
                    if checked_state(phase, asserted_dates=dates) != baseline:
                        raise ValueError("Current account changed before historical prefix input")
                    read_history_day(day)
                projection, refs = seal_history(warmup, prior)
            else:
                _rolling_custody(roots, identity, approval, baseline)
                projection = _archived_rolling_projection(identity, approval, activation, state, reference, warmup, prior)
                refs = {day: digest(state["last_closing"]) for day in prior}
            if checked_state(phase, asserted_dates=dates) != baseline:
                raise ValueError("Current account changed during historical prefix input")
            require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint)
            proof = digest(projection)
            if _ACTIVE[checkpoint]["history"] not in (None, proof):
                raise ValueError("Independent source lease already decoded another historical prefix")
            _ACTIVE[checkpoint]["history"] = proof
            if state["target_day"] != activation["first_forward_day"]:
                _ACTIVE[checkpoint]["rolling_context"] = (digest(activation), state["head"], state["target_day"])
            if phase == "closing":
                predecessor = dates[-1] if dates else None
                prices = {cell["symbol"]: cell["value"] for cell in projection["observations"]
                          if cell["session"] == predecessor and cell["field"] == "etf_close"}
                _ACTIVE[checkpoint]["history_close_context"] = (digest(activation), digest(state["opening"]))
                _ACTIVE[checkpoint]["history_last_prices"] = prices
            return projection, {"scope": "named_synthetic_phase_historical_prefix_v1", "purpose": purpose,
                                "activation_digest": digest(activation), "prior_head": state["head"], "actual_forward": False,
                                "source_reference_digest": digest(reference), "grant_digest": digest(grant),
                                "session_refs": refs, "projection_digest": digest(projection)}

        def closing(day):
            if purpose != SYNTHETIC_CLOSING_PURPOSE:
                raise ValueError("Non-closing grant cannot read closing phase facts")
            baseline = checked_state("closing", asserted_day=day)
            activation, state, grant, _ = baseline
            expected_day, _, _ = _target(identity, activation, state, reference)
            if day != expected_day:
                raise ValueError("Asserted closing day differs from the actual committed opening")
            opening = state["opening"]
            history = _checked_closing_state(roots, identity, approval, baseline)
            if history["history_close_context"] != (digest(activation), digest(opening)):
                raise ValueError("Closing requires the actual same-custody historical prefix proof")
            prices = history["history_last_prices"]
            facts, missing, late, full_halts, packet_digest, conflict = read_closing(day)
            if checked_state("closing", asserted_day=day) != baseline:
                raise ValueError("Synthetic account state changed during closing input")
            if conflict is not None:
                unavailable("closing", day, baseline, packet_digest, "已核报价、停牌或公司行为证据冲突", conflicts=conflict.fields)
            if missing or late:
                unavailable("closing", day, baseline, packet_digest, "收盘事实缺失或晚于15:31", missing, late)
            open_facts = {(f["symbol"], f["field"]): f["value"] for f in opening["opening_evidence"]["facts"]}
            close_facts = {(f.symbol, f.field): f.to_json()["value"] for f in facts}
            for symbol in reference["symbols"]:
                if symbol not in prices:
                    # A missing authorized historical archive/mark is not proof
                    # the actual current market decision deadline was missed.
                    raise ValueError("独立已核前日价格缺失，无法完成收盘核验")
                if Decimal(close_facts[symbol, "previous_close"]) != Decimal(prices[symbol]):
                    unavailable("closing", day, baseline, packet_digest, "昨收与独立已核前日价格冲突",
                                conflicts=(f"{day}/{symbol}/previous_close",))
                if open_facts[symbol, "share_event_coverage"] != close_facts[symbol, "share_event_coverage"]:
                    unavailable("closing", day, baseline, packet_digest, "开收盘公司行为证据冲突", conflicts=(f"{day}/{symbol}/share_event_coverage",))
                if symbol in full_halts and not (open_facts[symbol, "opening_suspended"] is True
                        and close_facts[symbol, "closing_suspended"] is True):
                    unavailable("closing", day, baseline, packet_digest, "全天停牌证明与阶段状态冲突", conflicts=(f"{day}/{symbol}/closing_suspended",))
                if close_facts[symbol, "etf_close"] is None and symbol not in full_halts:
                    unavailable("closing", day, baseline, packet_digest, "收盘停牌缺有效估值价格", missing=(f"{day}/{symbol}/etf_close",))
            evidence = SyntheticClosingEvidence(day=day, account_identity_digest=digest(identity), account_approval_digest=digest(approval),
                activation_digest=digest(activation), prior_head=state["head"], opening_record_digest=digest(opening),
                opening_evidence_digest=opening["opening_evidence_digest"], calendar_digest=reference["calendar_digest"],
                source_digest=source_digest, source_metadata_digest=reference["source_metadata_digest"],
                source_reference_digest=digest(reference), grant_digest=digest(grant), facts=facts,
                facts_digest=digest([fact.to_json() for fact in facts]), full_day_halts=full_halts)
            require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint)
            proof = digest(evidence.to_json())
            if _ACTIVE[checkpoint]["closing"] not in (None, proof):
                raise ValueError("Independent source lease already decoded another closing")
            _ACTIVE[checkpoint]["closing"] = proof
            return evidence

        checkpoint.closing = closing
        checkpoint.opening = opening
        checkpoint.history_prefix = history_prefix
        yield reference, checkpoint


def inspect_synthetic_phase_opening(roots, release_id, candidate_id, *, account_id):
    """Report immutable opening state; never read a market body or re-execute."""
    from prajna_core.governance.named_validation import open_personal_named_release_lease
    base = {"scope": "named_synthetic_phase_opening_report_v1", "data_kind": "synthetic", "actual_forward": False,
            "release_id": release_id, "candidate_digest": candidate_id, "account_id": account_id,
            "opening_day": None, "opening_record_digest": None, "last_complete_day": None,
            "nav": None, "pnl": None, "closing_orders": None, "closing_status": "hold", "schedule_enabled": False}
    try:
        snapshot = verified_synthetic_phase_state(roots, release_id, candidate_id, account_id=account_id)
        identity, approval, activation, state = snapshot
        with open_personal_named_release_lease(roots, release_id, candidate_id), ExitStack() as sources:
            current_reads = []
            purposes = (SYNTHETIC_WARMUP_PURPOSE, SYNTHETIC_OPENING_PURPOSE, SYNTHETIC_CLOSING_PURPOSE)
            for purpose in purposes:
                current = _current(roots, identity, approval, purpose)  # metadata locator only
                _, _, grant, ref = current
                ref_live, checkpoint = sources.enter_context(open_synthetic_phase_source_lease(
                    roots, identity, approval, purpose=purpose, source_digest=grant["source_digest"]))
                latest = _current(roots, identity, approval, purpose)
                if latest != current or latest[:2] != (activation, state) or ref_live != ref:
                    raise ValueError("Synthetic opening state or source changed during recovery")
                _match(*latest, ref_live, identity, approval, new_opening=False)
                current_reads.append((purpose, latest, ref_live, checkpoint))
            for purpose, previous, ref, checkpoint in current_reads:
                require_live_synthetic_phase_source_checkpoint(roots, ref, checkpoint)
                if _current(roots, identity, approval, purpose) != previous:
                    raise ValueError("Synthetic opening state changed during read-only recovery")
            _, (_, _, forward_grant, _), forward_ref, _ = current_reads[1]
            closing = state.get("last_closing") if state["opening"] is None else None
            opening = state["opening"] or (state.get("last_opening") if closing else None)
            if opening is None:
                return {**base, "status": "awaiting_opening", "reason_zh": "等待开盘阶段确认", "last_complete_day": state["last_complete_day"]}
            day = opening["day"]
            expected = {"scope": "named_synthetic_forward_opening_record_v1", "purpose": SYNTHETIC_OPENING_PURPOSE,
                        "data_kind": "synthetic", "actual_forward": False, "day": day, "phase": "opening",
                        "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                        "activation_digest": digest(activation), "prior_head": closing["prior_head"] if closing else state["head"], "calendar_digest": forward_ref["calendar_digest"],
                        "source_digest": forward_ref["source_digest"], "source_reference_digest": digest(forward_ref),
                        "grant_digest": digest(forward_grant)}
            if (any(opening.get(k) != v for k, v in expected.items()) or opening["opening_evidence_digest"] != digest(opening["opening_evidence"])
                    or opening["facts_digest"] != opening["opening_evidence"]["facts_digest"]):
                raise ValueError("Durable synthetic opening evidence differs from current account/head/grant")
            if closing:
                return {**base, "status": "closing_recorded", "closing_status": "completed",
                        "reason_zh": "完整合成日已封存；仅复读记录",
                        "opening_day": day, "opening_record_digest": digest(opening),
                        "closing_record_digest": digest(closing), "daily_report": closing["report"], "last_complete_day": state["last_complete_day"]}
            return {**base, "status": "opening_recorded_closing_hold", "reason_zh": "开盘已记，收盘待核；不发布完整日净值或收盘订单",
                    "opening_day": day, "opening_record_digest": digest(opening), "last_complete_day": state["last_complete_day"]}
    except (ValueError, KeyError, TypeError, OSError):
        return {**base, "status": "hold", "reason_zh": "等待当前合成账户、独立来源授权或已确认开盘记录"}
