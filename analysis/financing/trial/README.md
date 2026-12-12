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
MB_TEST_MODE=1 "$P" -B -m unittest discover -s analysis/financing -v
python/.venv/bin/ruff check analysis/financing python/packages/arena/src/monopoly_arena/financing.py
```

## Before any future pilot

- Review the scientific protocol, declare one primary configuration and decide whether additional routes justify their cost. The four entries in the example are **historical templates**. Confirm each current model ID, provider name, endpoint slug, BYOK policy, rate ceiling and full exposure before use. Delete unused routes before freezing. Never put credentials in these files.
- Choose an unused private directory on a local filesystem. Open only one writer. Do not place a SQLite journal on a synchronized folder or network share. Keep the same path for resumption. Put the reviewed configuration at `$R/routes.json`. Record the carry-in balance including previous pilot spend and outstanding holds. The minimum is the earlier research spending rounded up to $8.37. A previous budget grants no new authority.
- The four-template schedule has 256 pilot and 8,192 confirmation episodes. The maximum is 2,304 and 73,728 model calls respectively. At an **illustrative** 4.5 requests per episode, multiply 288 and 9,216 by each route's estimated dollars and seconds per call, then sum. Include the largest full-call reserve above expected spend. Under the templates that reserve is $11.54. An estimate is never a hard spending bound.
- The safety check takes the highest input or cache rate times full context, plus the higher of reasoning and output rates times the published maximum output (full context if unspecified), plus the per-request price. It compares the result with the operator's reserve for each matching in-cap endpoint. Check unlisted tiers, account fees and provider-specific limits separately. No client can guarantee a provider's final charge. A breach stops collection. Route and account controls must be configured independently.
- The API's [routing price ceilings](https://openrouter.ai/docs/guides/routing/provider-selection#maximum-price) are per million tokens. [Endpoint listings](https://openrouter.ai/docs/api/api-reference/endpoints/list-all-endpoints-for-a-model) supply per-token rates. A base slug can match several variants. Use a specific slug to narrow it. A provider pin alone cannot enforce the payer. Review [BYOK fallback settings](https://openrouter.ai/docs/guides/overview/auth/byok) in advance. Only a matching payer is accepted. The operator does not change account settings.

## Commands reserved for an authorized operator

The following commands **create study inputs**. Set `R` to a new path under ignored `output/`, `OPENING` to the reconciled prior USD amount and `CAP` to the reviewed cumulative ceiling including that opening amount. Carry any earlier unused draws with repeated `--exclude PATH_TO_PHASE`. For a previous source revision in the same format, use `--carry PATH_TO_DESIGN_JSON EXTERNALLY_RECORDED_SHA256` and retain the original design. The operator cannot discover abandoned runs on other machines.

```sh
"$P" -B -m "$T.prepare" draw "$R" --phase pilot
"$P" -B -m "$T.prepare" verify "$R/pilot"
"$P" -B -m "$T.collect" freeze "$R/pilot" --routes "$R/routes.json" --prior-usd "${OPENING:?}" --ceiling-usd "${CAP:?}"
"$P" -B -m "$T.collect" status "$R/pilot"
```

Review the private `draw.json`, `design.json` and `collection/plan.json`. Save the design and plan digests independently with the approval. Never transmit these materials to a respondent. Publish no unreleased portfolios, raw responses, account data or generation IDs.

**Paid operation.** Only after approval of that phase and plan, supply `OPENROUTER_API_KEY` in the process environment and set `PLAN` to the approved plan SHA-256. The test environment variable must be absent. The first network action checks all pinned routes. The operator checks again at restart and hourly, with the full pricing responses preserved locally. For a pause add `--max-requests N`. Omit it to finish. Repeat the same command after interruption.

```sh
"$P" -B -m "$T.collect" send "$R/pilot" --approve-plan "${PLAN:?}" --ceiling-usd "${CAP:?}"
"$P" -B -m "$T.collect" status "$R/pilot"
```

The operator writes a durable attempt and its exact request before each POST. It uses one nonstreaming request at a time, no retries or redirects, a 15-second connection timeout and a 900-second read timeout. It counts identical requests at distinct scheduled positions separately. It stores identical prompt bytes once, with compressed raw response bodies and no authorization headers. Hashes refer to the logical UTF-8 request and received response body. Neither body length includes TLS, framing or headers.

A missing receipt retains its full reservation, even if the process died before transmission. A duplicate generation, route discrepancy, unknown charge, overrun or transport failure ends collection. Credit routing counts the router charge once. BYOK requires zero router credits and a verified upstream charge. [Usage fields](https://openrouter.ai/docs/cookbook/administration/usage-accounting) are preserved verbatim. Missing cost never means zero. Budget and integrity failures cannot trigger a new request on the same slot. If catalog access fails, resolve the operational issue and resume the same locked plan. Never restore an earlier database to resume. Record unresolved charges outside the scientific analysis too.

A completed schedule or a billing stop seals the phase automatically. A deliberate early termination is irreversible. To abandon a paused phase run `"$P" -B -m "$T.collect" close "$R/pilot"`. Record the closed ledger digest in a separate location. The database keeps raw data private. Its hash detects subsequent changes only in comparison with this independent record.

## Confirmation

Only after complete pilot closure, offline replay, review of raw pilot failures and a decision to keep the protocol unchanged, set `PILOT` to the reviewed pilot ledger digest. Reconcile spending. Set `CAP` to the separately authorized cumulative ceiling. Use the same root, source and configuration.

```sh
"$P" -B -m "$T.prepare" draw "$R" --phase confirm
"$P" -B -m "$T.prepare" verify "$R/confirm"
"$P" -B -m "$T.collect" freeze "$R/confirm" --routes "$R/routes.json" --accept-pilot "${PILOT:?}" --ceiling-usd "${CAP:?}"
```

Review and obtain approval of the **new** plan digest. Set `CONFIRM_PLAN` to that value. The following command is also paid.

```sh
"$P" -B -m "$T.collect" send "$R/confirm" --approve-plan "${CONFIRM_PLAN:?}" --ceiling-usd "${CAP:?}"
"$P" -B -m "$T.collect" status "$R/confirm"
```

The confirmation draw excludes the sibling pilot automatically. The operator checks the pilot ledger again and includes its spend. A failed draw or substantive amendment requires a documented new protocol, fresh pilot and all applicable exclusions. Do not pool phases.
