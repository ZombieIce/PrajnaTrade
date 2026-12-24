"""Internal synthetic Shadow acceptance harness. No release store, CLI, provider or real mode."""

from datetime import date

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.market.pit import observed_signal_clock

from .ledger import ShadowLedger
from .session_timing import classify_decision_inputs

_ROLES = ("candidate", "benchmark", "buy_hold")


class SyntheticShadowJournal:
    """Exercise persistence with a trusted fixture driver, not an ETF admission or account API."""

    def __init__(self, data, *, fixture_id, mode, sessions, required, schedule):
        if mode not in ("historical_replay", "forward_drill"):
            raise ValueError("Only synthetic replay and synthetic forward drill are supported")
        sha256_text(fixture_id, "synthetic fixture")
        self.sessions, self.required = tuple(sessions), tuple(required)
        if not self.sessions or list(self.sessions) != sorted(set(self.sessions)):
            raise ValueError("Expected an ordered nonempty fixture calendar")
        for day in self.sessions:
            date.fromisoformat(day)
        self.schedule, self.mode = observed_signal_clock(schedule), mode
        identity = digest([fixture_id, self.sessions, self.required, self.schedule, _ROLES])
        self.ledger = ShadowLedger.for_rehearsal(data, {"strategy_id": "synthetic_etf_rehearsal", "fixture_key": identity,
                                                       "mode": mode, "data_kind": "synthetic"})

    def set_paused(self, paused):
        return self.ledger.set_paused(paused)

    def history(self):
        return self.ledger.days()[0]

    def step(self, day, inputs, job_at, replay):
        """Replay verified fixture prefixes only; append all three economic sides or none.

        A missed close blocks subsequent economics: there is no standing policy for how
        to resolve a previously pending opening or value an incomplete day. Do not skip
        over it or convert a later replay to a forward day.
        """
        days, head = self.ledger.days()
        if day in {row["date"] for row in days}:
            return self.report()
        if self.ledger.is_paused():
            raise ValueError("Synthetic Shadow account is paused")
        if days and days[-1]["status"] == "missed":
            raise ValueError("Resolve the missed day separately; later replay cannot restore a forward decision")
        if len(days) >= len(self.sessions) or day != self.sessions[len(days)]:
            raise ValueError("A rehearsal must advance exactly one next calendar session")
        timing = classify_decision_inputs(self.required, inputs, session=day, schedule=self.schedule, job_at=job_at)
        evidence = {key: dict(zip(("effective_at", "received_at", "queryable_observed_by"),
                                  (t.isoformat() if t is not None else None for t in value), strict=True)) for key, value in inputs.items()}
        books, status = None, "missed"
        complete = all(state not in ("missing", "effect_missing") for state in timing["input_status"].values())
        if (self.mode == "historical_replay" and complete) or timing["decision_status"] == "eligible_inputs":
            outputs = replay(self.sessions[:len(days) + 1])
            if len(outputs) != len(days) + 1 or any(
                digest(prior["accounts"]) != digest(out) for prior, out in zip(days, outputs[:-1], strict=True)
            ):
                raise ValueError("Fixture replay diverged; no new day committed")
            books = outputs[-1]
            if set(books) != set(_ROLES) or any(books[role]["date"] != day for role in _ROLES):
                raise ValueError("Expected three same-session independently funded fixture accounts")
            status = self.mode
        self.ledger.append(head, {"date": day, "status": status, "timing": timing, "observation_clocks": evidence,
                                  "accounts": books})
        return self.report()

    def report(self):
        days, head = self.ledger.days()
        latest = days[-1] if days else None
        accounts, relative = {}, {}
        if latest and latest["accounts"]:
            for role in _ROLES:
                side = latest["accounts"][role]
                equity = side["equity"]
                curve = [row["accounts"][role]["equity"]["nav"] for row in days]
                accounts[role] = {
                    "cash": equity["cash"], "shares": equity["shares"], "nav": equity["nav"],
                    "drawdown_from_peak": (equity["nav"] / max(curve) - 1 if None not in curve and max(curve) > 0 else None),
                    "pending": side["signal"], "attempt": side["attempt"], "fills": side["fills"],
                    "fees_today": sum(fill["fee"] for fill in side["fills"]),
                }
            candidate = accounts["candidate"]["nav"]
            for role in _ROLES[1:]:
                bench = accounts[role]["nav"]
                relative[role] = candidate / bench - 1 if candidate is not None and bench and bench > 0 else None
        return {"data_kind": "synthetic", "mode": self.mode, "paused": self.ledger.is_paused(),
                "status": latest["status"] if latest else "not_started", "date": latest["date"] if latest else None,
                "sessions": len(days), "accounts": accounts, "relative_to": relative, "ledger_digest": head}
