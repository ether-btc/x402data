# Fixture provenance

Every fixture in this directory must say **where its bytes came from**. Two of the three are
verbatim or near-verbatim; one is a reconstruction, and that is stated rather than implied.

| File | Origin | Verbatim? |
|---|---|---|
| `offer.b64` | `payment-required` header of a live `HTTP/2 402` from `https://api.twitterapi.io/x402/twitter/tweet/advanced_search?query=x402%20-is%3Aretweet&queryType=Latest`, captured 2026-12-02 16:09:57Z (`~/.hermes/cache/scratch/x402_probe_402.txt`, header value 3160 chars, byte-identical to this file) | **Yes** — unmodified vendor header |
| `placeholder.b64` | The literal 14-character string `eyJ4ND...fX19`, which is how a **truncated display** renders that same long header. Kept only as the `ROUTE_DEAD` negative case (it is not valid base64, so decoding must fail). | Display artifact — not a vendor value |
| `search-response.json` | Reconstruction: one post object copied verbatim from the paid call's display log (`x402_tw_search_call.log`) plus the real `next_cursor` (428 chars) and `has_next_page: true` from the same call | **No** — the log text is not valid JSON (a control character inside a string at line 597), so the body was rebuilt with `PROVENANCE` honesty rather than parsed |

## Hashes

```
offer.b64              5e512aa7369884438303fca5fa9c5daf89bf49fb427468c2cfc4365278d73b0f
  decoded bytes        5a96b069a90ab86393efaf35c5950075fa074501bc90f1b3c552e189d0fc03c2
  (this decoded sha256 is the OFFER_PIN in cli.py)
search-response.json   c5838dd349c66a9dfc4aa58e06cef5b3efa80847e2f7b2986b6e099c73ec8b12
placeholder.b64        a2c5720abad62cc0548bd30cf7644f28b39f95db96156dfa2ae6cf85a564b628
```

`offer.b64` decodes to a real x402 v2 challenge with two `accepts` entries (Base
`eip155:8453` / USDC `0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913` / `3000` / payTo
`0xf08e0d1dC12420E22122e630e5bD4B2A1d2B43B2`, and a Solana USDC option). The client picks the
Base option; `offers.py` pins that decoded sha256 and refuses anything else.

## What a test here may and may not claim

- A passing `offers`/`plan` test **does** prove the decode/validation path against real vendor
  bytes, because `offer.b64` is that header verbatim.
- A passing `fetch`/`verify` test proves the **contract machinery** (pagination, hashing,
  completeness, dedupe, ledger) against a *reconstructed* page body. It does not prove parsing
  coverage of every field a real page carries. The first P2 snapshot is the test of that.

## Correction carried from the 2026-12-02 probe reading

An earlier claim in `~/.hermes/projects/handoffs/x402-first-paid-calls-20261202.md` said the 402
header was a "non-decodable placeholder" (`eyJ4ND...fX19`). That was a **truncated-display
artifact**: the captured file holds the full 3160-character header, it base64-decodes cleanly to
2370 bytes of JSON, and the decoded sha256 is `5a96b069…`. So the route always served a real
offer; nothing about the payment path was in doubt, and no constructed offer was ever needed.
