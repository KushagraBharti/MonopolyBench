# What a saved game can establish

Ask what a player could see, what it chose, what the engine applied and what happened next. A journal can answer the last two questions directly. The first two require the delivered prompt, tool menu, raw responses and validation record. Read the [review procedure](analysis_process.md) alongside the [export commands](analysis_automated.md) and [measured corrections](../docs/research_exports.md).

## Choose the denominator first

| Question | Unit to count | What can go wrong |
|---|---|---|
| How often did a player buy? | A resolved decision offering a direct purchase, with the corresponding applied action and debit | A player can acquire a deed at auction, in trade or from a bankrupt debtor. An acquisition count alone supplies no opportunity denominator. |
| Was a bid successful? | A closed auction where the player bid | A recorded dropout is evidence of participation in the process. The player may never have placed a bid. A truncated auction has no observed outcome. |
| Did a counter change the offer? | Adjacent offers, oriented to the same side, in one uninterrupted thread | The author changes sides. Compare cash, deeds and cards in both directions. A final counter can come from the original respondent. |
| Did the counterparty accept? | For proposal-level success, resolved threads including expirations. For individual responses, actual decisions on a pending offer | A thread can end with the initiator accepting the respondent's counter. These are separate rates. |
| Who bore a mortgage cost? | A deed from origination through repayment, return to the bank or last observation | A transferee can pay off someone else's loan. Subtract principal for financing cost. Count any bundle transfer fee once at player level. |
| Did cash recover? | Each debit of at least 200, through the first later balance at or above the prior balance | Nested shocks can recover together. Delays count the affected player's cash events. Give the unrecovered count alongside the mean for recoveries. |
| How reliable was the agent? | Resolved choices for application and fallback rates, physical attempts for validation and provider failure rates | A deterministic fallback can produce a legal move after a model failure. Include unlinked attempts and charges separately. |
| Who won? | One terminal game under its recorded win condition | Separate elimination from turn limit, administrative stops and unresolved games. A seat's estimated wealth is a valuation convention. |

Some denominators require checking the original legal menus. The [automatic exports](analysis_automated.md) describe observed events and responses. They do not reconstruct unobserved opportunities or estimate what a different move would have earned.

### A count worth challenging

The twenty railway journals contain 944 events named `PROPERTY_PURCHASED`. The associated cash movements and prior owners separate 475 direct purchases, 72 auction awards and 397 creditor transfers. Treating all 944 as purchase choices nearly doubles that count. For a new source, trace a matched debit, an auction close and a transfer from a bankrupt owner. A missing debit, inconsistent owner or duplicate award invalidates that classification. The [export guide](../docs/research_exports.md#expanded-game-metrics-v4) lists the row keys and limits.

## From behavior to evidence

- **A case** needs source IDs, visible information, the alternative explanation and the later outcome. For example, preserving buildings while paying a bill could follow from an unconditional preference for mortgages. Inspect the legal alternatives before calling this planning.
- **A frequency** needs a frozen eligibility rule, all identified units, counts of missing and censored units, and denominators by condition. Report the pooled fraction and distinguish it from an average across games. Reweighting can change the result.
- **A strategy comparison** needs a controlled contrast with common information and budgets. Fix opponent pool, seat rotation, rules, prompt and tools. Record route, order and retries. Reuse a seed only for declared paired comparisons. A changed action can change subsequent random draws. Pair by the original assignment, even if trajectories diverge.
- **An inference** needs independent assignments. If seats, orders or repeats share a seed or portfolio, preserve that block for uncertainty calculations. Seats affect one another. Do not count a game's decisions as independent games. Report how interrupted or missing blocks could change the sign. Avoid selecting a winner after searching many endpoints.
- **A generalization** needs held-out settings. Changing the rules, route, opponent mix, context or financing menu changes the population. A one-step mechanical optimum under a stated objective does not establish a better game policy.

No automatic label here establishes bargaining skill, intent, deception or collusion. See the [evidence requirements](analysis_process.md#review-communication) for the distinction between a candidate and a supported interpretation.

## Earlier work

The [September plan](../docs/two_paper_plan.md) and [older campaign documents](../docs/research_protocol/README.md) preserve design proposals. The [two-game review](../docs/research_raw/two_game_review_2026-08-06.md) is raw historical output. Its local download links and provisional labels have no authority over the current workflow. The [original analysis memo](https://github.com/KushagraBharti/MonopolyBench/blob/8591a7eb77e47159ffc6ef1c3c0fc3ad478d5e23/analysis/analysis.md) retains the longer metric catalog, hypotheses and scenario ideas. [Recovery instructions](analysis_process.md#recover-the-older-text) include the source digests.
