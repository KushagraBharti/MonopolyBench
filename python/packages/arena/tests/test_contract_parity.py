"""Keep the shared TypeScript campaign contract aligned with the schema and real campaigns."""
import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[4]


def _ts_type_fields(name: str) -> tuple[set[str], str]:
    source = (ROOT / "contracts/ts/research.ts").read_text()
    match = re.search(rf"export type {name} = {{\n(.*?)\n}}\n", source, re.S)
    assert match, f"{name} not found in contracts/ts/research.ts"
    block = match.group(1)
    return {field.group(1) for field in re.finditer(r"^  (\w+)\??:", block, re.M)}, block


def test_campaign_v2_type_covers_every_schema_property_and_policy_version():
    schema = json.loads((ROOT / "contracts/schemas/research_registry.schema.json").read_text())
    definition = schema["$defs"]["campaignConfigV2"]
    fields, block = _ts_type_fields("LongHorizonCampaignConfigV2")
    assert set(definition["properties"]) <= fields
    union = re.search(r"^  execution_policy_version: (.*)$", block, re.M)
    assert union is not None
    assert set(re.findall(r"'(execution_policy_v\d+)'", union.group(1))) == set(
        definition["properties"]["execution_policy_version"]["enum"])
    # V2 accepts extensions. Also check the optional keys actually shipped in frozen campaigns.
    for path in (ROOT / "campaigns").glob("*.json"):
        config = json.loads(path.read_bytes())
        if config["campaign_config_version"] == "long_horizon_campaign_config_v2":
            assert set(config) <= fields, f"{path.name}: undeclared fields {sorted(set(config) - fields)}"
