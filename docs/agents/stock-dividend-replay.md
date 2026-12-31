# Stock dividend evidence replay

> Historical evidence format for the previous installation. See [current capabilities](../CAPABILITIES.md) for the tested scope of dividend accounting. This page does not configure single-package intake.

Archive each source observation separately in the operator's `data sync` input.
Use `dividend_announcement` for cash disclosures and
`share_adjustment_announcement` for separately evidenced share terms. The
descriptor's `available_at` is the publication time with its timezone.
`collected_at` records the local retrieval time. The fact's disclosure date is
the publication date in Asia/Shanghai.

Cash observations identify a six-digit `symbol`, stable `event_id` and `stage`
(`proposal`, `implementation` or `correction`). Use the same event identity
across sources, including issuer disclosures and vendor rows. For real
builds the operator declares `source_role: issuer_announcement` on each
authenticated issuer notice. Its extraction uses `implementation_reference`
as the stable identity of the issuer implementation. Issuer corrections and
vendor supplements cite that same reference. Real observations without a role
are treated as vendor observations. The issuer must establish the record
date, ex-date and gross CNY amount per A share. A vendor with a matching
reference can fill a missing pay date and corroborate the issuer's terms.
A linked disagreement is reported as a conflict, and an unlinked row remains
available as a source fact. Synthetic fixtures and sealed
historical observations with no role metadata retain the earlier behavior.

Use `path` for the JSON extraction. The optional descriptor field
`original_path` records the local PDF, HTML or other original document.
Both files are archived by SHA-256. `data verify` checks both archived copies
and the real Snapshot includes the original evidence hash when supplied.

Supply the evidenced `record_date`, `ex_date`, `pay_date`,
`security_class`, `currency`, `amount_unit` and original `amount`.
Supported amount units are `per_share` and `per_10_shares`. An independently
reported equivalent can be supplied as `cash_per_share_cny` for the gross
CNY amount per old A share. Replay uses decimal division to convert CNY
per-ten-share figures and performs no foreign exchange conversion. A correction
can provide only the fields it revises. Multiple sources for a correction on
the same Shanghai publication date must agree on overlapping settlement terms.
A vendor correction can supply a missing pay date or flag a disagreement
with an issuer notice. The issuer supplies authoritative revisions to its own terms.

Report a share adjustment with `symbol`, `event_id`, `ex_date`, positive
`ratio` and `ratio_unit: new_shares_per_old_share`. For two new shares per old
share, use `ratio: 2`. Terms must be available by the effective session's
09:30 Shanghai open. A same-day cash and share adjustment is sequenced cash
first and shares second. The cash receivable uses committed record-date
holdings. It stays outside available cash until the verified payment session
settles. The exporter emits a linked cash action when the required terms are
verified, including its payment date and supporting evidence. The account
uses the facts and processes corrections as a change in receivables or cash.

## Stock total-return rule

`stock-cash-share-pit-total-return-v1` starts at the first trusted unadjusted
close. A base-day action is identified in the row and excluded from index
chaining. With previous raw close `P0`, current raw close `P1`, `r` new shares
per old share and `C` gross CNY per old share, multiply the prior index value
by `(r * P1 + C) / P0`. An ordinary day uses `r = 1` and `C = 0`.
The exchange's ex-right reference is used for limits.

A confirmed full-session suspension has a null derived value and retains the
previous anchor for the next trusted close. An unverified close breaks the
chain. An effective event without a trusted ex-date close, conflicting initial
economic terms, multiple same-kind actions on a security day, or an unsupported
share quantity convention reports the symbol and affected date. Coverage
reports missing or conflicted implementation terms on the effective close.
It also reports missing or invalid payment terms, including payment evidence
that first arrived after the applicable historical decision cutoff.

The rule resolves economic terms at the Shanghai 15:00 close. After the
ex-date, the first eligible trusted close incorporates an evidenced cash change
by multiplying its ordinary factor by
`(r * P1 + C_new) / (r * P1 + C_old)`, using `P1` and `r` from the event.
An after-close disclosure is recognized in a later close. Replay keeps evidence
and values from all earlier observations. A strategy's own frozen cutoff
controls when it sees the facts and derived rows. Pin the original build for a
byte-identical export and the original Snapshot for an exact formal receipt
replay.

The synthetic test fixture uses a CNY 10 raw prior close, a CNY 4.50 ex-close,
a 2-for-1 share adjustment and CNY 1 gross cash per old share. The feature
stays at 10 on the ex-date. The account's 100 original shares become 200
shares, and its CNY 100 dividend moves from receivables to cash on the
verified payment date. A subsequently disclosed increase to CNY 1.20
recognizes a feature value of 10.20 and a single CNY 20 cash adjustment.
