# x402 point-in-time research plan

## Offline integrity audit

```sh
python3 -B cli.py audit SNAPSHOT_DIR --expected-id SHA256
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q
```

Supply one operator-controlled immutable local export with the layout
`x_search/YYYY-MM-DD/<snapshot_id>`. Obtain the full lowercase SHA-256 snapshot
ID independently of the export, from a record the operator trusts. A matching
ID supplied alongside fabricated data can still pass integrity verification.
A pin establishes which snapshot was checked. Its value alone proves neither
who made the snapshot nor when it was available.

The audit checks bytes at read time using the existing schema-2 verifier. Keep
the export, its artifacts and its containing paths immutable throughout the
audit. Static checks reject symlinks, non-regular artifacts and invalid layout.
The audit cannot safely inspect adversarial mutable paths and provides no path
security guarantee. It performs local reads and emits JSON to stdout.

| Exit | Report |
| --- | --- |
| 2 | `availability_unproven` for a verified nonempty sample with usable timestamps, or `empty` for a verified sample with zero posts |
| 1 | Invalid arguments, invalid path or expected ID, integrity failure, or `invalid_post_timestamp` |

Every report has `eligibility: false`. There is no exit 0 for an audit result.
The help option prints usage. Reports for verified snapshots include the
verifier's `bounded` or `exhaustive` classification, post count and post digest.
The minimum and maximum cover all normalized posts, regardless of ID ordering.
The audit accepts the recorded vendor timestamp form, such as
`Wed Dec 02 16:00:38 +0000 2026`, with an explicit numeric offset and emits ISO
8601 UTC. An empty sample or any missing or invalid post timestamp leaves both
bounds null. Post times describe the captured content. They establish no
publication, acquisition or score availability time. Even an `exhaustive`
classification establishes only that the recorded cursor chain ended.
Vendor authorship and complete coverage are unproven, score provenance is
unassessed, and the audit makes no profitability claim.

Trust receipt design is deferred. Before enabling positive eligibility, specify
and independently review an independently distributed trust anchor, versioned
receipts binding exact acquisition and score identities to durable verified
artifacts, and the collector clock and capture procedure. Require acceptance
tests for fabricated captures, backdating, untrusted signers and cutoff
boundaries. Availability for both artifacts must strictly precede the decision.
The audit accepts no receipt, observation time or decision cutoff.

## Calibration gates

Preserve the two registrations and amendments. Pin rendered inputs, question
digest where applicable, score bytes, returned model and runtime identity.
Keep scores per backend and lock blinded labels before revealing scores or keys.

| Gate | Registered unit and minimum | Decision criteria |
| --- | --- | --- |
| P3 | At least 20 distinct verified snapshot pairs, with one prediction and one blinded label per snapshot | Nominal κ ≥0.40 for sentiment and ≥0.30 for narrative, with confidence intervals and pinned backend. Preserve the rendering limits of 20 posts, 150 characters per post and 3,800 total. Retain typed probabilities. |
| P3p | At least 50 eligible posts across at least three verified snapshots, deduplicated and bound to snapshot and post IDs | Nominal κ ≥0.40 for sentiment and ≥0.30 for catalyst and narrative. Apply the registered 600-character instrument, digest, argmax and squeeze rules. Gate squeeze only with at least 10 human positives. Retain confidence intervals, weighted context, majority floors and degeneracy checks. |

The 20-item P3p pilot is descriptive and has no consumer. Before issuing a
multi-snapshot verdict, test snapshot diversity, duplicates, insufficient squeeze
positives, missing scores and changed digests, alongside the registered controls.

## Venue evidence and economic pre-registration

Study whether a single pre-decision sentiment veto improves net P&L on an
otherwise eligible Ondo Perps entry. Select one lane and either `BTC-USD.P` or
`SOL-USD.P` using outcome-blind coverage. Use contract-relevant queries and
report each contract separately, with the second contract as a predeclared
replication where feasible. Treat the `$ONDO` feed as an exploratory cross-asset
control. Preserve baseline entry, sizing and exit rules for trades taken and
disable slot reuse in the initial test.

Future market data inputs are immutable exports of venue lane and supervisor
ledgers, entry and fill records, fee and funding evidence, and a time-aligned
bar panel. Venue records govern realised cashflows. Venue bars and separately
pinned external exchange candles may support simulation or sensitivity analysis.
Keep proxy marks and candles separate from fill evidence. Pin the exports and
venue code revision, reconcile partial fills and closes by entry ID, and track
realised, simulated and unresolved outcomes separately. Block the study if the
lane lacks a reproducible executable baseline or attributable outcomes.

Freeze the lane, family, contract, exact query and cadence, feature age, backend,
one direction-aware probability veto, development and holdout dates, costs,
sizing assumptions, minimum useful improvement, effective sample requirement
and stopping rules before unsealing outcomes. Freeze candidate decisions from
outcome-free inputs. Use chronological splits with an embargo for overlapping
outcome windows and keep repeated acquisitions and overlapping post sets
together. Cluster uncertainty by acquisition and time block. Reject stale or
out-of-scope features and fall back to baseline for missing or invalid sentiment.

Measure paired change in total net USD over the full fixed holdout against the
executable baseline. Report net basis points on common opportunity notional,
coverage, trades, avoided losses, forgone gains, drawdown and execution
sensitivity. Include fees, funding and ongoing data costs. Use actual fill
cashflows where available and conservative spread, slippage and fill assumptions
for simulations. Count slippage once. Include an always-baseline control and a
predeclared time-block placebo. Keep engagement as captured during acquisition.
Park the study if the frozen evidence or economic gates fail. Distinguish an
inconclusive result from one that rules out the minimum useful improvement.
Require prospective shadow replication with baseline-only execution before
considering live integration.

## Hard gates

- **Paid acquisition** requires explicit operator approval for the exact query,
  cadence, page count, reviewed code revision and cumulative budget. Require
  offline checks for offer drift, rolling cap and reservations, replay, malformed
  responses, stale balances and overcharges. Start with one approved page using
  the pinned offer and armed plan with explicit state and live invocation. Record
  the plan and snapshot IDs, reconciled Base USDC delta and independently
  verifiable availability evidence. Stop on payment ambiguity or degraded delivery
  and reconcile before any further approval. Prior purchases grant no authority
  for new calls.
- **Offline merge** requires independent review of the exact revision, passing
  offline CI with acceptance cases, reproducible evidence records and explicit
  operator approval for the merge.
- **Deployment or live decision integration** requires separate pre-registration
  and explicit approval after prospective replication, exact-version money-path
  checks, byte pins, source and mirror equality, and a rehearsed rollback to
  baseline. Demonstrate baseline fallback for stale, missing, malformed and
  scope-mismatched artifacts. Keep payer and model endpoints outside the trading
  process. Shadow release and authority to influence orders require separate
  decisions.
