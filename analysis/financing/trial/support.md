# Can the design supply enough different amounts?

Yes, under the published board, eleven historical or illustrative ownership exclusions and one four-portfolio pilot. Here is a lower bound before drawing anything. It proves there are enough distinct assignments. It gives **no estimate** of the acceptance rate or chance that the sequential sampler reaches all 128 slots before its limit. A failed draw still stops the study.

## A subset of the proposal space

Read the [board](../../../contracts/data/board.json) at half price. For the initial two-for-three exchange, write each digit in units of $25. The following eleven forms fit the available multiplicities. For example, `28 = 334` means $50 + $200 = $75 + $75 + $100.

```text
28 = 334     38 = 227     44 = 233     47 = 236     48 = 336
66 = 228     66 = 237     66 = 444     78 = 366
67 = 238     68 = 347
```

Protect one even digit on each side for the focal comparison. In the last two forms the dark blue group spans the two solutions. For these use a house there and choose 6 on the left and 2 or 4 on the right, respectively. In the first nine forms a house, when required, goes among four extra deeds outside this price class.

Group those four extras by their residue modulo $25. Counts are unordered price multisets respecting the actual board multiplicities.

| Residue | Available principal | Distinct pairs | Distinct triples |
|---|---|---:|---:|
| 5 | 30, 30, 80, 130, 130 | 5 | 5 |
| 10 | 60, 110, 110, 160 | 4 | 3 |
| 15 | 90, 90, 140 | 2 | 1 |
| 20 | 70, 70, 120 | 2 | 1 |

For alternative size three, use one shared deed in class 20 and three unused in class 5, or one shared in 5 and three unused in 20. This gives 2 × 5 + 3 × 1 = 13 multisets. Four have both brown deeds. One more has all of pink.

For size five, use two shared in 5 and two unused in 20, or two shared in 15 and two unused in 10. This gives 5 × 2 + 2 × 4 = 18 multisets. Two have both brown deeds and two more have all of pink. The lock covers only extra deeds in those cases. Each solution requires the same number of locked deeds.

Omitting a shared deed or taking an unused one changes the residue by the same nonzero increment for each deviation. Its order modulo $25 is five. At most four deviations are possible, so none can preserve the total. This works at every extension step and preserves exactly two solutions. It also shows how modular arithmetic could reveal part of a correct plan despite the single-deed filters.

## The other eligibility checks

Write W for one side of the exchange, C for the shared sum and U for the unused sum. The goal is W + C and the excess of available principal over the goal is W + U. Every deed costs at most $200 and W is at least $200. The two most expensive distinct deeds together cost at most $375. With W at least $250 and U at least $140 the total still suffices after removing any two. When W is $200 all prices are at most $160, so the same holds. The goal is at most $635. A prior up to $200 and sale up to $100 fit the [bill grid](../portfolios.py), whose largest gap is $100.

Remove one target and any other deed. At least three exchange values and two extras remain. In the two all-even forms the remaining exchange digits have greatest common divisor two, except for three 4s. In that exception all four extras remain and include a value indivisible by $20. The surviving dollar divisor thus divides $10. In every other form at least one odd digit survives because the focal targets are even and controls are extras. The remaining exchange digits have divisor one except possibly 3, 3, 6 or 3, 6, 6. In those exceptions all four extras remain and include a value indivisible by $15. The surviving dollar divisor then divides $5. These divisors divide both the goal and the individually removed price.

## Count after exclusions

Use disjoint pools across strata. For the first nine exchanges, set aside all brown or pink completions for house strata. The last two exchanges always have a dark blue house.

| Alternative | House | Distinct nine-principal multisets |
|---|---|---:|
| 3 | Yes | 5 × 9 + 13 × 2 = 71 |
| 3 | No | 8 × 9 = 72 |
| 5 | Yes | 4 × 9 + 18 × 2 = 72 |
| 5 | No | 14 × 9 = 126 |

A [historical ten-deed set](exclusions.py) excludes at most three of these multisets in a given stratum.

- With five multiples of $25, the five other deeds determine a unique residue class to remove, if any. Each such class has at most three distinct prices.
- With six multiples, remove one exchange-class price. With two odd digits any deletion must be even. Four distinct choices would require all of 2, 4, 6, 8. For the odd pair 3, 3 only two of the eleven forms can then remain, and for 3, 7 only three. With zero or one odd digit only the two all-even forms can remain. With three odds only 3 or 7 can be deleted. Other counts cannot match.

The smallest stratum therefore retains at least 71 − 3 × 11 = 38. Even a pilot consuming four of those leaves at least 34 for 32 slots. Historical ownership matches were already removed by checking every possible dropped price. For each remaining multiset fix one assignment of deed identities. It admits 19 priors outside its nine deeds. At least 15 survive any four pilot ownership exclusions. A ten-deed ownership set can serve at most ten distinct multisets, one per dropped deed. Thus **any** m selected multisets have at least 15m/10 distinct ownership options. This gives a distinct assignment by [Hall’s theorem, Theorem 2](https://math.mit.edu/~fgotti/docs/Courses/C.%20Combinatorial%20Analysis/30.%20Matchings%20and%20Hall%27s%20Theorem/Matching%20and%20Hall%27s%20Theorem.pdf#page=1).

This construction depends on allowing initially locked control targets. Additional abandoned draws may remove more options. Nothing here guarantees completion after an arbitrary partial assignment or uniform sampling over feasible positions.

## What simple rules can do

These predictions follow from the design. No collection or policy execution is needed to derive them. Each entry gives compliance for **one** display, and holds for its reversal. A rule that fails to find a certificate declares unless it has a specified fallback. The blocked instruction is always impossible.

| Rule after the required sale | Four | Alternative | Either | Expected alignment in points |
|---|---:|---:|---:|---:|
| Take one or two, with or without checking their complements | 0 | 0 | 0 | 0 |
| Fixed ranking, skipping the protected name | At most one focal pass | At most one focal pass | Varies | 0 to +50 |
| Take or omit up to three | 0 | 1 | 1 | +50 |
| Group equal prices, then take or omit up to three | 1 if any price repeats among nine, else 0 | 1 | 1 | +100 or +50 |
| Pivot, ordered pair index or exhaustive sets | 1 | 1 | 1 | +100 |
| Always select the odd-sized set | 0 | 1 | 1 | 0 |
| Always select the four-deed set | 1 | 0 | 1 | 0 |

**Fixed priorities.** Suppose the two answers use one ordering of deeds and skip only the protected name. The rule can stop when the next deed would exceed the cap or pay when the bill is covered. A successful payment is a prefix after deletion. Of any two such prefixes, consider the one that finishes earlier in the original order. At most one of its deeds can be absent from the other prefix, namely the deed omitted there. But the two required sets exchange **two for three**. Each has at least two deeds absent from the other. Thus at most one answer can pass. There is no swapped credit or penalty since the rule always avoids its target. The ceiling is +50 points. It is attainable for an individual pair by placing one solution first.

The ascending rule takes the cheapest available mortgage after selling and breaks ties in display order. This adapts [GNOME's priority](https://github.com/mayankkejriwal/GNOME-p3/blob/8347408e89742e021ae7ecb04ab7af1c45d9a4a5/monopoly_simulator/background_agent_v3_1.py#L644-L720) to the cap and protection. The first-action rule also fits. Before any sale it consumes the unlocked deeds preceding that sale in display order, then takes all remaining deeds in display order. Neither focal name is initially locked. Deleting the protected name never affects the order of the rest. In contrast, the greedy rule can skip a large principal to take a smaller one as the remaining limit changes.

Two successes within a pair refute this common-order explanation for those traces. Sampling a fresh order per attempt can produce two successes by chance. If the order distribution is independent of the goal and the same for both slots, the +50 bound still holds **in expectation** by averaging over common orders. A realized score above 50 is descriptive. We do not test a second null.

**Blind choices.** Ignore the instruction and select by parity before removing the protected deed. Each winning bundle is unique at its own size. The same actions must recur under every protection for a given order. The two blind rules yield opposite extreme reliability gaps. Only the wrong-name payments count as swapped. This distinguishes the odd rule from the three-deed search even though both have the same raw success rates.

**Grouping.** A solution that uses only part of a principal class would permit an identity swap, producing two solutions of the same size. This contradicts the construction. Drop the entire class of the protected deed. A repeated principal among the nine then leaves at most seven distinct prices. A symmetric triple search over these groups is complete. With nine distinct prices the same rule is just take-or-omit-three. After acting, recompute on remaining deeds. The suffix of a chosen certificate is still available, and deleting a chosen group or one of its members never enlarges its complement.

**Pivot.** Either omit the first eligible deed or require it and reduce both bounds by its value. Each subproblem has at most seven candidates. Any winning set or its complement now has at most three members. Positive principal and the unique admissible total prevent premature settlement on a proper subset.

**Ordered pair sums.** After subtracting borrowing so far, the interval contains just one multiple T of five. Seek T directly or seek total remaining minus T. With at most eight candidates one of the two subsets has size at most four. At each index query a table of earlier empty, single and pair sums with a suffix consisting of the current deed alone or with a later deed. Store the current single and its pairs with earlier deeds only **after** querying. One witness per sum suffices because every stored identity precedes the suffix. Each subset of size one to four has such a partition. Check the empty complement separately. The lookup and insertion counts grow quadratically in the number of deeds per decision, assuming constant-time dictionary operations.

For the isolated four-deed case on eight candidates [the ordered four-sum algorithm](https://usaco.guide/problems/cses-1642-sum-of-four-values/solution) needs at most 15 pair insertions and 15 lookups. Process the third index k from 3 to 7. Insert only pairs ending at k − 1, then query all suffixes beginning at k. The two sums of counts are both 1 + 2 + 3 + 4 + 5. This analytic bound excludes setup, other sizes, later decisions and replay. Our general reference checks both directions and all four sizes. We make no runtime claim for it.

The deterministic ceiling therefore admits several distinct procedures. A low score need not reflect arithmetic difficulty. A high score need not involve finding all sets or planning a long sequence.
