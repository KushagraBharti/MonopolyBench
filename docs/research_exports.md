# Reading the research exports

Run journals are the evidence. The trace and summary tables are projections. Keep a game's original archive and its version labels when comparing old and new tables. These corrections do not alter an action, game event, model input or historical release.

## Trace analyzer v2 and failure taxonomy v3

The JSON envelopes and review label format remain v1. The [trace analyzer](../python/packages/telemetry/src/monopoly_telemetry/analysis.py) records its versions and source digests in the summaries. Finding IDs are unique **within one run and version**. Include both in joins. Do not transfer historical reviewer labels by row number.

- Count resolutions once. A restart can log another start for the same decision. A repeated resolution, mismatched action, conflicting participant or ambiguous event claim invalidates the affected join. In the twenty railway games and eight earlier games there are 10,687 starts and 10,685 unique resolutions with matching actions. The extra consecutive start in each of frontier 166 and 172 differs only in timestamps.
- A decision can emit a request for its successor. The request carries its own decision ID. Other events link through the resolution's explicit event IDs. A thread begins with its proposal or auction start event, even when the same property or exchange index recurs. An interrupted thread is censored. Event records name the actual counter author or respondent. Initiator and counterparty stay on the thread. A missing decision link is listed explicitly.
- A fallback has one failure row and one generated review item. Validation issues keep the attempt index and the response model when present. An unsuccessful retry is a separate outcome. A high rent or a bid above list is an observation. Neither establishes a mistake. The every-25th calibration sample skips decisions already queued and is a review aid, with no claim of representative sampling.
- Keyword matches are whole phrases within one channel and attempt. One candidate can cite several sources. The legacy 0.35 review weight has no statistical calibration. Even a matched private statement does not establish deception or a public promise.
- In asset flows, `amount` is the recorded purchase price, mortgage principal or release cost in game dollars. A zero-price creditor transfer stays zero. `count` is a building count. In cash flows sum only `CASH_CHANGED.delta`. Rent records explain movements already present in that ledger.
- A valid operator stop can leave a final unanswered menu with or without a decision start. Diagnostic traces retain its ID in `unanswered_request`, include the marker hash and count no resolution or failure for it. The separate replay report checks the engine boundary. Exclude these runs from completed-game analyses.

For a concrete discrepancy, inspect the first railway game's `run/events.jsonl` at sequence 124. Player p4 countered an offer initiated by p1. Its historical negotiation table attributes the counter to p1. At sequence 1455 the mortgage principal is 200 while the old asset-flow value is null. Across the twenty archived railway games, the 66 fallback decisions produced 132 historical failure rows and 198 queue entries labelled fallback. These are downstream duplication errors. They do not imply extra provider requests or change the study's liquidation denominator.

## Expanded game metrics v2

The [per-game analysis](../python/packages/telemetry/src/monopoly_telemetry/expanded_metrics.py) reads a complete journal, a summary and the board contract. It refuses to replace a report. For later use choose a fresh directory with `python/.venv/bin/python -B scripts/analyze_saved_game.py "$GAME" --output-dir "$FRESH_DIRECTORY"`.

| Question | Evidence and denominator |
|---|---|
| Did a player buy a deed directly? | Match the purchase to the same player's debit and amount. Distinguish direct, auction, trade and zero-price creditor receipts in `property_acquisitions.csv`. Reconcile auction purchases to final awards. |
| Did a counter revise the offer? | Compare both bundles from the original initiator's side. Changing speaker or reordering the same deeds is insufficient. Preserve the author of the final submitted offer. |
| Was the proposal accepted? | Count completed trades, including expirations. Show censored proposals separately. Use closed observed auctions for win and participation rates. |
| Who repaid a loan? | Follow the lien through each transfer. Record the originating and paying players. Only uninterrupted ownership counts toward same-owner cycle cost. A return to the bank closes a lien without a payoff. |
| What did servicing cost? | Sum recorded release charges above principal for the paying holder and interest charged separately on received trade bundles. A fee reported only at bundle level stays at player level. |
| Did cash recover? | Begin at the engine opening balance. Count each player's cash events through the first recovery of each pre-shock balance. Report censored shocks separately. Require the final ledger to agree with the run summary. |

The archived twenty-game cohort has 944 `PROPERTY_PURCHASED` events. The event name alone cannot distinguish 475 direct purchases, 72 auction wins and 397 creditor receipts. The first stored balance happened to equal the opening balance in all 28 archived games. The fixture below covers a later first snapshot. These generic projection issues need separate evidence before attributing an error to a paper's independent calculation.

## Offline regression checks

```sh
T=python/packages/telemetry/tests
MB_TEST_MODE=1 python/.venv/bin/python -B -m pytest -q "$T/test_snapshot_persistence.py::test_write_trace_failure_artifacts_from_logs" "$T/test_expanded_metrics.py"
```

One hand-built log includes reused auction and exchange keys, a counter, a failed retry and a malformed tail. It checks that they stay distinct and that the bad source cannot overwrite the queue. A hand-balanced ledger covers nested shocks, the two forms of bankruptcy, transfer fees, a counter with unchanged terms and paired purchase debits. A changed action or dollar fails publication. No saved run, engine, LLM or service is required.
