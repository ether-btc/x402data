# x402data

Standalone x402 (pay-per-call USDC) data-acquisition package. Publishes immutable, content-hashed snapshots that consumers read offline.

Plan: ~/.hermes/projects/handoffs/x402-avenue-plan-20261202.md

## Status (2026-12-03)

**Phase 1 only — zero spend.** Everything here runs offline against fixtures; `fetch` refuses to
reach the vendor without `--fixture-body`, and no paid call has been made. The first real snapshot
(Phase 2) is gated behind an independent review of the live path and has **not** started.

## Tests

```sh
python3 -m pytest -q          # 21 tests, no network
python3 cli.py offers --header tests/fixtures/offer.b64   # works under `bwrap --unshare-net`
```

Spend truth is the on-chain balance delta recorded in the receipt — never the CLI's printed text.

## Phase 1 fixture workflow

```sh
python3 cli.py offers --header tests/fixtures/offer.b64
python3 cli.py plan --header tests/fixtures/offer.b64 --query 'x402 -is:retweet' --pages 1 --arm > plan.json
python3 cli.py fetch --header tests/fixtures/offer.b64 plan.json --fixture-body tests/fixtures/search-response.json
python3 cli.py ls
python3 cli.py budget
```

Pass a snapshot directory returned by `fetch` to `python3 cli.py verify`.
Verification checks internal consistency and the pinned vendor identity and price.
It also reconciles settled amounts in `receipts/payments.jsonl` with the recorded calls.
Consumers should pin the expected `snapshot_id` out of band to guard against snapshot
substitution. Verification cannot establish that the vendor supplied the bytes.

Fixture fetches default to `.fixture-state` and use simulated balances. The fixture
challenge is captured from the 402 probe. The search body fixture is a JSON
reconstruction of one intact post and the pagination fields from the paid call's
display log. Published gzip files preserve the input fixture bytes exactly.

A fetch uses one of the two weekly slots as soon as its `started` row is written,
before payment. Failed and zero-spend fetches still use that slot.
An unresolved intent counts against the ledger at its reserved amount. A transport
exception with unknown spend is classified as `ROUTE_DEAD` and keeps the reservation. A failed
fetch stops immediately and publishes a degraded snapshot if the process can
finish publication. An interrupted plan retains its reservation and cannot run
again. Identical armed plan inputs produce the same plan ID.

The live Bankr response decoder, Base USDC balance reader, and live CLI fetch
integration are P2 work.
