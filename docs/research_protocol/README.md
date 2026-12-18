# Retired E0, E1 and E2 workflow

This is an archive. The [September plan](../two_paper_plan.md#4-one-shared-controlled-campaign) superseded the mandatory E1/E2 sequence. The [current research guide](../review/README.md) separates the historical game census, the completed offline rule comparison and a prospective protected-deed study. None requires running E1, polling a provider or changing the historical files.

**Zero of eight E1 games are recorded.** Each archived exact-history plan contains 144 proposed calls over 12 fixtures, four models and three repetitions. There are zero executions in those records. The [recorded readiness audit](../../analysis/research_protocol/readiness_audit.md) describes the July state. Its preparatory PASS entries establish neither a finished study nor permission to run one. Keep the blocked reports, failed v1 precheck, old routes, codebooks and charge records as evidence. Do not use them to select a study size or authorize spending.

## Check the archive offline

From the repository root, use a checkout with history to check the retired sources as well. Omit `--check-sources` for a source-only distribution without Git objects.

```sh
python3 -B scripts/research/legacy_evidence.py --check-sources
```

The [verifier](../../scripts/research/legacy_evidence.py) checks the 662-file deposited protocol tree in one pass, then uses the recorded manifests to check the fixture trees, ordered call plans, prompt bytes and coder copies. A successful exit means the known historical record is present. Its output deliberately includes `eligible_for_execution: false`. Additional files in this frozen tree change the digest. Keep new work elsewhere.

- The deposit uses LF. Among the generated file lists, 168/240 v1 files, 168/276 v2 files and 6/11 communication files match their listed SHA-256 only after restoring CRLF. Reconstructing the multi-line fixture outputs with CRLF while keeping the copied `selection.json` in LF matches both historical collection hashes. The verifier uses bytes in memory. It never repairs or launches a fixture. The [earlier v1 ordering error](../../analysis/research_protocol/architecture_proof/fixture_format_migration.md) is separate. The persisted-input prechecks recorded 0/12 and 12/12. Comparing archived original and regenerated strings today does not repeat those reconstruction tests.
- Of 360 public messages in the 24 E0 packets, 299 have no decision reference. In 11 packets the original speaker appears among purported counterparty messages. None specifies recipients. All three coder files and the adjudication file have blank returns. Withhold these packets from coding. No prevalence, deception, collusion or agreement result follows.
- The two earlier qualitative review packages have 583 and 540 decisions respectively. Each decision ID must occur once in actions, resolutions, decision coverage and review packets. The verifier compares actor, turn, action and arguments. Only those fields are common across both packet formats. This checks attribution. It cannot establish the truth of a qualitative label. The separate R191 strict provenance discrepancy remains.
- The eight development games remain distinct from the twenty railway games. One archived pre-resume prefix in frontier 172 shares the completed game's ID. It is never an extra independent game.

## Check the offline seed exclusions

The [offline cohort helper](../../scripts/research/draw_seed_cohort.py) still supports game-level design. It is independent of the financing task's portfolio sampler. To check existing receipts without selecting any new seeds, run

```sh
python3 -B scripts/research/draw_seed_cohort.py --audit
```

The v1 registry has 37 distinct seeds. The October exclusion lists add 38. The 116 tracked run configurations add five railway publication seeds and two fixture seeds. That is 82 distinct exclusions. The audit checks all nine stored counters from three receipts against the v1 SHA-256 calculation and registry order. The eight recycled publication entries are deliberate. The older pilot receipt reports only a count of prior exclusions, so it cannot establish exactly which seeds were then eligible.

For a future approved game cohort, the helper retains `--cohort-id NAME --count N --output NEW_FILE` and optional `--entropy-hex HEX`. The v2 receipt records the exact inputs and entropy source. It rejects zero, repeated or previously exposed seeds and existing output files. Check out the complete repository first. It uses the Git index for file names and hashes working tree bytes, including the server exclusions when tracked. It has no live database access. Pass `--prior FILE` for **each** additional offline or private draw, including abandoned ones. Keep those receipts and coordinate server reservations separately. Publish the plan and an independent randomness commitment before examining any outcome. Neither a local timestamp nor a valid digest proves blinding, first use or protection against a parallel draw.

## Why the old commands were retired

The [source index](archive.json) pins the last main revision and individual SHA-256 digests of 15 old program scripts and the one-off qualitative migration. They were removed from the active command surface. The current seed helper, production-shaped preflight, live campaign gates, raw records, reviewer templates and old reports remain separate. None of the following historical defects establishes that a published financing number changed.

| Historical source and lines at the pinned revision | Consequence |
|---|---|
| `simulate_e1_design.py` 405–453, 472–550 | Reusing null maxima to calibrate and evaluate a cutoff makes the nominal error check circular. A significant unrelated pair counted toward focal power. Coverage checked one pair. Block attrition was conflated with game attrition. |
| `build_e1_analysis_matrix.py` 247–305, 328–348 | Terminal reason case, event censoring and rank ties can all change the target. Crediting a tie as a win for all tied players overstates the share of opponents beaten. |
| `validate_e1_pilot.py` 202–349 and `build_preregistration_package.py` 98–148, 247–264, 303–315 | A run ID and a status field were insufficient to bind seats, actual roster, seed, hashes and subsequent design. A planned manifest and execution ledger had incompatible completion fields. |
| `run_fixture_repetitions.py` 438–516 and `prove_prompt_reconstruction.py` 319–323, 576–586, 716–742 | Restart could reset spend headroom. Missing terminal records broke accounting. A supplied system prompt and a constant success sentence were inadequate reconstruction evidence. |
| `build_communication_calibration_packets.py` 598–613, 671–679 and `analyze_communication_calibration.py` 328–363, 433–514, 527–602 | A generator could replace human returns. Unidentified agreement, negative-only labels and abstentions could look like successful validation. |
| `analysis/unify_legacy_qualitative_contract.py` 573–641 | Headers and fixed row counts could survive an omitted ID replaced by a duplicate. The adapter could rewrite deposited reviews. |

To inspect an original source without running it, use the file name from the index with the pinned Git revision. The old package is recoverable without a provider or any changes to the current checkout.

```sh
REV=8591a7eb77e47159ffc6ef1c3c0fc3ad478d5e23
git show "${REV}:scripts/research/simulate_e1_design.py" | sed -n '405,453p'
mkdir -p output
D=$(mktemp -d output/legacy-sources.XXXXXX)
git archive "$REV" scripts/research analysis/unify_legacy_qualitative_contract.py | tar -x -C "$D"
```

The [scientific plan](scientific_protocol_v2.md), [bridge contracts](downstream_bridge_contracts.md), [control audit](campaign_control_audit.md), [social codebook](social_evidence_codebook.md), [judge protocol](llm_judge_social_evidence_protocol.md) and [freeze contract](preregistration_freeze_contract.md) use their historical names and file references. Any future ecological study needs its own design, independent calibration and validation, explicit ties and censoring, cumulative spend accounting, approved budget and new versioned data. The archive supplies no shortcut through those requirements.
