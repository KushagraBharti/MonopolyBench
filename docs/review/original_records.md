# Check the original records without replaying a game

From the repository root with Python 3.11 or newer, run

```sh
python3 -B -m analysis.financing.evidence
```

This command imports only the standard library and the two verifier modules. It reads the existing files, prints counts and writes nothing. It needs the [November release](../research_raw/paper_finalization_2026-11-14/integrated/README.md), [October audit](../research_raw/paper_adversarial_2026-10-29/executable_audit/) and canonical game folders in a full checkout. It uses no network, model, engine, policy, resampling or stored analysis tables from the generic game exporter.

## A debt from input to count

Use game 12, [decision 190](../../saved_games/railway-research-12-games-2026-10-25/game-12-166turns-df2b82ca/run/decisions.jsonl#L381). All line numbers below are one-based. Event sequences and decision numbers are zero-based.

1. The [cohort](../research_raw/paper_finalization_2026-11-14/integrated/sections/cohort_table.tex) fixes seed 2573692901 and rotation four. On turn 74 player p3 owes p2 $500 for rent. The start record on line 381 shows $53 in cash. Its listed mortgages total $130. Selling all buildings would yield $225. That gives $408 before any new mortgage capacity, leaving $92 to find. Including the other unmortgaged deeds raises the arithmetic upper bound to $748. An upper bound alone cannot establish reachability.
2. Line 382 and [action line 191](../../saved_games/railway-research-12-games-2026-10-25/game-12-166turns-df2b82ca/run/actions.jsonl#L191) record a declaration on the first attempt. [Events 1264–1277](../../saved_games/railway-research-12-games-2026-10-25/game-12-166turns-df2b82ca/run/events.jsonl#L1265) contain a bankruptcy marker. A creditor's receipt of remaining assets does not settle the bill.
3. This is row 97 of the [188 openings](../research_raw/paper_finalization_2026-11-14/integrated/data/episodes_188.json). The observation contributes one to the payable denominator of 131, zero to its paid numerator of 128 and one to the 16 openings that require released collateral.
4. Contrast the two $50 payments on turn 89 in the same game. Decisions 223 and 224 concern different creditors. Even equal amounts on the same turn can be separate debts. In game 19 decision 263 a single financing action funds successive $50 card transfers. Count the obligation faced at the decision, not each following debit.

**Two different ways to pay the same bill.** Both paths start at the recorded decision. Neither path happened in the game.

| Recorded alternative | House sales | Mortgages | Cash after paying $500 |
|---|---|---|---:|
| [Six moves in the November certificate](../research_raw/paper_finalization_2026-11-14/integrated/data/historical_audit_results.json#L14635) | Illinois, Indiana, Kentucky for $225 | Baltic $30, Illinois $120, Indiana $110 | $53 + $225 + $260 − $500 = $38 |
| [Seven moves on the mortgage-first branch](README.md#opposite-priorities-identical-payment-sets) | Kentucky, Indiana, Illinois for $225 after the first three mortgages | Baltic $30, Oriental $50, Vermont $50, then Kentucky $110 | $53 + $130 + $225 + $110 − $500 = $18 |

The read-only checker follows all 18 recorded financing moves in the three November payment witnesses. It checks the linked decisions, event hashes, house sales and mortgages against the board, the final debit and creditor, and the reported balances of $38, $43 and $180. It does not execute a witness or prove legality from scratch. The separate mortgage-first path requires the historical branching command.

## What gets checked

- [Source checks](../../analysis/financing/evidence_sources.py) start from a separately pinned ZIP digest, compare the embedded and local manifests and match all 95 payloads on disk and in the archive. They bind the 53 release inputs, other source inventories and October audit dependencies. They check 66 quoted spans from 63 registry records, 16 initial text references, 29 focal fields and 21 additional assessment fields. Those 132 references overlap. Checking offsets and hashes cannot establish the truth of a label or the placement of a quote on a PDF page.
- [Journal checks](../../analysis/financing/evidence.py) verify five distinct seeds with four cyclic seat rotations each. They compare the cohort table, game configuration, winner, seat, saved replay reports, the October action bytes, each canonical event hash and the full event stream digest. They bind one start, one resolution and one applied action to each of 6,989 IDs and compare event ranges, requests and responses. There are 8,679 attempts and 50,918 events. The saved replay statuses are historical.
- The verifier starts from **all** liquidation decisions and closes an obligation on its bill-specific cash transfer or bankruptcy event. It checks the entire sequence against the two inherited tables and the first-response extract. The 338 decisions have 101 additional attempts, zero fallbacks and 188 openings. All 66 game-level fallbacks match separate default records. The 60 bankruptcies split into 56 declarations and four final mortgages. Their prior certificates split differently, into 56 upper-bound failures, one hotel lock and three payment witnesses. Game 7's certificate starts at decision 339, one move after opening 338. The additional opening search is separate prior evidence.
- The checker compares membership of the 131 payable rows, the 16 requiring collateral release, the 21 additional assessment rows and the 30 with buildings and sufficient initial mortgage capacity. The 28/30 preservation count becomes 27/29 when the menu actually offered a sale. Immediate mortgages cover the bill by selection. Mortgage priority therefore keeps every building. Sale priority necessarily sells on 29 entries. The remaining opening offered no sale.
- All 920 offer responses link to the previous proposal or counter and the recipient's displayed terms. For 918, acceptance was legal. Color completion is checked against the two visible portfolios and the board, with each counter oriented to its author. Opening swaps completing only the author versus neither had 95/116 versus 37/72 rejections. Excluding Grok authors leaves 90/108 versus 24/36. The checker verifies these cells per seed and overall. The [reported resampling ranges](../research_raw/paper_finalization_2026-11-14/integrated/sections/stability_rows.tex) remain inherited. Repeated bargaining within a game does not add independent seed blocks.

## Engineering scope and falsification

Six archived scripts perform partly different tasks, including writing manuscript tables. Counting their decision-log reads from the [loop bodies](../research_raw/paper_finalization_2026-11-14/integrated/tools/) and source file sizes gives 20, 20, 66, 47, 20 and 16 full reads in the order listed in the release guide. That is 189 logical reads and 3,646,492,315 bytes. The verifier hashes and parses each journal on the same pass, measuring 20 reads and 370,886,752 bytes. This is 89.8% fewer decision-log bytes for the narrower verification workflow. It is **not** a matched timing comparison or a physical disk measurement. It excludes the ZIP, event logs, actions and other files. It does not regenerate any of the 79 release paths.

To challenge the joins independently of the outer byte pins, substitute a changed in-memory table after archive verification. For example, the following must raise a duplicate-record error even with Python assertions disabled.

```sh
python3 -OB - <<'PY'
from unittest.mock import patch
from analysis.financing import evidence
data = evidence.release()
data["episodes_188"][-1] = data["episodes_188"][0]
with patch.object(evidence, "release", return_value=data):
    try:
        evidence.census()
    except ValueError as error:
        if "Repeated record" not in str(error):
            raise
        print("Rejected the duplicate")
    else:
        raise SystemExit("Duplicate passed")
PY
```

The same check rejected an incorrect counter author, changed debtor cash, a payment relabeled as bankruptcy, the wrong creditor on game 12's repeated $50 obligation and the wrong denominator on the restricted swap table. After loading the verified archive into memory, substituting $18 for $38, omitting a sale, changing the creditor even with a new event digest or replacing Baltic with Illinois each failed the witness check. None of these checks changes a historical file.
