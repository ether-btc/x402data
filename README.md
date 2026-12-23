# x402data

Standalone x402 (pay-per-call USDC) data-acquisition package. Publishes immutable, content-hashed snapshots that consumers read offline.

Plan: ~/.hermes/projects/handoffs/x402-avenue-plan-20261202.md

## Status (2026-12-03)

**Default commands remain zero-spend and offline.** `fetch` uses fixtures unless explicitly
given `--live`. The P2 live transport exists, but the first paid call remains gated behind
independent review and explicit operator go.

## Vendors

The current vendor is **XFeedAPI** (`https://api.xfeedapi.com/twitter/tweet/advanced_search`),
the default for `plan`: Base USDC, $0.008 per page (8000 micro-USDC), payee
`0x370a27f46fe20a3a5fb6e8259d87f3f28efd1a64`. Its 402 challenge embeds the full request URL
(including the query string), so its decoded sha256 differs per query; the client pins the
challenge fields instead (version, scheme, network, asset, amount, payTo, and resource URL
against the plan's query) and records the decoded sha256 for audit.
twitterapi.io was discontinued on 2026-12-19 (HTTP 410) and is kept only to verify old
snapshots (`--vendor twitterapi`). Live fetches from the retired vendor are refused.

## Tests

```sh
python3 -m pytest -q          # offline, no network
python3 cli.py offers --header tests/fixtures/offer.b64   # works under `bwrap --unshare-net`
```

Fixture balances are simulated. Live fetches read the Base USDC balance before and after each
call; spend truth is the balance delta, not Bankr's printed “Paid” text.
Live fetches require an explicit `--state`. Before acquiring the ledger lock or recording
a start, a live fetch checks balance readability; failure reports `BALANCE_UNREADABLE`
without a ledger row, snapshot, or slot. Each paid call still has its own before and
after reads. If the measured delta is nonpositive but Bankr claims a positive payment,
the transport waits two seconds and reads the balance once more without another paid
call. A still-zero delta remains `PAYMENT_REJECTED`; the claim is not spend truth.

## Phase 1 fixture workflow

```sh
python3 cli.py offers --header tests/fixtures/xfeedapi-offer-ondo.b64
python3 cli.py plan --header tests/fixtures/xfeedapi-offer-ondo.b64 --query '$ONDO -is:retweet' --pages 1 --arm > plan.json
python3 cli.py fetch --header tests/fixtures/xfeedapi-offer-ondo.b64 plan.json --fixture-body tests/fixtures/xfeedapi-search-response.json
python3 cli.py ls
python3 cli.py budget
```

The older twitterapi.io fixture still decodes for inspection and old-snapshot work:
`python3 cli.py offers --header tests/fixtures/offer.b64 --vendor twitterapi`.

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

Bankr's last matching result object supplies the response and any `paymentMade.amountUsd`
claim. Bankr string response bodies are stored as the UTF-8 bytes returned in its JSON result.
Object response bodies are serialized as canonical JSON; their original vendor byte identity
is not guaranteed.
