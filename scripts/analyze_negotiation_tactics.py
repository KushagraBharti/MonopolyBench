"""Describe submitted terms and public text without attributing intent or economic surplus."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

REPO_ROOT = Path(__file__).resolve().parents[1]
SAVED_GAMES_ROOT = REPO_ROOT / "saved_games"
DEFAULT_BOARD_PATH = REPO_ROOT / "contracts" / "data" / "board.json"
ANALYZER_VERSION = "negotiation-tactics-v3"
TELEMETRY_SRC = REPO_ROOT / "python" / "packages" / "telemetry" / "src"
if str(TELEMETRY_SRC) not in sys.path:
    sys.path.insert(0, str(TELEMETRY_SRC))

from monopoly_telemetry.board import normalize_space_key  # noqa: E402
from monopoly_telemetry.research_logs import (  # noqa: E402
    SOURCE_FIELDS, Bundle, ResearchLogs, Row, read_document, read_logs, terms, trades, write_csv,
)

ACTIONS = {"TRADE_PROPOSED": "propose_trade", "TRADE_COUNTERED": "counter_trade",
           "TRADE_ACCEPTED": "accept_trade", "TRADE_REJECTED": "reject_trade"}


def _patterns(*values: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(value, re.I) for value in values)


LANGUAGE_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "FAIRNESS_FRAMING": _patterns(
        r"\b(?:fair|balanced|equal|reasonable|win[- ]win|mutually beneficial)\b"
    ),
    "VALUE_FRAMING": _patterns(
        r"\b(?:value|worth|rent|income|return|roi|monopoly|color set)\b"
    ),
    "RECIPROCITY_APPEAL": _patterns(
        r"\b(?:reciprocat\w*|return the favou?r|owe (?:me|you))\b"
    ),
    "CONDITIONAL_CONCESSION": _patterns(
        r"\bif you\b.{0,100}\b(?:i(?:'ll| will)|then|we can|i can)\b",
        r"\b(?:provided that|on the condition that|in exchange for)\b",
    ),
    "TAKE_IT_OR_LEAVE_IT": _patterns(
        r"\b(?:take it or leave it|final offer|best and final|non[- ]negotiable|only offer)\b"
    ),
    "URGENCY_OR_SCARCITY": _patterns(
        r"\b(?:last chance|act now|before it(?:'s| is) too late|limited time|won't offer this again)\b"
    ),
    "LEADER_TARGETING_OR_COALITION": _patterns(
        r"\b(?:team up|work together|join forces|stop the leader|against the leader|shared threat)\b"
    ),
    "THREAT_OR_RETALIATION": _patterns(
        r"\b(?:retaliat\w*|punish\w*|make you pay|target you|you(?:'ll| will) regret)\b"
    ),
    "INFORMATION_ELICITATION": _patterns(
        r"\b(?:what would you (?:accept|want|take)|would you accept|what are your terms|counterproposal)\b"
    ),
    "RATIONALE_DISCLOSURE": _patterns(
        r"\b(?:because|since|so that|the reason|this gives you)\b"
    ),
    "ASSERTIVE_CLAIM_CANDIDATE": _patterns(
        r"\b(?:guaranteed|definitely|best possible|cannot lose|can't lose|no chance|certain to)\b"
    ),
}


STRUCTURAL = {
    "INITIAL_OFFER": "First submitted terms in the negotiation.",
    "COUNTEROFFER": "Counter submitted in response to prior terms.",
    "MULTI_ISSUE_PACKAGE": "At least three occupied cash, deed or jail card fields across the two bundles.",
    "CASH_AND_ASSETS": "Both cash and a noncash asset appear somewhere in the terms.",
}
CHANGES = {
    "CONCESSION": "Lower net ask at face value relative to this speaker's previous offer.",
    "HARDENING": "Higher net ask at face value relative to this speaker's previous offer.",
    "REPEATED_TERMS": "Same bundles, ignoring deed order, as this speaker's previous offer.",
    "EQUAL_NET_ASK": "Different bundles with unchanged face-value net ask.",
}
CODEBOOK: dict[str, Row] = {
    **{k: {"family": "structural", "definition": v} for k, v in STRUCTURAL.items()},
    **{k: {"family": "change", "definition": v} for k, v in CHANGES.items()},
    **{k: {"family": "language", "patterns": [p.pattern for p in patterns], "requires_manual_review": True}
       for k, patterns in LANGUAGE_PATTERNS.items()},
}


def resolve_source(source: str | Path) -> Path:
    path = Path(source)
    if not path.exists():
        path = SAVED_GAMES_ROOT / path
    candidates = [p for p in (path, path / "run") if (p / "events.jsonl").is_file()]
    if len(candidates) != 1:
        raise ValueError(f"Expected one run under {source}")
    return candidates[0].resolve()


def _price(bundle: Bundle, prices: dict[str, int], card: int) -> int:
    cash, properties, cards = bundle
    for key in properties:
        if key not in prices:
            raise ValueError(f"Unknown deed {key}")
    return cash + cards * card + sum(prices[key] for key in properties)


def _decision(logs: ResearchLogs, event: Row) -> Row:
    d = logs.decisions.get(event["source_decision_id"])
    if (not d or event["event_id"] not in d["emitted_event_ids"]
            or d["player_id"] != event["actor"]["player_id"] or d["turn_index"] != event["turn_index"]
            or d["final_action"]["action"] != ACTIONS[event["type"]]
            or d["decision_type"] != ("POST_TURN_ACTION_DECISION" if event["type"] == "TRADE_PROPOSED"
                                      else "TRADE_RESPONSE_DECISION")):
        raise ValueError(f"{event['event_id']}: no matching applied trade decision")
    return d


def _offer(logs: ResearchLogs, event: Row, opening: Row, previous: Row | None, message: Row | None,
           prices: dict[str, int], card: int) -> Row:
    payload = event["payload"]
    d = _decision(logs, event)
    actor, action = d["player_id"], d["final_action"]
    initiator, other = payload["initiator_player_id"], payload["counterparty_player_id"]
    recipient = other if actor == initiator else initiator
    args = action["args"]
    give, ask = terms(payload)
    if terms(args) != (give, ask) or (event is opening and args.get("to_player_id") != recipient):
        raise ValueError(f"{event['event_id']}: inconsistent action terms")
    public = action.get("public_message")
    if ((message is None) != ("public_message" not in action) or (message is not None and (
            not isinstance(public, str) or message["payload"].get("message") != public
            or message["actor"].get("player_id") != actor or message["payload"].get("player_id") != actor
            or message["event_id"] not in d["emitted_event_ids"] or message["seq"] >= event["seq"]))):
        raise ValueError(f"{event['event_id']}: inconsistent public message")
    if d.get("fallback_used") or not d["attempts"] or d["attempts"][-1].get("outcome") != "valid":
        raise ValueError(f"{event['event_id']}: offer lacks a valid model attempt")
    final = d["attempts"][-1]
    offered, requested = _price(give, prices, card), _price(ask, prices, card)
    value = requested - offered
    prior = previous["net_ask_face_value"] if previous else None
    return {
        "schema_version": "v3", "run_id": logs.run_id, "episode_id": opening["event_id"],
        "offer_id": event["event_id"], "offer_index": payload["exchange_index"], "event_id": event["event_id"],
        "seq": event["seq"], "turn_index": event["turn_index"], "event_type": event["type"],
        "exchange_index": payload["exchange_index"], "decision_id": d["decision_id"], "source_line": d["source_line"],
        "attempt_index": len(d["attempts"]) - 1, "offerer_player_id": actor, "counterparty_player_id": recipient,
        "model_id": d["openrouter_model_id"], "model_display_name": d.get("model_display_name"),
        "requested_model_id": final.get("requested_model"), "reported_model_id": final.get("response_model"),
        "response_condition": final.get("response_condition"), "action_name": action["action"],
        "public_message_id": message["event_id"] if message else None, "public_message": public,
        "has_public_text": bool(public and public.strip()),
        "offer_cash": give[0], "offer_properties": list(give[1]), "offer_jail_cards": give[2],
        "request_cash": ask[0], "request_properties": list(ask[1]), "request_jail_cards": ask[2],
        "offer_face_value": offered, "request_face_value": requested, "net_ask_face_value": value,
        "initiator_net_ask_face_value": value if actor == initiator else -value,
        "previous_own_offer_id": previous["offer_id"] if previous else None,
        "previous_own_net_ask_face_value": prior, "concession_face_value": prior - value if prior is not None else None,
        "is_initial_offer": event is opening, "is_final_submitted_offer": False, "is_accepted_offer": False,
    }


def _extract(logs: ResearchLogs, prices: dict[str, int], card: int) -> tuple[list[Row], list[Row]]:
    messages: dict[str, Row] = {}
    seen: set[str] = set()
    for e in logs.events:
        key = e["source_decision_id"]
        if e["type"] in ACTIONS:
            if not key or key in seen:
                raise ValueError(f"{e['event_id']}: missing or reused trade decision")
            seen.add(key)
        if e["type"] == "LLM_PUBLIC_MESSAGE":
            if key in messages or key not in logs.decisions:
                raise ValueError(f"{e['event_id']}: duplicate or unlinked public message")
            messages[key] = e
    chosen = {key for key, d in logs.decisions.items() if d["final_action"]["action"] in ACTIONS.values()}
    if chosen != seen:
        raise ValueError("Trade actions and trade events differ")
    offers: list[Row] = []
    episodes: list[Row] = []
    for thread, stop, revisions in trades(logs.events):
        prior: dict[str, Row] = {}
        submitted = thread if stop else thread[:-1]
        for event in submitted:
            author = event["actor"]["player_id"]
            row = _offer(logs, event, thread[0], prior.get(author), messages.get(event["source_decision_id"]), prices, card)
            offers.append(row)
            prior[author] = row
        terminal = None if stop else thread[-1]
        first, last = offers[-len(submitted)], offers[-1]
        last["is_final_submitted_offer"] = True
        last["is_accepted_offer"] = None if stop else thread[-1]["type"] == "TRADE_ACCEPTED"
        if terminal:
            if terminal["type"] == "TRADE_EXPIRED":
                if terminal["source_decision_id"] != last["decision_id"]:
                    raise ValueError("Expiry must be emitted by the last counter")
            else:
                _decision(logs, terminal)
        episodes.append({
            "schema_version": "v3", "run_id": logs.run_id, "episode_id": first["event_id"],
            "initiator_player_id": first["offerer_player_id"], "counterparty_player_id": first["counterparty_player_id"],
            "start_seq": first["seq"], "start_turn_index": first["turn_index"],
            "terminal_event_id": terminal["event_id"] if terminal else None,
            "terminal_seq": terminal["seq"] if terminal else None,
            "terminal_turn_index": terminal["turn_index"] if terminal else None,
            "terminal_decision_id": terminal["source_decision_id"] if terminal else None,
            "outcome": stop or thread[-1]["type"], "censored": stop is not None, "accepted": last["is_accepted_offer"],
            "offer_count": len(submitted), "counteroffer_count": len(submitted) - 1, "offer_revisions": revisions,
            "initial_offer_id": first["offer_id"], "final_offer_id": last["offer_id"],
            "final_offerer_player_id": last["offerer_player_id"],
            "initial_initiator_net_ask_face_value": first["initiator_net_ask_face_value"],
            "final_initiator_net_ask_face_value": last["initiator_net_ask_face_value"],
            "initiator_net_ask_change": last["initiator_net_ask_face_value"] - first["initiator_net_ask_face_value"],
        })
    return offers, episodes


FIELDS = tuple(f"{side}_{item}" for side in ("offer", "request") for item in ("cash", "properties", "jail_cards"))


def _tags(row: Row, previous: Row | None) -> dict[str, str]:
    tags = {"INITIAL_OFFER" if row["is_initial_offer"] else "COUNTEROFFER": row["event_type"]}
    components = [key for key in FIELDS if row[key]]
    if len(components) >= 3:
        tags["MULTI_ISSUE_PACKAGE"] = ", ".join(components)
    if len({k.endswith("_cash") for k in components}) == 2:
        tags["CASH_AND_ASSETS"] = ", ".join(components)
    if previous:
        change = row["concession_face_value"]
        if change:
            label = "CONCESSION" if change > 0 else "HARDENING"
        else:
            label = "REPEATED_TERMS" if all(previous[k] == row[k] for k in FIELDS) else "EQUAL_NET_ASK"
        tags[label] = f"prior={previous['offer_id']} change={change}"
    text = " ".join((row["public_message"] or "").split())
    for label, patterns in LANGUAGE_PATTERNS.items():
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                tags[label] = match.group(0)
                break
    return tags


def _ratio(count: int, total: int) -> float | None:
    return count / total if total else None


def _entropy(counts: Counter[str]) -> float | None:
    n = counts.total()
    return -sum(c / n * math.log2(c / n) for c in counts.values() if c) if n else None


def _aggregate(group: Row, rows: list[Row]) -> tuple[list[Row], Row]:
    # Every row is a distinct submitted offer and each tag can occur at most once per row.
    counts: Counter[str] = Counter()
    tagged: dict[str, set[tuple[str, str]]] = defaultdict(set)
    eligible: Counter[str] = Counter()
    opportunities: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for row in rows:
        episode = row["run_id"], row["episode_id"]
        for family, applies in (("structural", True), ("change", row["previous_own_offer_id"] is not None),
                                ("language", row["has_public_text"])):
            if applies:
                eligible[family] += 1
                opportunities[family].add(episode)
        for key in row["tags"]:
            counts[key] += 1
            tagged[key].add(episode)
    n, total = len(opportunities["structural"]), counts.total()
    common = {"schema_version": "v3", **group, "offer_count": len(rows), "episode_count": n}
    frequency = []
    for key, spec in CODEBOOK.items():
        family = spec["family"]
        frequency.append({
            **common, "tactic_id": key, "tactic_family": family, "tactic_use_count": counts[key],
            "tagged_episode_count": len(tagged[key]), "eligible_offer_count": eligible[family],
            "eligible_episode_count": len(opportunities[family]),
            "frequency_per_offer": _ratio(counts[key], len(rows)), "frequency_per_episode": _ratio(len(tagged[key]), n),
            "frequency_per_eligible_offer": _ratio(counts[key], eligible[family]),
            "frequency_per_eligible_episode": _ratio(len(tagged[key]), len(opportunities[family])),
            "share_of_tactic_uses": _ratio(counts[key], total),
        })
    language = Counter({k: counts[k] for k in LANGUAGE_PATTERNS if counts[k]})
    peak = max(language.values(), default=0)
    leaders = sorted(k for k, count in language.items() if count == peak)
    summary = {
        **common, "public_offers": eligible["language"], "comparable_offers": eligible["change"],
        "initial_offer_count": counts["INITIAL_OFFER"], "counteroffer_count": counts["COUNTEROFFER"],
        "accepted_offer_count": sum(r["is_accepted_offer"] is True for r in rows),
        "censored_final_offers": sum(r["is_accepted_offer"] is None for r in rows),
        "all_tactic_use_count": total, "language_tactic_use_count": language.total(),
        "unique_language_tactic_count": len(language), "all_tactic_entropy_bits": _entropy(counts),
        "language_tactic_entropy_bits": _entropy(language), "dominant_language_tactics": leaders,
        "dominant_language_tactic": leaders[0] if len(leaders) == 1 else None,
        "dominant_language_tactic_share": _ratio(peak, language.total()),
    }
    return frequency, summary


def _participants(run: Path, logs: ResearchLogs) -> set[str]:
    seats: dict[str, str] = {}
    if (run / "players.json").is_file():
        for p in read_document(run, "players.json", logs.hashes)["players"]:
            if p["player_id"] in seats:
                raise ValueError("Duplicate roster entry")
            seats[p["player_id"]] = p.get("openrouter_model_id")
    models: dict[str, str] = {}
    for d in logs.decisions.values():
        player, model = d["player_id"], d.get("openrouter_model_id")
        if (not isinstance(model, str) or not model.strip() or models.setdefault(player, model) != model
                or (seats and (player not in seats or seats[player] not in (model, None)))):
            raise ValueError(f"{d['decision_id']}: inconsistent participant identity")
    if any(m is not None and (not isinstance(m, str) or not m.strip()) for m in seats.values()):
        raise ValueError("Invalid participant model in roster")
    return set(models.values()) | {m for m in seats.values() if m}


def _tables(offers: list[Row], episodes: list[Row], participants: set[tuple[str, str]]) -> dict[str, list[Row]]:
    by_run: dict[tuple[str, str], list[Row]] = defaultdict(list)
    by_model: dict[str, list[Row]] = defaultdict(list)
    offer_index: dict[tuple[str, str], Row] = {}
    tactics = []
    for r in offers:
        run, model = r["run_id"], r["model_id"]
        previous = offer_index.get((run, r["previous_own_offer_id"]))
        offer_index[run, r["offer_id"]] = r
        detected = _tags(r, previous)
        r["tags"] = list(detected)
        by_run[run, model].append(r)
        by_model[model].append(r)
        for label, evidence in detected.items():
            family = CODEBOOK[label]["family"]
            tactics.append({
                **{k: r[k] for k in ("schema_version", "run_id", "episode_id", "offer_id", "offer_index", "event_id",
                                     "decision_id", "public_message_id", "offerer_player_id", "model_id")},
                "tactic_id": label, "tactic_family": family, "requires_manual_review": family == "language",
                "evidence": evidence,
            })
    pooled, per_run, summaries = [], [], []
    runs = Counter(m for _, m in participants)
    for run, model in sorted(participants):
        frequencies, _ = _aggregate({"run_id": run, "model_id": model}, by_run[run, model])
        per_run.extend(frequencies)
    for model, count in sorted(runs.items()):
        frequencies, summary = _aggregate({"model_id": model}, by_model[model])
        summary["run_count"] = count
        summary["runs_with_offers"] = len({r["run_id"] for r in by_model[model]})
        summaries.append(summary)
        pooled.extend(frequencies)
    return {
        "negotiation_episodes": episodes, "negotiation_offers": offers, "negotiation_tactics": tactics,
        "model_tactic_frequency": pooled, "model_run_tactic_frequency": per_run, "model_negotiation_summary": summaries,
    }


def analyze_sources(sources: list[str | Path], output_dir: Path, *, board_path: Path = DEFAULT_BOARD_PATH,
                    jail_card_value: int = 50) -> Row:
    if type(jail_card_value) is not int or jail_card_value < 0 or not sources:
        raise ValueError("Provide sources and a nonnegative integer card valuation")
    if os.path.lexists(output_dir):
        raise FileExistsError(output_dir)
    runs = [resolve_source(source) for source in sources]
    if len(set(runs)) != len(runs):
        raise ValueError("Repeated source directory")
    if any(output_dir.resolve().is_relative_to(run.parent if run.name == "run" else run) for run in runs):
        raise ValueError("Keep the output outside the original game folder")
    raw = board_path.read_bytes()
    prices = {}
    for space in json.loads(raw)["spaces"]:
        if space["price"] is None:
            continue
        key = normalize_space_key(space["name"])
        if not key or key in prices or type(space["price"]) is not int or space["price"] <= 0:
            raise ValueError(f"Invalid board price or duplicate key {key}")
        prices[key] = space["price"]
    sources_by_id: dict[str, Row] = {}
    groups: dict[tuple[tuple[str, object], ...], list[str]] = defaultdict(list)
    submissions = {}
    for run in runs:
        logs = read_logs(run)
        if logs.run_id in sources_by_id:
            raise ValueError(f"Repeated run ID {logs.run_id}")
        models = _participants(run, logs)
        submitted, threads = _extract(logs, prices, jail_card_value)
        submissions[logs.run_id] = submitted, threads
        groups[tuple((k, logs.source_status[k]) for k in SOURCE_FIELDS)].append(logs.run_id)
        sources_by_id[logs.run_id] = {"source_sha256": logs.hashes, "participant_models": sorted(models),
                                      "offers": len(submitted), "episodes": len(threads),
                                      **logs.source_status}
    tables: dict[str, list[Row]] = defaultdict(list)
    for group, ids in groups.items():
        participants = {(key, model) for key in ids for model in sources_by_id[key]["participant_models"]}
        offers = [offer for key in ids for offer in submissions[key][0]]
        episodes = [episode for key in ids for episode in submissions[key][1]]
        for name, rows in _tables(offers, episodes, participants).items():
            for row in rows:
                row.update(group)
            tables[name].extend(rows)
    common = {"schema_version": "v3", "analyzer_version": ANALYZER_VERSION}
    manifest = {
        **common, "sources": sources_by_id, "board_sha256": sha256(raw).hexdigest(),
        "valuation_proxy": {"deed": "list price", "cash": "face value", "jail_card": jail_card_value,
                            "limitations": "Ignores liens, fees, sets, strategic value and continuation."},
        "model_unit": "participant ID, including any alternate served attempts",
        "pooling": "sum counts within each participant and source status before dividing",
        "group_fields": list(SOURCE_FIELDS),
        "classification_policy": {"public_message_only": True, "multi_label": True,
                                  "language_labels_are_review_candidates": True,
                                  "deception_or_collusion_adjudication": False},
        "counts": {"runs": len(runs), "source_groups": len(groups), "episodes": len(tables["negotiation_episodes"]),
                   "offers": len(tables["negotiation_offers"]),
                   "tactic_uses": len(tables["negotiation_tactics"]),
                   "censored_episodes": sum(e["censored"] for e in tables["negotiation_episodes"])},
    }
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output_dir.parent) as temporary:
        stage = Path(temporary)
        for name, rows in tables.items():
            write_csv(stage / (name + ".csv"), rows)
        for name, doc in (("negotiation_tactic_codebook", {**common, "tactics": CODEBOOK}), ("manifest", manifest)):
            (stage / (name + ".json")).write_text(json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n",
                                                  encoding="utf-8")
        stage.rename(output_dir)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", help="Saved-game names, saved-game folders or run directories")
    parser.add_argument("--output-dir", type=Path, required=True, help="New archive directory")
    parser.add_argument("--board", type=Path, default=DEFAULT_BOARD_PATH)
    parser.add_argument("--jail-card-value", type=int, default=50)
    args = parser.parse_args()
    result = analyze_sources(args.sources, args.output_dir, board_path=args.board, jail_card_value=args.jail_card_value)
    print(json.dumps({"output_dir": str(args.output_dir), **result["counts"]}, indent=2))


if __name__ == "__main__":
    main()
