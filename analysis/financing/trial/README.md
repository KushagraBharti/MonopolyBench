# Protected-deed study operator guide

[Protocol and limits](protocol.md) · [Prior evidence](../../../docs/review/README.md) · [Example routes](routes.example.json)

**Status: prepared for review, unrun.** There is no authorization for a new draw, model call or expenditure. Only the first section is a software check. Use a clean checkout of the complete study stack with LF line endings. A later source change invalidates a frozen run. Keep a copy of the exact revision, its lockfile, the phase directories and the separately recorded hashes.

## Offline checks

From the repository root, use the project's locked Python workspace. The tests use a local HTTP mock and literal board positions excluded from the real sampler.

```sh
(cd python && uv sync --frozen --all-packages --python 3.14.7)
P=python/.venv/bin/python
T=analysis.financing.trial
"$P" -B -m "$T.prepare" plan
MB_TEST_MODE=1 "$P" -B -m pytest -q -p no:cacheprovider -W error::pytest.PytestUnraisableExceptionWarning analysis/financing
python/.venv/bin/ruff check analysis/financing python/packages/arena/src/monopoly_arena/financing.py
```

## Before any future pilot

- Review the scientific protocol, declare one primary configuration and decide whether additional routes justify their cost. The four entries in the example are **historical templates**. Confirm each current model ID, provider name, endpoint slug, BYOK policy, rate ceiling and full exposure before use. Delete unused routes before freezing. Never put credentials in these files.
- Choose an unused private directory on a local filesystem. Open only one writer. Do not place a SQLite journal on a synchronized folder or network share. Keep the same path for resumption. Put the reviewed configuration at `$R/routes.json`. Use a decimal string for the reserve and exact JSON numbers for per-million token price ceilings. Every pilot requires an explicit carry-in balance including previous pilot spend and outstanding holds. The [earlier receipts](../../../docs/review/receipt_totals.md) set a minimum of $8.37 and give illustrative costs and durations. A previous budget grants no new authority.
- The four-template schedule has 256 pilot and 8,192 confirmation episodes. The maximum is 2,304 and 73,728 model calls respectively. At an **illustrative** 4.5 requests per episode, multiply 288 and 9,216 by each route's estimated dollars and seconds per call, then sum. Include the largest full-call reserve above expected spend. Under the templates that reserve is $11.54. An estimate is never a hard spending bound.
- The safety check takes the highest input or cache rate times full context, plus the higher of reasoning and output rates times the published maximum output (full context if unspecified), plus the per-request price. For BYOK it also includes OpenRouter’s [standard 5% charge](https://openrouter.ai/docs/guides/overview/auth/byok) on that amount, without relying on unused account allowances. It compares the result with the operator's reserve for each matching in-cap endpoint. Check unlisted tiers, other account fees and provider-specific limits separately. No client can guarantee a provider's final charge. A breach stops collection. Route and account controls must be configured independently.
- The API's [routing price ceilings](https://openrouter.ai/docs/guides/routing/provider-selection#max-price) are per million tokens. [Endpoint listings](https://openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model) supply per-token rates. A base slug can match several variants. Use a specific slug to narrow it. A provider pin alone cannot enforce the payer. Review [BYOK fallback settings](https://openrouter.ai/docs/guides/overview/auth/byok) in advance. Only a matching payer is accepted. The operator does not change account settings.

## Commands reserved for an authorized operator

The following commands **create study inputs**. Set `R` to a new path under ignored `output/`, `OPENING` to the reconciled prior USD amount and `CAP` to the reviewed cumulative ceiling including that opening amount. Carry earlier draws from the same revision with repeated `--exclude PATH_TO_PHASE`. For a previous source revision, use `--carry PATH_TO_DESIGN_JSON EXTERNALLY_RECORDED_SHA256`. Keep every original. The new phase stores private copies of the specified exclusion sources under `parents/` and rechecks them during verification. These files never enter requests or the review ZIP. The operator cannot discover abandoned runs on other machines.

```sh
"$P" -B -m "$T.prepare" draw "$R" --phase pilot
"$P" -B -m "$T.prepare" verify "$R/pilot"
"$P" -B -m "$T.collect" freeze "$R/pilot" --routes "$R/routes.json" --prior-usd "${OPENING:?}" --ceiling-usd "${CAP:?}"
"$P" -B -m "$T.collect" status "$R/pilot"
```

The first command prints a commitment after writing `draw.json` and **before** selecting any case. It covers the portfolio seed and separate random assignment bits. Save it separately. Review the private `draw.json`, `design.json` and `collection/plan.json`. Save the design and plan digests independently with the approval. Never transmit these materials to a respondent. Publish no unreleased portfolios, raw responses, account data or generation IDs.

If the process dies with only the commitment, restore its exact checkout, Python version and parent files. Set `DRAW` to the recorded commitment. Use `"$P" -B -m "$T.prepare" recover "$R/pilot" --draw-sha256 "${DRAW:?}"` to finish that same draw. Substitute `confirm` for an interrupted confirmation. Recovery refuses a changed source, completed design, collection, report or failure. If the draw fails a scientific check, stop. Retain `failed.json`, including any accepted prefix, and its printed digest. Only a future amended protocol may use `--carry PATH_TO_FAILED_JSON SHA256` to exclude those cases. Never select another seed to rescue a failed phase.

The draw commitment and its parent copies appear together. Likewise, `freeze` publishes the plan and initialized database together under `collection/`. If initialization is interrupted and that directory is absent, repeat only `freeze` against the same verified design. If it exists, use `status` to recover the plan digest. A partial or damaged collection from older software needs inspection. Never remove or replace it to regain eligibility. Ignore hidden staging directories for execution and keep any contents private.

**Paid operation.** Only after approval of that phase and plan, supply `OPENROUTER_API_KEY` in the process environment and set `PLAN` to the approved plan SHA-256. The test environment variable must be absent. The first network action checks all pinned routes. The operator checks again at restart and hourly, with the full pricing responses preserved locally. For a pause add `--max-requests N`. Omit it to finish. Repeat the same command after interruption. The active writer holds an exclusive lock across requests. Use `status` after it exits.

```sh
"$P" -B -m "$T.collect" send "$R/pilot" --approve-plan "${PLAN:?}" --ceiling-usd "${CAP:?}"
"$P" -B -m "$T.collect" status "$R/pilot"
```

The operator writes a durable attempt and its exact request before each POST. It uses one nonstreaming request at a time, no retries or redirects, a 15-second connection timeout and a 900-second read timeout. It counts identical requests at distinct scheduled positions separately. It stores identical prompt bytes once, with compressed raw response bodies and no authorization headers. Hashes refer to the logical UTF-8 request and received response body. Neither body length includes TLS, framing or headers.

The v2 ledger records each endpoint listing attempt before its GET, including interruptions and error responses. Only a successful, validated listing may authorize an attempt. A paused process can repeat the price check. In `summary.json`, `storage` separates price-check responses from model traffic. A GET has no request body. `request_bytes` counts prepared model bodies, including reservations whose transmission is unknown. `request_bytes_with_http_response` counts the subset with an HTTP response. Use each field's `observed_sum` and missing count when a total is unavailable. The ledger does not measure wire traffic.

A missing receipt retains its full reservation, even if the process died before transmission. [OpenRouter can report a failure inside HTTP 200](https://openrouter.ai/docs/api_reference/errors-and-debugging). A provider error on the response or any choice stops collection and holds at least the reserve, including when an answer looks legal. An ordinary refusal or length limit counts as a model outcome and ends that episode. A duplicate generation, route discrepancy, unknown charge, overrun or transport failure ends collection. Credit routing counts the router charge once. BYOK requires zero router credits and a verified upstream charge. A nonzero router amount with a matching BYOK payer stops as `byok_credit_charge`. Reconcile both amounts. A fee is possible and cannot be inferred from the two amounts alone. [Usage fields](https://openrouter.ai/docs/cookbook/administration/usage-accounting) are preserved verbatim. The archived `usage.include` request field is now deprecated and has no effect. It stays in the identical request serializer. Missing cost never means zero. Budget and integrity failures cannot trigger a new request on the same slot. If catalog access fails, resolve the operational issue and resume the same locked plan. Never restore an earlier database to resume. Record unresolved charges outside the scientific analysis too.

The account reports the opening amount, cumulative ceiling, verified phase spend, holds and their combined exposure. The remaining amount is unavailable while a hold is unresolved. A hold is a provisional amount pending reconciliation. Charges support up to 18 fractional decimal places after trailing zeros. Additional significant digits stop the phase and round the hold up. An unreadable amount or one outside the supported range of zero to $100 million requires manual reconciliation. Preserve the original bytes. Never infer the final bill from a hold.

A completed schedule or a billing stop seals the phase automatically. A deliberate early termination is irreversible. To abandon a paused phase run `"$P" -B -m "$T.collect" close "$R/pilot"`. Record the closed ledger digest in a separate location. The database keeps raw data private. Its hash detects subsequent changes only in comparison with this independent record.

## Grade a closed phase

The following offline commands apply to both phases. Use the SHA-256 recorded at closure as `LEDGER`. Start with `PHASE=pilot`. After confirmation repeat this section with `PHASE=confirm` and that phase's digest. Run `grade` once, preserve the printed manifest hash separately, then use `verify` to reproduce all output bytes in a temporary directory. Keep the original Python, zlib and source versions.

```sh
PHASE=pilot
D="$R/$PHASE"
"$P" -B -m "$T.report" grade "$D" --ledger-sha256 "${LEDGER:?}"
"$P" -B -m "$T.report" verify "$D" --ledger-sha256 "${LEDGER:?}"
"$P" -B analysis/financing/trial/review.py "$D/analysis/review.zip"
```

- Start at `analysis/report.md`. Check assigned minus swapped first, then joint reliability, both directions of the length contrast and the missing-outcome bounds. Only a complete primary confirmation receives intervals and a randomization test. The full tables, capped and uncapped scores, per-portfolio effects, movement, usage and cost reconciliation are in `summary.json` (`financing-results/v4`). The first mortgage count includes blocked cases. Safety requires a viable opening and uses `evaluated_first_mortgages`. Sequence, sorted actions and terminal grade share a complete-panel denominator. `within` compares the repeats in each order. `matched_between` compares orders at matching repetitions. `between` uses all four cross-order pairs. Observed p95 is the value at rank ⌈0.95 × known⌉. Latency includes timed transport errors. A missing receipt is distinct from a recorded transport failure. `observed_sum` excludes missing values. A missing measurement leaves `total` null. Reasoning and completion counts may overlap.
- `episodes.jsonl.gz` contains one row per scheduled episode including unstarted slots. `attempts.jsonl.gz` lists reservations, keyed by route, zero-based schedule slot and step. `references.jsonl.gz` contains deterministic controls once per display. Read `review_queue.json` for failures, unstarted slots, missing core token counts, output overruns and seeded samples of ordinary and blocked cases. Inspect the attempt rows for each flagged slot.
- The private `financing-review/v4` ZIP adds the matched three-by-three table and the ascending-principal reference to version 3 of the study. It contains cases, exclusions, allocation, schedule, route aliases with model and endpoint, board, action traces and a standalone checker. Run the trusted source copy of `review.py` above. It verifies the historical list digest, disjointness, design constraints, schedule, cash, stopping consistency, signed and paired counts, the full matched outcome table, fixed-priority ceilings, signed bounds and the exact test. It cannot establish which actor supplied a trace, why a stop occurred, whether every prior exposure was disclosed, how random the assignments were or how an action was chosen. The receipt ledger, raw prompts, replies, generation IDs, charges and bootstrap ranges remain outside the ZIP. Keep it private until separate release approval.

Review raw failures and a sample of ordinary responses. Set `REPORT` to the separately saved report manifest SHA-256 from `grade`. The following **private** archive contains the original requests and replies. Never include it in the smaller independent review ZIP.

```sh
"$P" -B -m "$T.report" pack "$D" --ledger-sha256 "${LEDGER:?}" --report-sha256 "${REPORT:?}" --out "$D/traces/queue"
```

This verifies the queue against the pinned report and walks the sealed ledger once. Inside `traces/queue/traces.zip`, read `index.json` to find each route and zero-based slot. Each attempted selection appears once even when several flags overlap. Unstarted slots stay in the report. To restrict the export, repeat `--group` for any of `failure_or_missing`, `ordinary`, `blocked`, `missing_token_counts` and `above_requested_output`. For one attempted slot only, choose `ROUTE` and `SLOT` from the queue and use the command below instead. Each destination must be new and outside the original evidence.

```sh
"$P" -B -m "$T.report" extract "$D" --ledger-sha256 "${LEDGER:?}" --route "${ROUTE:?}" --slot "${SLOT:?}" --out "$D/traces/$ROUTE-$SLOT"
```

Inspect the events, applied actions, engine decisions, original request and reply bytes, then the snapshots. The supplied prior pledge has no respondent request. A post-payment decision may appear at the end but receives no reply. Reconstruct the opening from the saved debt fixture and `game.Position`. A normal seed-only game replay cannot install its special starting cash and deeds. A response missing after a crash has a reservation and metadata only.

## Confirmation

Only after complete pilot closure, verified analysis, review of raw pilot failures and a decision to keep the protocol unchanged, set `PILOT` to the **report SHA-256** printed by the pilot's `grade` and `verify` commands. This is the digest of `analysis/manifest.json`. It binds the reviewed files to the pilot design, collection plan and closed ledger. The draw checks all of these before selecting confirmation cases. Human review and permission remain separate. Reconcile spending. Set `CAP` to the separately authorized cumulative ceiling. Use the same root, source and configuration.

```sh
"$P" -B -m "$T.prepare" draw "$R" --phase confirm --accept-pilot "${PILOT:?}"
"$P" -B -m "$T.prepare" verify "$R/confirm"
"$P" -B -m "$T.collect" freeze "$R/confirm" --routes "$R/routes.json" --accept-pilot "${PILOT:?}" --ceiling-usd "${CAP:?}"
```

Review and obtain approval of the **new** plan digest. Set `CONFIRM_PLAN` to that value. The following command is also paid.

```sh
"$P" -B -m "$T.collect" send "$R/confirm" --approve-plan "${CONFIRM_PLAN:?}" --ceiling-usd "${CAP:?}"
"$P" -B -m "$T.collect" status "$R/confirm"
```

Repeat [grading](#grade-a-closed-phase) with the confirmation ledger. The confirmation draw excludes the sibling pilot automatically. The operator checks the pilot ledger again and includes its spend. A failed draw or substantive amendment requires a documented new protocol, fresh pilot and all applicable exclusions. Do not pool phases.
