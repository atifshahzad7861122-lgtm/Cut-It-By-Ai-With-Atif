# Campaign Discovery Audit

Phase C deliverable. Audited commit `7367508`.
Scope: every campaign source, how it is fetched, what it guarantees, and what it fabricates.

**Correction to the brief:** the project brief lists Content Rewards, **WAP**, Whop and "other
integrated sources". `grep -rIn "WAP\b|\bwap\b" studio web tests` returns **no matches**. WAP does not
exist in this repository — not as a module, route, setting or test. It is either aspirational or lives
in another product. Do not plan around it as an existing integration.

---

## 1. Source inventory

| # | Source | Module | Method | Live data? | Status |
|---|---|---|---|---|---|
| 1 | **Content Rewards** (`contentrewards.com/c/discover/clipping`) | `studio/campaigns.py` | HTML scrape of the Next.js flight payload | Yes (network) | Real, tested, brittle by design |
| 2 | **Whop** (directory) | `studio/whop.py` `DEFAULT_CAMPAIGNS` | **Hard-coded Python list, 23 entries** | **No** | **Fabricated data presented as real** |
| 3 | **Whop** (API) | `studio/whop.py` `_fetch_live_campaigns` | `GET https://api.whop.com/api/v2/campaigns` with a user Bearer token | Attempted only if a key is saved | Endpoint unverified; failures swallowed |
| 4 | WAP | — | — | — | **Does not exist** |
| 5 | Any other provider | — | — | — | None found |

Campaign data is also created **manually** by the user ("My campaigns": `POST /api/my-campaigns`,
`creators.lib_add`), and carried on creators (`creators.DEFAULTS["campaigns"]`).

---

## 2. Content Rewards — detailed assessment

Implementation: `campaigns.py` (212 lines). Listing cache: `KEEP_FOR = 1800` seconds, shared by all
users through `discover._shared(..., stale_ok=True)`.

| Question | Answer | Evidence |
|---|---|---|
| API or scraping? | **Scraping.** Parses `self.__next_f.push([1,"…"])` chunks and then `"campaigns":[` JSON arrays | `campaigns._payload`, `campaigns.parse` |
| Live campaigns? | Yes, when the page loads. 30-min cache; stale list served while refreshing | `_fetch`, `discover._shared` |
| Details correct? | List: id/title/brand/category/about/rate/pool/budget/spent/left/creators/platforms/verified/apply/launched/thumb/logo/url. Detail page: full brief (4,000 chars), per-platform payouts, brief counts | `_row`, `parse_detail` |
| Payout information? | Yes: `payoutSortRaw` (CPM) and per-platform `payoutModel` converted from cents | `_money(...)/100` |
| Budget information? | Yes: `budgetTotalRaw`, `budgetSpentRaw`, `availableBudgetRaw` | `_row` |
| Campaign status checked? | **No status field is parsed** (no draft/paused/ended). Relies on the source page only listing active ones | `_row` |
| Expired campaigns filtered? | **No expiry field is parsed or filtered** (`launchedAtMs` is read, no end date) | `_row` |
| Duplicates removed? | **Yes**, by campaign UUID, preserving page order | `parse` (`seen` set) |
| Description/requirements preserved? | Yes — `about` 500 chars in the list, `brief` 4,000 chars in detail; hashtags and @names extracted by `read_brief` | `_primary`, `_long`, `campaigns.read_brief` |
| Cached? | Yes, 30 min, shared, stale-while-revalidate | `discover._shared` |
| Source URLs retained? | Yes: `https://contentrewards.com/c/campaigns/<uuid>` | `PAGE + cid` |
| API failures handled? | Yes: last good list served; if none, route answers **503** "Couldn't load the campaigns just now" | `campaigns.listing`, `server.campaign_list` |
| Fallback data labelled? | No fallback data exists for this source (good) | — |
| Estimated payout presented as verified? | **No.** The UI says "Estimated Rewards" / "Est. earnings". The `verified` tick comes from the platform's own `isVerified` field | `web/index.html:3747`, `3821` |

**Sorting / "higher budget" prioritisation.** The API returns the page's own order ("most popular
first", `campaigns.parse` docstring). The SPA offers a sort selector with *Most popular*, *Highest
pay*, *Most budget left*, *Newest*, implemented client-side at `web/index.html:3834`:
`{rate: (a,b)=>b.rate-a.rate, left: ..., new: ...}`. So the claim "prioritises good-quality campaigns
with relatively higher budgets" is **partly true — as a user-selected UI sort, not as server-side
ranking or an agent policy**. There is no scoring, no budget-aware ranking and no filtering of
campaigns that are nearly exhausted.

**Robustness.** If Content Rewards changes its page shape, `parse` returns `[]`, `_fetch` raises
`ValueError("no campaigns found in the page")`, and the old list (if any) is kept. This is graceful,
but it means **silent staleness**: the UI cannot distinguish "2 hours old" from "fresh".

Images are proxied through `/api/discover/img` with an allow-list (`crusercontent.com`) and are shrunk
with Pillow — no arbitrary SSRF (see `SECURITY_AUDIT.md`).

---

## 3. Whop — detailed assessment (critical)

`whop.py` ships **23 campaigns** in `DEFAULT_CAMPAIGNS`, covering Gaming/IRL, Fitness, Crypto,
Business and Podcasts. Every entry is a Python literal with:

- invented `cpm` values (8.00 – 18.00),
- invented `total_budget` and `remaining_pool` (e.g. Iman Gadzhi "$60,000 total, $43,500 remaining"),
- invented `required_tags`, `rules`, `post_footer`,
- `"verified": True` on **every** entry.

No field ties these to an actual Whop campaign: there is no Whop campaign id, no join URL, no brand
contract id, no last-checked timestamp, and no expiry. They are indistinguishable in the API response
from real campaigns.

| Question | Answer |
|---|---|
| API or scraping? | Neither, by default: a **static list**. An API path exists but is optional and unverified |
| Live campaigns? | **No** |
| Details correct? | Unverifiable/fabricated |
| Payout available? | Yes, but invented |
| Budget available? | Yes, but invented |
| Status checked? | **No status concept at all** |
| Expired filtered? | **No expiry concept at all** |
| Duplicates removed? | Yes, by `id` (`list_campaigns` `seen` set) |
| Descriptions/requirements preserved? | Yes (the invented `rules`) |
| Cached? | Custom list is read from `whop.json` per call; the static list is in memory |
| Source URL retained? | Only a `source_url` pointing at the **streamer's channel**, not at a campaign |
| Failures handled? | `_fetch_live_campaigns` is wrapped in `try/except Exception: pass` (`list_campaigns`) — **failures are invisible** |
| Fallback labelled? | **No.** The UI presents the static list as "Fetching active Whop campaigns directory…" and shows a "verified" tick |
| Estimated payout presented as verified? | **Yes, effectively.** `"verified": True` is hard-coded and the UI renders a check mark (`web/index.html:3821`); the earnings card is titled "Estimated Rewards" but computed from the invented CPM |

**The API attempt** (`_fetch_live_campaigns`): `GET {WHOP_API_BASE}/campaigns?limit=25` with
`Authorization: Bearer <key>`, mapping `cpm`, `budget`, `remaining`, `platforms`, `source_url`,
`tags`. Public documentation for a v2 `/campaigns` list endpoint on `api.whop.com` was **not
verified**; if it is wrong or the key is rejected, the code silently falls back to the static list, so
a user cannot tell whether they are looking at real contracts. Missing numeric fields are defaulted
(`cpm` → 10.0, `budget` → 10000, `remaining` → 5000), which converts "unknown" into a plausible number.

**Earnings are not real.** `earnings_summary` computes `views / 1000 * rate_per_1k` from
`creator["total_views"]`. A repository-wide search shows `total_views` is:
- default `0` (`creators.py:25`),
- settable through the creator update API (`creators.py:471`),
- written by **no production code path** — only `tests/test_whop.py:43` sets it (to 100,000).

Post views collected by `posting._stats` are stored per post and aggregated in
`posting.overview`, not in `creator.total_views`. Therefore the Whop page's "Total Clipping Views"
and "Estimated Rewards" stay at zero unless someone types a number into creator settings — and the
value is presented with the subtitle "Aggregated across your clipped posts", which is misleading.

**1-click onboarding** (`start_clipping_campaign`) creates or updates a creator from the invented
campaign: name, channel, `rate_per_1k`, footer, min/max length. It does **not** apply to any real
program and does not link the creator to a Whop contract.

---

## 4. Test evidence

| Suite | Result | What it actually proves |
|---|---|---|
| `test_campaigns.py` | **46 checks passed** | Content Rewards parsing from fixtures, dedupe, dollar-sign cleanup, platform allow-list, image proxying, detail page, hashtag extraction, 503 on failure, campaign add/edit/remove, limits, legacy migration |
| `test_campaign_rules.py` | 17 checks passed | Per-campaign rules override creator rules |
| `test_campaign_autopost.py` | 10 checks passed | Auto-post score threshold, gap, cap |
| `test_campaign.py` | 31 checks passed | Logo, tags, sentence titles |
| `test_whop.py` | 14 checks passed | **Asserts the invented values as truth**: `check("adin ross cpm", adin["cpm"], 8.50)` and a simulated 100k views → $850 "estimated earnings" |

The Whop test is therefore **not a correctness test**; it locks the fabricated constants in place.

---

## 5. Findings

| # | Severity | Finding | Evidence |
|---|---|---|---|
| C1 | **Critical** | 23 fabricated Whop campaigns marked `verified: True`, with invented budgets and CPM, shown as real | `whop.py:DEFAULT_CAMPAIGNS` |
| C2 | **Critical** | "Estimated Rewards" derives from `creator.total_views`, which nothing populates and which can be typed in by hand | `whop.py:earnings_summary`, `creators.py:471` |
| C3 | **High** | No provenance field anywhere (source, fetched-at, is-live, is-static, confidence) — an agent cannot separate real from invented campaigns | `campaigns._row`, `whop.list_campaigns` |
| C4 | **High** | Whop API failures silently fall back to static data (`except Exception: pass`) | `whop.list_campaigns` |
| C5 | **High** | No status/expiry fields for either source; an agent could pursue an ended campaign | `_row`, `DEFAULT_CAMPAIGNS` |
| C6 | Medium | Content Rewards staleness is invisible (no `fetched_at` in the response) | `campaigns.listing` |
| C7 | Medium | API pagination: `limit=25`, no paging; Content Rewards only parses whatever the first page embeds | `_fetch_live_campaigns`, `parse` |
| C8 | Medium | Budget prioritisation is a manual UI sort, not policy; no "budget nearly exhausted" filter | `web/index.html:3834` |
| C9 | Low | WAP and any other source named in the brief are absent; documentation overstates integration coverage | grep: no matches |

## 6. What must be preserved

`campaigns.py` is good, test-covered discovery code. Its parsing, caching, staleness fallback and
detail-page brief extraction should be kept and wrapped — not rewritten. The Whop module must be
quarantined behind a `source=static-demo` flag and its `verified` claim removed before any agent
consumes it.

---

## 7. Revision 2 — accepted remediation (Phase 1)

The project owner accepted the findings and imposed stricter treatment than Revision 1 proposed.

### 7.1 Whop quarantine (finding C1)

- Rename `DEFAULT_CAMPAIGNS` → `DEMO_CAMPAIGNS`; keep all 23 entries verbatim so nothing is lost.
- Every entry: `"demo": True`, `"source": "static-demo"`, `"verified": False`.
- `list_campaigns()` / `get_campaign()` propagate the three fields; `/api/whop/campaigns` exposes them.
- `start_clipping_campaign()` refuses demo entries unless `PEAKCUT_WHOP_DEMO=1`; with the flag the
  created creator is marked `demo_campaign=True`.
- UI (`web/index.html:drawWhopCampaigns`, badge at `≈3821`): persistent "Demo directory — not live
  contracts" banner, verified tick removed, demo rows cannot be started, loading text no longer says
  "Fetching active Whop campaigns".
- `tests/test_whop.py` is rewritten to assert demo labelling and refusal — **not** to assert the
  invented CPM values (C-4 in §4).
- Acceptance: no Whop API response can contain `verified: true`; a test greps the module for
  `"verified": True` and fails if found.

### 7.2 Views and money are four different numbers (finding C2)

Campaign earnings may **never** be derived from `creator.total_views` or from any aggregate view count
that lacks campaign attribution. The rewritten surface returns:

| Field | Definition | Evidence required |
|---|---|---|
| `actual_views` | Sum of `views` on `status="posted"` publications **attributed to this campaign** | Platform post record |
| `estimated_rewards` | `attributed_views / 1000 × campaign_rate`, only for a real (`demo is False`) campaign with a rate | Published campaign rate |
| `confirmed_rewards` | Sum of confirmed ledger records | Statement/invoice reference + date + amount |
| `paid_earnings` | Sum of paid ledger records | Payment reference on an already-confirmed record |
| `unattributed` | Views with no campaign attribution, reported separately | — |

Rules: unattributed views never multiply by a CPM; a demo campaign never contributes to estimates;
confirmed requires evidence (a bare number is rejected); paid requires a prior confirmation.

Storage for Phase 1 is `users/<uid>/earnings.json` (append-only) in a new `studio/earnings.py`, shaped
to map 1:1 onto the future `earnings_records` table. No database migration is performed.

Acceptance: typing `total_views = 100000` changes none of the four figures; every state has a test
(`tests/test_earnings.py`); the UI shows four separate labelled tiles.

### 7.3 What remains unchanged

`campaigns.py` (Content Rewards parsing, caching, stale fallback), `campaigns.read_brief`, the
campaign library in `creators.py`, and all campaign UI flows are untouched. **WAP remains absent** — it
is not in the inventory, not in the UI, and not planned (no implementation was found).
