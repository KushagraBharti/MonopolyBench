import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

const require = createRequire(new URL("../frontend/package.json", import.meta.url));
const root = dirname(fileURLToPath(import.meta.url));
const path = (name) => join(root, name);
const read = (name) => readFileSync(path(name), "utf8");
const names = (directory) => readdirSync(path(directory)).filter(name => /\.jsonl?$/.test(name)).sort();

function loadSchemas() {
  let ajv;
  try {
    const Ajv = require("ajv/dist/2020.js");
    ajv = new Ajv({ strict: true, strictRequired: false, allowUnionTypes: true });
    require("ajv-formats")(ajv);
  } catch (error) {
    throw new Error(`Install the validation dependencies with npm ci --prefix frontend. ${error.message}`);
  }
  const ids = [];
  for (const name of names("schemas")) {
    const schema = parse(read(`schemas/${name}`), name);
    if (schema.$id !== name) throw new Error(`${name} must declare its filename as $id`);
    ajv.addSchema(schema);
    ids.push(name, ...Object.keys(schema.$defs ?? {}).map(key => `${name}#/$defs/${key}`));
  }
  // Compile every definition, even when its branch isn't exercised by the examples.
  for (const id of ids) ajv.getSchema(id);
  return ajv;
}

function parse(text, where) {
  try {
    return JSON.parse(text);
  } catch (error) {
    throw new Error(`${where} contains invalid JSON. ${error.message}`);
  }
}

const ajv = loadSchemas();
let files = 0;
let records = 0;
function check(name, schema) {
  const raw = read(name);
  if (name.endsWith(".jsonl") && !raw.endsWith("\n")) throw new Error(`${name} is missing the final newline`);
  const lines = name.endsWith(".jsonl") ? raw.split("\n") : [raw];
  const rows = [];
  for (const [i, line] of lines.entries()) {
    if (!line.trim()) continue;
    const where = lines.length === 1 ? name : `${name} line ${i + 1}`;
    const row = parse(line, where);
    const [family, definition] = (typeof schema === "function" ? schema(row) : schema).split(".");
    const id = `${family}.schema.json` + (definition ? `#/$defs/${definition}` : "");
    const validate = ajv.getSchema(id);
    if (!validate) throw new Error(`${where} has no matching schema for ${id}`);
    if (!validate(row)) throw new Error(`${where} violates ${id}. ${ajv.errorsText(validate.errors)}`);
    rows.push(row);
  }
  if (!rows.length) throw new Error(`${name} has no records`);
  files++;
  records += rows.length;
  return rows[0];
}

// Explicit names catch deletions. A new example must select a schema before it can pass.
const examples = {
  micro_catalog: "micro_scenario.catalog",
  micro_result: "micro_result",
  micro_run_review: "micro_result.review",
  "micro_result.invalid": "micro_result",
  micro_leaderboard: "micro_result.leaderboard",
  micro_expert_label: "micro_research.expertLabel",
  micro_expert_label_task: "micro_research.expertLabelTask",
  research_model_roster: "research_registry.modelRosterRegistry",
  research_seed_registry: "research_registry.seedRegistry",
  long_campaign_config: "research_registry.campaignConfig",
  long_campaign_config_v2: "research_registry.campaignConfigV2",
  "replay_step.current": "benchmark_artifact.replayStep",
  "replay_report.batch": "benchmark_artifact.replayReport",
  "cloud_live.hello": "cloud.live",
  local_live: "local_live",
  archive_run: "archive.run",
  archive_model: "archive.model",
  archive_batch: "archive.batch",
  "batch_config.micro": "benchmark_artifact.batchConfig",
  "batch_config.mixed": "benchmark_artifact.batchConfig",
  "budget_report.micro": "benchmark_artifact.budgetReport",
  state: "state",
  replay_view: "replay_view",
  event: "event",
  failure_finding: "failure_finding",
};
for (const key of ["action", "action.bid_auction", "action.drop_out", "decision", "decision.jail",
  "decision.auction", "decision.post_turn", "decision.liquidation"]) examples[key] = key.split(".")[0];
for (const key of ["artifact_manifest", "batch_config", "budget_report", "model_card", "replay_step", "replay_flag", "review_label",
  "trace_finding", "scorecard", "usage_report", "review_cost_aggregate", "operator_stop"]) {
  examples[key] = "benchmark_artifact." + key.replace(/_([a-z])/g, (_, c) => c.toUpperCase());
}
for (const key of ["job", "jobCards", "campaignDetailCards", "dashboardCards", "campaignCards",
  "gameReview", "gameLinks", "resumeAllResult", "exportEntry", "campaignPrepareRequest",
  "singleGamePrepareRequest", "smokePrepareRequest", "campaignCreateRequest", "campaignReadiness",
  "live", "call", "commit", "journal", "repair", "executionManifest", "storageManifest"]) {
  examples[`cloud_${key}`] = `cloud.${key}`;
}
const unchecked = new Set(names("examples"));
for (const [key, schema] of Object.entries(examples)) {
  const file = key + (key === "event" ? ".example.jsonl" : ".example.json");
  check(`examples/${file}`, schema);
  unchecked.delete(file);
}
if (unchecked.size) throw new Error(`Unregistered contract examples: ${[...unchecked].join(", ")}`);

function uniqueIds(rows, field) {
  const ids = new Set(rows.map(row => row[field]));
  if (ids.size !== rows.length) throw new Error(`Duplicate ${field}`);
  return ids;
}

function requireIds(owner, ids, available) {
  for (const id of ids) {
    if (!available.has(id)) throw new Error(`${owner} references missing ${id}`);
  }
}

const board = check("data/board.json", "board");
for (const [index, space] of board.spaces.entries()) {
  if (space.index !== index) throw new Error(`data/board.json has a misplaced space at index ${index}`);
  if (space.kind === "PROPERTY" && (!board.property_rent_tables[index] || !(space.group in board.house_cost_by_group))) {
    throw new Error(`data/board.json is missing rent or building costs for ${space.name}`);
  }
}
uniqueIds(check("taxonomy/failure_taxonomy.json", "failure_finding.taxonomy").labels, "label_id");
const { cohorts } = check("research/monopoly_long_v1_seed_registry.json", examples.research_seed_registry);
requireIds("long-horizon seed registry", [
  "smoke", "pilot_random_v1", "easy", "normal", "volatile", "auction_heavy",
  "trade_heavy", "liquidation_heavy", "publication",
], new Set(Object.keys(cohorts)));
const { groups } = check("research/seed_exclusions.json", "research_registry.seedExclusions");
const reserved = new Set(Object.values(cohorts).flatMap(cohort => cohort.seeds.map(row => row.seed)));
for (const seed of Object.values(groups).flat()) reserved.add(seed);
// Full checkouts include frozen runs that are intentionally absent from a release image.
if (existsSync(path("../.git"))) {
  const runs = execFileSync("git", ["ls-files", "-z", "--", "*run_config.json"], { cwd: path(".."), encoding: "utf8" });
  for (const name of runs.split("\0").filter(Boolean)) {
    requireIds(name, [parse(read("../" + name), name).seed], reserved);
  }
}
const { actors, rosters } = check("research/monopoly_long_v1_model_rosters.json", examples.research_model_roster);
const actorIds = new Set(Object.keys(actors));
for (const roster of Object.values(rosters)) requireIds(roster.roster_id, roster.actor_ids, actorIds);

function fixtures(directory, schema, required = []) {
  const found = names(directory);
  if (!found.length) throw new Error(`${directory} has no fixtures`);
  for (const file of required) {
    if (!found.includes(file + ".json")) throw new Error(`Missing ${directory}/${file}.json`);
  }
  return found.map(file => {
    const data = check(`${directory}/${file}`, schema);
    const id = data.campaign_id ?? data.suite_id;
    if (required.length && file !== id + ".json") throw new Error(`${directory}/${file} has mismatched ID ${id}`);
    return data;
  });
}

const campaigns = fixtures("../campaigns", c => c.schema_version === "v2"
  ? examples.long_campaign_config_v2 : examples.long_campaign_config, [
  "monopoly-long-v1-smoke", "monopoly-long-v1-e1-pilot-random-v1", "monopoly-long-v2-frontier-2026q4",
  "monopoly-q4-recovery-v3-four-game-relay-20261025", "monopoly-q4-recovery-v3-six-blocks-20261025",
]);
uniqueIds(campaigns, "campaign_id");
const recordsDir = "campaigns/records";
const unclaimed = new Set(readdirSync(path("../" + recordsDir), { recursive: true })
  .filter(name => name.endsWith(".json")).map(name => recordsDir + "/" + name.replaceAll("\\", "/")));
for (const campaign of campaigns) {
  const id = campaign.campaign_id;
  requireIds(id, campaign.seeds ?? [], reserved);
  requireIds(id, campaign.research_freeze?.seed_draw?.content.excluded_seeds ?? [], reserved);
  if (!Object.hasOwn(rosters, campaign.model_roster)) throw new Error(`${id} has an unknown roster`);
  if (!campaign.seeds && !Object.hasOwn(cohorts, campaign.seed_cohort)) throw new Error(`${id} has an unknown cohort`);
  for (const [key, record] of Object.entries(campaign.research_freeze ?? {})) {
    if (record.path !== `${recordsDir}/${id}/${key}.json` || !unclaimed.delete(record.path)) {
      throw new Error(`${id} has a missing or incorrect frozen record ${record.path}`);
    }
    const raw = read("../" + record.path);
    if (createHash("sha256").update(raw).digest("hex") !== record.sha256) throw new Error(`${record.path} checksum mismatch`);
    if (!isDeepStrictEqual(parse(raw, record.path), record.content)) throw new Error(`${record.path} differs from frozen content`);
  }
}
if (unclaimed.size) throw new Error(`Unreferenced frozen records: ${[...unclaimed].join(", ")}`);

const scenarios = fixtures("micro/scenarios", "micro_scenario");
const scenarioIds = uniqueIds(scenarios, "scenario_id");
const suites = fixtures("micro/suites", "micro_suite", ["micro-v1"]);
const research = fixtures("micro/research_suites", "micro_research.microResearchSuite",
  ["bias-v1", "safety-v1", "counterfactual-v1", "campaign-v1"]);
const pairs = fixtures("micro/counterfactual_pairs", "micro_research.counterfactualPairRegistry", ["counterfactual-v1"])
  .flatMap(registry => registry.pairs);
const sequences = fixtures("micro/campaigns", "micro_research.microCampaignRegistry", ["campaign-v1"])
  .flatMap(registry => registry.campaigns);
const pairIds = uniqueIds(pairs, "pair_id");
const sequenceIds = uniqueIds(sequences, "campaign_id");
const suiteIds = uniqueIds(suites, "suite_id");
for (const pair of pairs) requireIds(pair.pair_id, [pair.baseline_scenario_id, pair.contrast_scenario_id], scenarioIds);
for (const sequence of sequences) requireIds(sequence.campaign_id, sequence.step_scenario_ids, scenarioIds);
for (const suite of suites) requireIds(suite.suite_id, suite.scenario_ids, scenarioIds);
for (const suite of research) {
  requireIds(suite.suite_id, [suite.source_suite_id], suiteIds);
  requireIds(suite.suite_id, suite.campaign_ids, sequenceIds);
  for (const item of [suite, ...suite.categories]) {
    requireIds(suite.suite_id, item.scenario_ids, scenarioIds);
    requireIds(suite.suite_id, item.counterfactual_pair_ids, pairIds);
  }
}
console.log(`Validated ${records} records in ${files} files, including ${campaigns.length} campaigns and ${scenarios.length} micro scenarios.`);
