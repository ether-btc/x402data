# Fixture provenance

Every fixture in this directory must say **where its bytes came from**. Vendor
headers are verbatim; reconstructed, synthetic and generated files say so in the table.

| File | Origin | Verbatim? |
|---|---|---|
| `offer.b64` | `payment-required` header of a live `HTTP/2 402` from `https://api.twitterapi.io/x402/twitter/tweet/advanced_search?query=x402%20-is%3Aretweet&queryType=Latest`, captured 2026-12-02 16:09:57Z (`~/.hermes/cache/scratch/x402_probe_402.txt`, header value 3160 chars, byte-identical to this file) | **Yes** — unmodified vendor header |
| `placeholder.b64` | The literal 14-character string `eyJ4ND...fX19`, which is how a **truncated display** renders that same long header. Kept only as the `ROUTE_DEAD` negative case (it is not valid base64, so decoding must fail). | Display artifact — not a vendor value |
| `search-response.json` | **Synthetic** since 2026-12-23. Same keys, nesting and value types as one post from a paid twitterapi.io reply (cursor length 428). Text, author, links, IDs, metrics and cursor were all replaced | **No** — generated, contains no real post data |
| `xfeedapi-offer-ondo.b64` | `payment-required` header of an unpaid `HTTP 402` from `https://api.xfeedapi.com/twitter/tweet/advanced_search?query=%24ONDO%20-is%3Aretweet&queryType=Latest`, captured 2026-12-23 (`~/.hermes/x402data/vendor-probes/xfeedapi-20261223/offer-ONDO.b64`) | **Yes** — unmodified vendor header |
| `xfeedapi-offer-x402.b64` | Same 402 header for query `x402 -is:retweet`, captured 2026-12-23 (`~/.hermes/x402data/vendor-probes/xfeedapi-20261223/offer-x402.b64`) | **Yes** — unmodified vendor header |
| `xfeedapi-search-response.json` | **Synthetic.** Same keys, nesting and value types as a paid XFeedAPI reply captured 2026-12-23 19:57:51Z (20 posts, cursor length 616). Every post, author, link, ID, metric and the cursor was replaced; only the response status fields are original. The real reply is kept privately because it holds third-party posts | **No** — generated, contains no real post data |
| `old-format-snapshot/f53ef8012b19…/` | Snapshot written offline by the pre-registry code at `338b5db` (fixture transport, `offer.b64`, `search-response.json`, nonce of 32 zeros, clock 2026-12-02). No payment was made. Proves that snapshots without `vendor.name` still verify | Generated from the fixtures above |

## Hashes

```
offer.b64              5e512aa7369884438303fca5fa9c5daf89bf49fb427468c2cfc4365278d73b0f
  decoded bytes        5a96b069a90ab86393efaf35c5950075fa074501bc90f1b3c552e189d0fc03c2
  (this decoded sha256 is the OFFER_PIN in offers.py)
search-response.json   c74f3d6d96d23f732da9eeb9a2204921e15792ff51fcf1b7cb38637c9e968330
placeholder.b64        a2c5720abad62cc0548bd30cf7644f28b39f95db96156dfa2ae6cf85a564b628
xfeedapi-offer-ondo.b64       71fb6021c668287c80701abbd9c4efb215afa5529a25e189f05c25177c2032cd
  decoded bytes                6ede134f77f44e765b543cd8b4365450be13e50d86cb073f5f05a40547f93f62
xfeedapi-offer-x402.b64       36ea0ae92a075ff944dd1f3027d92e1513407f3942047a95dd256e8e50ad690e
  decoded bytes                645bdaa685f6ac4a8fd564313d1cdcbb40f752ac5d979bdf6e494e743c017732
xfeedapi-search-response.json b39fd86ccaf7484a9a9be6ec32cbe280349960a51d70c162d956868df0806369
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
