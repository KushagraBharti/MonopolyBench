# Cloud inspection measurements

The table now opens at the current board. In game 01 the original browser processed all 2,302 commits to display 500 events. The new browser receives the greeting and one snapshot. Every saved game's initial window matched its final 500 events and latest committed snapshot exactly.

## Browser results

Each cell gives median / slowest in milliseconds. Cold means three loads with Chromium's HTTP cache cleared before each. Warm means five subsequent navigations in the same context. The server and filesystem were warm throughout.

| Page | Cold before | Cold after | Warm before | Warm after |
|---|---:|---:|---:|---:|
| Dashboard | 464 / 597 | 38 / 92 | 246 / 297 | 23 / 39 |
| Campaigns | 314 / 334 | 37 / 40 | 372 / 398 | 21 / 25 |
| Game 01 | 9,112 / 9,615 | 48 / 67 | 5,836 / 6,158 | 39 / 46 |

Median warm traffic, in bytes. GETs include the WebSocket upgrade. TCP counts include HTTP headers and compressed frames, excluding TLS and IP overhead. Decoded totals include browser cache hits and WebSocket text.

| Page | GETs | TCP sent | TCP received | Decoded |
|---|---:|---:|---:|---:|
| Dashboard | 10 → 7 | 6,724 → 4,795 | 1,228,051 → 65,626 | 1,225,003 → 885,930 |
| Campaigns | 6 → 3 | 4,026 → 2,086 | 1,194,153 → 57,328 | 1,192,391 → 878,918 |
| Game 01 | 11 → 8 | 7,792 → 5,710 | 1,359,473 → 90,590 | 18,591,664 → 1,108,236 |

The game stream alone fell from 17,688,978 to 218,428 decoded bytes. Median animation frames over 50 ms during a warm open fell from 26 to zero. During the extra 5.5-second observation on sample zero, the dashboard and campaign list each made one background API request instead of two. The game still polls job details every five seconds. No retries occurred in the timed samples.

## Method and limits

Compare `8591a7eb7` and `232d1e045` on one Apple M5 Pro with Python 3.14.7, Uvicorn 0.40.0, Node 24.21 and `VITE_MB_MODE=cloud npm run build`. The disposable SQLite fixture used the two Railway collections' campaign and cell rows, all 20 job ledgers (34,602 commits and 8,687 calls), event logs and cloud snapshots. It had a passing local preflight and no export rows. Actual downloads were exercised separately in demo mode. No MCP, provider call or external database participates in these page reads.

After login, navigate at 1366 × 768 to the dashboard, campaigns and game `6ede2b6ed07a47cc9c7f98bf28b2a257`. Time until a recent row, a campaign card, or both the board and turn 216 activity after commit 2302. Count bytes through a loopback TCP proxy, HTTP bodies via Resource Timing and messages before JSON parsing. Observe through 200 ms after readiness, extended to 5.5 s for sample zero. [All 48 observations](observations.csv) include traffic through those windows. Samples are sequential and machine load varied. The original warm campaign page was slower than cold. Treat timings as local ranges, especially on a fast network.

## Where the work went

- A separate seven-run SQLite trace of the old full reads and new list projections counted 171 → 12 statements per dashboard refresh and 134 → 5 for campaigns. Median process CPU was 105.7 → 6.6 ms and 115.3 → 3.5 ms respectively. The lists no longer read call ledgers on this completed fixture. Budgeted campaigns can still require a readiness check.
- Compact reads alone left about 893 KB arriving on the first dashboard observation including its refresh. Compressing only public assets and reusing versioned bundles brought that to 310 KB. The raw JS bundle remains 714 KB. Eleven local compression trials on JS and CSS gave 237,646 bytes at level 4 in 7.2 ms median CPU. Level 9 saved another 11,636 bytes but took 16 ms. Kept level 4. Route splitting could further reduce cold loads at the cost of more requests and chunk error handling.
- Kept the durable writer and independent viewer queues. A bounded first read avoids the historical work while preserving backpressure, resume and full replay. The API test interrupts launch after the first durable game. A browser double-click followed by a dropped response and retry created one mock game. All three replay reports in the downloaded ZIP passed.
- The old bundle worked against the new API. Serving full legacy responses to new dashboard and campaign tabs produced a reload option, then both lists recovered. A 1.2-second decision delay exposed the previous record's Copy controls before the fix. The same check now finds none. Keyboard entry, Escape focus return, reduced motion, bad login and repeated selections were exercised.

## Verification and visual comparison

`bash scripts/verify.sh` ran in 126.8 s before and 94.8 s after (one run each). Most variation came from unchanged suites. Seven import and placeholder checks were removed. Functional suites still import the packages. A deliberately wrong snapshot run ID failed the relocated assertion in the 200-turn engine test. Final counts were 589 Python passes, two existing skips and 36 UI passes. Both independent collection checks passed for 20 games and 23 external ZIPs.

The compact totals strip makes three full recent runs visible on the phone where one previously fit. On a laptop the wider run list keeps downloads beside the seats. Long campaign names have less horizontal space.

| View | Before | After |
|---|---|---|
| Phone, 390 × 844 | [Dashboard](before-390.png) | [Dashboard](after-390.png) |
| Laptop, 1366 × 768 | [Dashboard](before-1366.png) | [Dashboard](after-1366.png) |
| Wide, 1920 × 1080 | [Dashboard](before-1920.png) | [Dashboard](after-1920.png) |
| Switching decisions while loading | [Previous action still available](try-delay.png) | [Selection waiting for evidence](slow-decision.png) |
