# x402data

Standalone x402 (pay-per-call USDC) data-acquisition package. Publishes immutable, content-hashed snapshots that consumers read offline.

Plan: ~/.hermes/projects/handoffs/x402-avenue-plan-20261202.md

## Status (2026-12-03)

**Phase 1 only — zero spend.** Everything here runs offline against fixtures; `fetch` refuses to
reach the vendor without `--fixture-body`, and no paid call has been made. The first real snapshot
(Phase 2) is gated behind an independent review of the live path and has **not** started.

## Tests

```sh
python3 -m pytest -q          # offline, no network
python3 cli.py offers --header tests/fixtures/offer.b64   # works under `bwrap --unshare-net`
```

Fixture balances are simulated; no on-chain balance reader is implemented here.

## Phase 1 fixture workflow

```sh
python3 cli.py offers --header tests/fixtures/offer.b64
python3 cli.py plan --header tests/fixtures/offer.b64 --query 'x402 -is:retweet' --pages 1 --arm > plan.json
python3 cli.py fetch --header tests/fixtures/offer.b64 plan.json --fixture-body tests/fixtures/search-response.json
python3 cli.py ls
python3 cli.py budget
```

Pass a snapshot directory returned by `fetch` to `python3 cli.py verify`.
Schema version 2 hashes the receipt file into the snapshot ID. Verification checks
internal consistency, the pinned offer identity and price, pagination, normalized
posts, and receipt transitions and their charges and deltas against calls. It rejects
incomplete or degraded snapshots. Consumers must pin the expected `snapshot_id` out
of band to guard against substitution. Verification proves neither vendor authorship
of the bytes nor vendor coverage of the query.

Completeness `bounded` means all planned pages arrived with a valid continuation;
`exhaustive` means all planned pages arrived and the final response reported no
continuation; `incomplete` means the planned pages were not all delivered or a
failure occurred. Neither complete classification promises vendor query coverage.
An invalid pagination chain, an empty continuing page, or a later page with no new
post IDs degrades the snapshot; overlap with at least one new ID is allowed.

A verified snapshot can legitimately contain zero posts when a paid query returns
no results. Consumers must treat an empty `posts.jsonl` as a valid empty result,
not an error.

Fixture fetches default to `.fixture-state` and use simulated balances. The fixture
challenge is captured from the 402 probe. The search body fixture is a JSON
reconstruction of one intact post and the pagination fields from the paid call's
display log. Published gzip files preserve the input fixture bytes exactly.

A fetch uses one of two slots when its `started` row is written, before payment.
Failed and zero-spend fetches still use a slot. The limit counts starts in the
rolling seven days, including the boundary and any future-dated starts (for example
after a backward clock adjustment). Legacy rows with only a UTC ISO week are
counted when that week is the current ISO week; their exact seven-day age cannot
be recovered.

Calls and payment outcomes record `charge_usdc_micros` (a nonnegative conservative
charge) and `economic_delta_usdc_micros` (balance before minus balance after,
signed). A refund has charge zero and negative delta; its reservation still counts
in ledger spending and does not offset other losses. Failed or unresolved intents
count at least their reservation in the ledger; overcharges retain the actual loss.
When no balance is observed, a failed receipt records a null delta and the reservation
as its charge. `total_usdc_micros` sums outcome charges; budget `spent_after` includes
retained reservations and can therefore exceed that total for refunds.

Failed fetches stop immediately and publish a degraded snapshot if publication
finishes. An interrupted plan retains its reservation and cannot run again.
Each generated plan has a unique nonce, so a recurring query can be refreshed;
retrying the same verified published plan is idempotent and uses no extra slot.
Failed publication may leave hidden staging directories for manual inspection.

The live Bankr response decoder, Base USDC balance reader, and live CLI fetch
integration are P2 work.
