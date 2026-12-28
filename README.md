# listing-scout

A local search page for second-hand listings on **Facebook Marketplace** and
**Craigslist** at once. It works out which product each listing is selling,
reads the label in a listing's photo, and for electronics shows how the asking
price compares with the same product on eBay and elsewhere in your results.

listing-scout is the page. The searching is done by two connectors, each its
own repo, checked out next to this one:

| Repo | Searches | Needs |
|---|---|---|
| [muse-connector](../muse-connector) | Facebook Marketplace, through your Muse | A Muse account with the Facebook connector, a free Cloudflare account, and its setup wizard run once |
| [craigslist-connector](../craigslist-connector) | Craigslist's public search | Nothing |

You need at least one. With only craigslist-connector the page searches
Craigslist only, and so on. muse-connector works on its own too (command line,
or your own scripts) if you don't want this page.

```
repos/
  listing-scout/          this repo
  muse-connector/         optional
  craigslist-connector/   optional
```

## Contents

- [Requirements](#requirements)
- [Set up](#set-up)
- [Using the page](#using-the-page)
- [What each listing gets](#what-each-listing-gets)
- [Market value (electronics)](#market-value-electronics)
- [Text in photos (optional)](#text-in-photos-optional)
- [Settings file](#settings-file)
- [How it's built](#how-its-built)
- [Development](#development)
- [Repository layout](#repository-layout)

## Requirements

- **Python 3.9 or newer.** No packages to install; reading text in photos is
  the one opt-in extra.
- **git** (or GitHub Desktop, whose copy of git the setup finds), to download
  the connectors.
- For Marketplace: a Muse account with the Facebook connector, and a free
  Cloudflare account. The setup runs muse-connector's own wizard for you.
- Optional: free eBay developer keys, for eBay price comparison.

Commands are for PowerShell on Windows. On macOS or Linux use `python3` and
forward slashes.

## Set up

Get this repo, then run the setup from inside it:

`powershell
git clone <listing-scout's URL>
cd listing-scout
python scout/configure.py
`

It walks you through four steps, and you can stop and run it again any time;
it skips what's already done:

1. **muse-connector** (Marketplace). Asks whether you want it. If so, it
   downloads it next to this folder with git (suggesting the URL from where
   you got listing-scout; private repos make git ask you to sign in to
   GitHub), or takes the folder of a copy you already have. Then, if its bridge
   isn't set up yet, it runs muse-connector's setup wizard in the same
   terminal (about 30 minutes the first time; that wizard can be stopped and
   resumed too).
2. **craigslist-connector** (Craigslist). The same, minus the wizard: there's
   nothing to set up.
3. **eBay price comparison** (optional, off unless you say yes). It says
   where to get the free keys and checks them with eBay before saving them in
   listing-scout.json (git-ignored). Keys left in muse-connector's
   .mpbridge.json from before the page moved here are offered for copying.
4. **Start the page.** It prints the command and offers to start it now, with
   the PaddleOCR Python if it finds one (see *Text in photos*).

You need at least one of the two connectors. Without git, it explains how to
download them with GitHub Desktop (File > Clone repository) instead.

Later, start the page with:

`powershell
python scout/server.py
`

and open <http://127.0.0.1:8765/>. The console says which sites are on, and
why one is off. Add or replace eBay keys with python scout/configure.py --ebay.

## Using the page

- **Search on**: tick Marketplace, Craigslist or both. A site that isn't set
  up is greyed out, with a note saying so. Both run at the same time and the
  results land in one list, each card labelled with its site.
- **Query**: the first query box is used for both sites. The second and third
  are Marketplace only (it runs one search per query and merges them).
- **Location**: type a place and pick a match, use the browser's location,
  or pick a recent place. Craigslist needs one: it's searched around that
  point (the nearest Craigslist site is picked for you), within the radius.
  Marketplace uses your Facebook location when none is given.
- **Price, radius and listing age** apply to both sites. Vehicle filters,
  condition, sort, pages and extra detail are Marketplace only.
- **Sort and group**: by price, distance, newest, best deal vs market, by
  product (listings of the same product together), or by site.
- Cards fill in as photos are read ("reading N photos…").

The server holds the bridge key and the eBay keys; the browser never sees
them. It listens on 127.0.0.1 only, and its API answers only same-origin
requests carrying its own header.

**Hide likely Craigslist spam** (on by default): Craigslist searches whole
posts, so some advertisers paste hundreds of unrelated words into their
descriptions to come up in every search. With this ticked, Craigslist posts
are set aside when they're "wanted" / "we buy" ads with no price, or when
their title doesn't mention your search and their description (downloaded
for those posts only) turns out to be a keyword list. They aren't identified
or priced, and "N hidden as likely spam · show" above the results brings them
back, dimmed, with the reason. The rules are craigslist-connector's
`spam_check`; see its README.

**Craigslist differences**: no condition (priced against used products), no
seller information, and the time shown is when the post was last posted or
renewed. A search returns up to 60 posts (ask for up to 120 through the API).

## What each listing gets

Every listing, from either site, has: `listing_id` (`cl:` in front for
Craigslist, so IDs never collide), `source` (`marketplace` or `craigslist`),
`title`, `price`, `price_amount`, `location`, `distance`, `distance_miles`,
`product_url`, `image_url` and `creation_date`. Marketplace listings carry the
rest of what muse-connector returns (condition, seller, and so on).

Then the server adds:

- `product`: what's being sold, from the title (and the photo, if read):
  `kind`, `brand`, `line`, `model`, `capacity`, a `key` shared by listings of
  the same product, `confidence` and `evidence`. Listing text comes from
  strangers, so treat it as a guess. Brands, product lines and vehicle models
  live in tables at the top of `scout/identify.py`; add to them as you see
  listings it misses. `python scout/identify.py result.json` prints one line
  per listing of a saved result.
- `market`, for electronics: see below.

## Market value (electronics)

`scout/market.py` adds a `market` object to every listing identified as an
electronics product: drives, phones, tablets, consoles, graphics cards,
laptops, headphones, cameras, watches, TVs and monitors by model number, and
so on.

```json
{"query": "ST1000LM035", "condition": "used", "price": 30.0, "basis": "same model number",
 "drive": "hard drive",
 "ebay": {"median": 39.99, "low": 35.0, "high": 45.0, "count": 34, "prices": [24.99, 29.0, ...],
          "url": "https://www.ebay.com/sch/..."},
 "local": null, "vs_market_pct": -25, "verdict": "below market", "compared_with": "eBay"}
```

- **Most exact search first**: a model number (from the title or the photo's
  label), then the product line, then any product of that size and kind. The
  first with at least 3 matches is used.
- **eBay**: buy-it-now prices in the US, shipping included, filtered to the
  same model and size; lots, parts, accessories, cases and multi-size listings
  are left out. Condition comes from the listing (Craigslist listings count as
  used). These are asking prices, not sold prices. Each search is cached for 6
  hours, the most eBay's API licence allows, in `~/.listing-scout-prices.json`.
- **This search**: the median of the other listings of the same product in
  your results, from both sites. It decides the verdict only when eBay has
  fewer than 3 matches.
- **verdict**: `well below market` (under 60% of the median: a deal, or check
  it's genuine), `below market`, `around market` or `above market`.

Each card shows the verdict and a strip chart of every matching eBay price,
with a link to the eBay search. Without eBay keys only the in-search
comparison runs.

eBay keys: sign in at [developer.ebay.com](https://developer.ebay.com/),
create a **Production** keyset, and give its App ID and Cert ID to
`python scout/configure.py --ebay` (or set `EBAY_CLIENT_ID` and
`EBAY_CLIENT_SECRET`). eBay may first ask about marketplace account deletion
notifications; listing-scout keeps no eBay user data, so you can choose the
exemption.

## Text in photos (optional)

`scout/photos.py` reads the text in a listing's main photo with
[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), so a drive sold as
"8 TB Hard Drive" becomes "Western Digital Purple WD85PURZ" from its label. It
runs on your computer, and only when PaddleOCR is installed. PaddleOCR is
large (about 850 MB with its dependencies), so give it its own environment:

```powershell
python -m venv .venv-ocr
.venv-ocr\Scripts\python -m pip install paddlepaddle paddleocr
.venv-ocr\Scripts\python scout\server.py
```

The first run downloads the text models (about 20 MB, to `~/.paddlex`).

- **Which photos**: drives, and listings the identifier is unsure about.
  Each photo is read once; its text is cached in `~/.listing-scout-photos.json`
  (an older `~/.mpbridge-photos.json` is read if that doesn't exist yet).
- **What it adds**: the title wins; the label fills in what the title leaves
  out. If the label contradicts the title, the product gets a `mismatch`
  warning, shown on the card.
- **Speed**: 0.3 to 15 seconds a photo on a CPU. The page shows results at
  once and fills cards in as photos are read.
- Turn it off with `--no-photos`.

## Settings file

`listing-scout.json` in this folder (git-ignored), else `~/.listing-scout.json`.
`configure.py` writes it; every key is optional:

```json
{
  "muse_connector": "D:/code/muse-connector",
  "craigslist_connector": "D:/code/craigslist-connector",
  "ebay_client_id": "<App ID>",
  "ebay_client_secret": "<Cert ID>"
}
```

The connector paths are only needed when a connector isn't next to this repo.
The bridge URL and key stay in muse-connector's own `.mpbridge.json`; point
elsewhere with `--mpbridge-config`.

## How it's built

```
browser ──▶ scout/server.py (127.0.0.1) ──┬─▶ muse-connector's client ──▶ your bridge ──▶ Muse ──▶ Marketplace
                                          ├─▶ craigslist-connector ──▶ Craigslist's search API
                                          ├─▶ eBay Browse API (prices)
                                          └─▶ OpenStreetMap Nominatim (place names → coordinates)
```

- `scout/connectors.py` imports each connector from its folder. It adds the
  folder to the end of `sys.path`, so a connector never shadows this repo's
  own modules.
- Marketplace searches go through muse-connector's client as jobs; the page
  polls `GET /api/jobs/<id>` until Muse finishes.
- Craigslist searches answer at once; the result is kept in memory (the last
  20) so the page can poll `GET /api/craigslist/<id>` for photo text.
- `GET /api/sources` tells the page which sites are on.

## Development

```powershell
python -m unittest discover -s tests
```

The tests use stand-ins for the bridge, eBay, the geocoder, Craigslist and
the OCR engine, so nothing leaves 127.0.0.1. Tests that go through
muse-connector's real client are skipped when it isn't checked out next to
this repo.

Rules that keep it safe:

- Listing text is set only as `textContent`, never HTML. Images and links are
  shown only from the sites' own hosts (`*.fbcdn.net`, `images.craigslist.org`,
  `facebook.com/marketplace/item/`, `craigslist.org/view/`), enforced by the
  page and the server's Content-Security-Policy.
- Keys stay in the server. Nothing the browser sends reaches a connector
  without being checked field by field.
- Standard library only, apart from the optional OCR.

## Repository layout

```
scout/
  server.py        The page's server: API, connectors, enrichment
  configure.py     Setup: download and set up the connectors, eBay keys, start the page
  connectors.py    Loads muse-connector and craigslist-connector
  scout_config.py  Finds and reads listing-scout.json
  identify.py      Which product a listing is selling
  market.py        Market value from eBay and the rest of the search
  photos.py        Reads text in listing photos (optional)
  static/          index.html, app.js, style.css
tests/             unittest suites and shared stand-ins (helpers.py)
```

## Responsible use

listing-scout is for finding things to buy for yourself. Search at a human
pace: Craigslist's API is public but unofficial, and Marketplace searches run
through your own Facebook account. Don't use it to collect or republish
listings or sellers' details.

## License

MIT. See [LICENSE](LICENSE).
