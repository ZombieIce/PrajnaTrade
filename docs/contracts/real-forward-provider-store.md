# #453 / #418 · Independent real-shaped local source custody (engineering only)

The existing `open_verified_real_forward_source_lease` retains its exact
account-bound scope, purpose, source reference, expiry, phase/day/tail
methods and same-thread one-use finalizer. Its trusted internal store now
opens only the separately named owner-private forward or historical
namespace under Data's trusted store. Normal source retirement and mutation
must serialize against that source custody. It neither writes the market
store nor issues a source, account, permission or authorization. The
installed private provider entitlement and raw provenance checks **default
to HOLD**; a directory, digest or synthetic fixture cannot supply either.
No actual lawful provider is configured. The real-shaped lookup is implemented
behind those unavailable checks; it cannot enable actual reads or account writes. An authorized collector/provider implementation must
independently prove its permission, physical independence, source-specific
semantics and actual original capture/readback. A caller-supplied callback
or a self-authored permission file is not that authority.

A future authorized producer uses a content-addressed source reference,
scoped per-field immutable index, original provider packet, receipt and
same-fact query receipt. The store verifies canonical exact bytes, digest
and field identity, strict private direct unlinked files, immutable source
reference and owner, separate effective/source/local receipt/first observed
query instants, and actual installed provider entitlement/provenance. Source
metadata rechecks never read market bodies which were not opened. At a
value read, only the requested direct day/member/field objects are opened;
opening does not open closing or historical objects. After reading, all
pinned evidence and the underlying provider authority are rechecked while
the source directory lock is held, including in the writer's last
checkpoint. Replaced file/directory, mismatched identity, revoke, wrong
thread or expired permission stops. Source exit is cleanup only, not a
post-commit check.

An absent index, malformed packet, absent provider permission/provenance or
I/O failure is **unverified**, not a source-proven terminal missing quote.
It cannot justify an economic terminal miss; authoritative absence needs
independently established source completeness/coverage evidence. The existing
typed fact check continues to decide the strict 09:30/15:31 cutoff and
individual price/status/event conflicts. The immutable provider lookup
against a supplied digest is not proof of a previously committed economic
day; that digest and the actual completed-date authority belong to the
same account's sealed ledger. The higher read-only phase interface reads
a complete prior day only from the B1-authorized sealed account archive,
not from fresh provider values or a caller-supplied archive.

The same-version internal B1 activation/opening/closing functions are now
implemented separately; see the [real-shaped phase owner contract and
evidence](named-real-forward-data.md#internal-real-shaped-phase-owner).
They require the actual current account and both independent grants, A's
dedicated economic write lease, both independent source checkpoints and
the account's sole checked transaction. The explicit CLI wrappers and
read-only account report assertions are described in that owner contract;
neither the wrappers nor the report grant provider entitlement. Source custody, activation and economic writes
cannot proceed with the real entitlement hooks unavailable. No actual
ingestion, real activation/forward account execution or scheduling occurred.

The B2 local source tests use invented real-shaped records in private
temporary workspaces, substituting only the bottom provider entitlement
and raw provenance hooks;
actual source directory custody, packet/receipt/query reads, A's existing
custody and B1's independently approved pending Data grant transaction are
exercised. These tests cannot establish real data rights, quality,
availability or actual earliest query time. The separate B1/B3 integrated
fixture instead substitutes private provider opening, market-facts and
phase-facts seams, B1's clock and the RestrictedRunner, while exercising the
actual A leases, B1 SQLite ownership/transactions and original engine
economic rules. This is not native worker isolation, real provider or
cross-process execution evidence.
