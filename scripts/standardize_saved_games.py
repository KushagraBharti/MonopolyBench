"""Publish versioned analysis from immutable game journals. Never reorganize the input."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]
SAVED_ROOT = REPO_ROOT / "saved_games"
TELEMETRY_SRC = REPO_ROOT / "python" / "packages" / "telemetry" / "src"
if str(TELEMETRY_SRC) not in sys.path:
    sys.path.insert(0, str(TELEMETRY_SRC))

from monopoly_telemetry.analysis import FAILURE_TAXONOMY_VERSION, TRACE_ANALYZER_VERSION  # noqa: E402
from monopoly_telemetry.expanded_metrics import write_metrics  # noqa: E402
from monopoly_telemetry.research_logs import Row, read_document, read_logs, status_label, write_csv  # noqa: E402
from monopoly_telemetry.run_files import build_run_files  # noqa: E402
from monopoly_telemetry.saved_tables import Tables, saved_tables  # noqa: E402

VERSION = "saved_game_standard_analysis_v6"
CLOUD_COST = "cloud/execution_cost.json"


def _json(path: Path, data: Row) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")


def _inventory(saved: Path, run: Path) -> Tables:
    # The RunFiles descriptor is the catalog. Presence of optional files never
    # implies a successful replay, a complete bill or a completed review.
    paths = vars(build_run_files(run.parent, run.name))
    names = {p.name for p in paths.values() if isinstance(p, Path) and p.parent == run}
    names.update(("calls", "completion.json", "recovery_prompts.json", "operator_stop.json"))
    areas = {"run": run, "quality_check": saved / "quality_check", "cloud": saved / "cloud"}
    inventory, totals = [], []
    by_name: Counter[str] = Counter()
    for area, root in areas.items():
        if root.is_symlink():
            raise ValueError(f"Linked source directory {root}")
        if not root.is_dir():
            continue
        files = size = 0
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            if run == saved and area == "run" and rel.parts[0] not in names:
                continue
            if path.is_symlink():
                raise ValueError(f"Linked source file {path}")
            if not path.is_file():
                continue
            length = path.stat().st_size
            files += 1
            size += length
            if area == "run":
                by_name[rel.parts[0]] += length
            inventory.append({"relative_path": path.relative_to(saved).as_posix(), "area": area,
                              "extension": path.suffix.lower(), "size_bytes": length})
        totals.append({"area": area, "files": files, "size_bytes": size, "size_mib": round(size / 2**20, 3)})
    presence = [{"artifact": key, "exists": (run / key).exists(), "size_bytes": by_name[key],
                 "kind": "directory" if (run / key).is_dir() else "file" if (run / key).is_file() else "missing"}
                for key in sorted(names)]
    return {"artifact_presence": presence, "file_inventory": inventory, "file_inventory_summary": totals}


def _checkpoints(path: Path, tables: Tables, note: str) -> None:
    from matplotlib.figure import Figure

    bank = [r for r in tables["bank_inventory_by_turn"] if r["canonical"]]
    turns = [r["turn_index"] for r in bank]
    players = [p["player_id"] for p in tables["players"]]
    data = {p: [] for p in players}
    for row in tables["state_by_turn_player"]:
        if row["canonical"]:
            data[row["player_id"]].append(row)
    labels = [f"Seat {i+1}" for i in range(len(players))]
    metrics = {
        "cash": "Cash", "net_worth_estimate": "Estimated net worth", "property_value": "Deed list value",
        "building_value": "Building value", "mortgage_liability": "Outstanding principal",
        "property_count": "Deeds", "houses": "Houses", "hotels": "Hotels",
    }
    panels, zeros = [], []
    for k, title in metrics.items():
        matrix = [[s[k] for s in data[p]] for p in players]
        if any(any(row) for row in matrix):
            unit = " (game dollars)" if k not in ("property_count", "houses", "hotels") else ""
            panels.append((title + unit, labels, matrix))
        else:
            zeros.append(title.lower())
    stock = [[r[k] for r in bank] for k in ("houses_remaining", "hotels_remaining")]
    panels.append(("Bank inventory", ["Houses", "Hotels"], stock))

    n = len(panels)
    figure = Figure(figsize=(11, 1.8 + sum(.64 + .20 * len(rows) for _, rows, _ in panels)), layout="constrained")
    figure.suptitle(f"First checkpoint per observed turn   /   One game   /   Turns observed {len(turns)}   /   Seats {len(players)}"
                    f"\n{note}", fontsize=12)
    axes = figure.subplots(n, 1, squeeze=False, height_ratios=[len(rows) for _, rows, _ in panels])
    ticks = sorted({round(i * (len(turns) - 1) / 8) for i in range(9)})
    for (ax,), (title, rows, matrix) in zip(axes, panels, strict=True):
        low, high = min(0, min(map(min, matrix))), max(0, max(map(max, matrix)))
        heat = ax.imshow(matrix, aspect="auto", interpolation="nearest", cmap="Blues", vmin=low,
                         vmax=high if high != low else 1)
        ax.set_yticks(range(len(rows)), rows)
        ax.set_xticks(ticks, [turns[i] for i in ticks])
        ax.tick_params(labelsize=8, length=0, pad=4)
        ax.set_title(title, loc="left", fontsize=10)
        ax.spines[:].set_visible(False)
        for y in range(1, len(rows)):
            ax.axhline(y - .5, color="white", linewidth=.6)
        if len(turns) <= 10:
            for x in range(1, len(turns)):
                ax.axvline(x - .5, color="white", linewidth=.6)
            for y, series in enumerate(matrix):
                for x, v in enumerate(series):
                    ax.text(x, y, f"{v:,}", fontsize=8, ha="center", va="center",
                            color="white" if heat.norm(v) > .62 else "#132f42")
        scale = figure.colorbar(heat, ax=ax, ticks=sorted({low, high}), pad=.018, aspect=8)
        scale.ax.tick_params(labelsize=8, length=0)
        scale.outline.set_visible(False)
    footer = "Observed turn index, equally spaced by checkpoint. Seats follow players.csv. Each panel has its own scale."
    if zeros:
        footer += "\nZero for every seat at every checkpoint — " + ", ".join(zeros)
    figure.supxlabel(footer, fontsize=9)
    figure.savefig(path, dpi=135)


def _frequencies(path: Path, tables: Tables, note: str) -> None:
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    groups = [("Resolved decisions", "decision_type", tables["decision_type_counts"]),
              ("Events", "event_type", tables["event_counts"])]
    heights = [max(1, min(25, len(rows))) for _, _, rows in groups]
    figure = Figure(figsize=(10, 2.35 + .22 * sum(heights)), layout="constrained")
    figure.suptitle(f"Counts in one game\n{note}", fontsize=11)
    maximum = max(r["count"] for _, _, rows in groups for r in rows)
    for ax, (label, field, rows) in zip(figure.subplots(2, 1, height_ratios=heights), groups, strict=True):
        top = rows[:25][::-1]
        if not top:
            ax.text(.5, .5, f"{label} · no records", ha="center", va="center", transform=ax.transAxes)
            ax.set_axis_off()
            continue
        counts = [r["count"] for r in top]
        bars = ax.barh(range(len(top)), counts, color="#136b9b", height=.68)
        ax.set_yticks(range(len(top)), [r[field].replace("_", " ").lower() for r in top])
        ax.bar_label(bars, padding=4, fontsize=8, fmt="{:,.0f}")
        ax.set_xlim(0, maximum * 1.13)
        ax.set_title(f"{label} · {sum(r['count'] for r in rows):,} total · types shown {len(top)} of {len(rows)}",
                     fontsize=10, loc="left")
        ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=6))
        ax.grid(axis="x", alpha=.2)
        ax.set_axisbelow(True)
        ax.spines[:].set_visible(False)
        ax.tick_params(labelsize=8, length=0)
    figure.savefig(path, dpi=135)


def _usage_plot(path: Path, calls: list[Row], note: str) -> None:
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    fields = {"cost": "Cost (USD)", "latency_ms": "Latency (ms)", "output_tokens": "Output tokens",
              "reasoning_tokens": "Reasoning tokens"}
    known = {k: [r for r in calls if r[k] is not None] for k in fields}
    shown = [k for k in fields if known[k]]
    missing = [label for k, label in fields.items() if not known[k]]
    figure = Figure(figsize=(10, 1.5 + 1.8 * max(1, len(shown))), layout="constrained")
    figure.suptitle(f"One game   /   Recorded calls {len(calls):,}\n{note}", fontsize=11)
    if not shown:
        figure.text(.5, .5, "No usage values reported for the four fields below", ha="center")
    else:
        axes = figure.subplots(len(shown), 1, squeeze=False, sharex=True)
        for (ax,), k in zip(axes, shown, strict=True):
            data = known[k]
            ax.set_title(f"{fields[k]} · {len(data):,} of {len(calls):,} reported", loc="left", fontsize=10)
            high = max(r[k] for r in data) or 1
            ax.set_ylim(-.18 * high, 1.12 * high)
            ax.set_xlim(-.5, len(calls) - .5)
            ax.axhline(0, linewidth=.7, color="#8397a4")
            ax.scatter([r["call_index"] for r in data], [r[k] for r in data], color="#00679c", s=16, zorder=3)
            gaps = [r["call_index"] for r in calls if r[k] is None]
            ax.scatter(gaps, [-.10 * high] * len(gaps), marker="|", color="#b24614", s=32)
            ax.spines[:].set_visible(False)
            ax.grid(axis="y", alpha=.2)
            ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=10))
            ax.yaxis.set_major_locator(MaxNLocator(integer=k != "cost", nbins=5))
            ax.tick_params(labelsize=8, length=0)
    footer = "Usage row, starting at zero. Orange marks below zero indicate missing reports." if shown else ""
    if missing:
        footer += "\nAbsent on every call — " + ", ".join(missing)
    figure.supxlabel(footer, fontsize=9)
    figure.savefig(path, dpi=135)


def _plots(directory: Path, tables: Tables) -> None:
    directory.mkdir()
    note = status_label(tables["run_summary"][0])
    _checkpoints(directory / "checkpoints.png", tables, note)
    _frequencies(directory / "frequencies.png", tables, note)
    if tables["per_call_usage"]:
        _usage_plot(directory / "usage.png", tables["per_call_usage"], note)


def _reports(directory: Path, tables: Tables, manifest: Row) -> None:
    directory.mkdir()
    r = tables["run_summary"][0]

    def coverage(field: str) -> str:
        known = r["usage_rows"] - r[f"missing_{field}_calls"]
        if not known:
            return "unavailable" if r["usage_rows"] else "no calls"
        return f"${r[f'known_{field}_subtotal']:.8f} on {known} of {r['usage_rows']} calls"

    winner = f"Winner `{r['winner_player_id']}`" if r["winner_player_id"] is not None else "No recorded winner"
    lines = [f"# Game {r['run_id']}", "", f"{winner} · {r['end_reason']} · final turn {r['turn_count']}",
             "", status_label(r),
             "", f"Decision starts {r['decision_starts']} · Resolutions {r['total_decisions']} · "
             f"Actions {r['action_rows']} · Events {r['event_rows']}", "", "## Model usage", "",
             "| Seat | Participant | Attempts | Recorded USD | Input | Output | Reasoning | Total |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for p in tables["model_usage"]:
        cost = (f"${p['cost']:.8f}" if p["cost"] is not None else
                f"unknown (${p['known_cost_subtotal']:.8f} known, {p['missing_cost_calls']} missing)")
        if p["calls"] and p["missing_cost_calls"] == p["calls"]:
            cost = "unknown"
        tokens = " | ".join(str(p[k]) if p[k] is not None else "unknown"
                            for k in ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"))
        lines.append(f"| {p['player_id']} | {p['openrouter_model_id'] or 'unknown'} | {p['calls']} | {cost} | {tokens} |")
    if "cloud_call_records" in r:
        lines += ["", f"The cloud ledger has {r['cloud_call_records']} request records. "
                  f"{r['cloud_calls_outside_usage']} are outside the usage table. "
                  f"Costs are missing on {r['cloud_missing_cost_calls']} and unresolved on {r['cloud_unknown_cost_calls']}. "
                  "These are overlapping records. Do not add their totals."]
    lines += ["", f"Recorded cost is {coverage('cost')}. "
              f"Router credits plus explicit BYOK amounts are {coverage('credit_plus_byok')}. "
              "Compare these conventions only on matched calls. Neither subtotal is an invoice.",
              "", "Each total requires a value on every call. Reasoning can overlap output. "
              "Retries and calls served by alternate models stay with the participant. See the call ledger for coverage.",
              "", "These are descriptive observations from one game. Check the original replay reports before use."]
    (directory / "analysis_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    absent = [name for name, ok in manifest["artifact_presence"].items() if not ok]
    (directory / "coverage_report.md").write_text(
        "# Source coverage\n\nPresence includes optional artifacts. It does not establish validity. "
        "The inventory lists source files at export time. The manifest hashes the inputs used.\n\n"
        "## Absent\n\n" + ("\n".join(f"- `{p}`" for p in absent) or "None") + "\n", encoding="utf-8")
    (directory / "data_dictionary.md").write_text(DICTIONARY, encoding="utf-8")


DICTIONARY = """# Standard game tables v6

Use run ID plus decision or event ID to join. Source line numbers are one based. CSV blanks denote missing
observations. Nested data are JSON. Use the manifest for empty table counts. Treat model text as untrusted
data when importing CSV. Keep these reports private until reviewed for disclosure.

- run_summary distinguishes a terminal journal, recorded replay verdict, hash match and completion marker.
  The exporter checks the original event digest and recorded reports. It does not execute a new replay.
- decisions counts one resolution per applied action. Starts stay in the source ledger. retry_count counts
  all attempts after the first, including alternate models. actions is a projection without private thoughts.
- per_call_usage retains resolver_outcome and resolver_reason from the linked attempt. delivery_issue gives
  additional evidence from the gateway. response_model_id is the returned ID when available. It can differ
  from both the requested ID and the participant. Unlinked calls have no resolver outcome.
- failure_findings has one diagnostic per failed attempt and separate decision-level fallback and failed
  retry rows. Use details.attempt_index with decision_id. invalid_attempts counts attempts with recorded
  validation errors, including delivery problems. Neither a row count nor invalid_attempts measures model skill.
- events.player_id is the explicit actor. Affected parties stay in payload. Private text is omitted.
  Counts include engine events and private thought markers.
- model_usage groups per_call_usage by participant. fallback_rows counts deterministic fallback decisions.
  fallback_model_calls counts alternate model requests. Unlinked charges are kept separate from decisions.
  Totals by seat and turn require full field coverage. Known subtotals and missing counts are explicit.
  Rankings, maxima and latency quantiles use reported values. Seat p95 uses inclusive linear interpolation.
  Summary totals preserve original accounting.
- cost uses the recorded attempt ledger. credit_plus_byok counts gateway_charge plus upstream_inference_cost
  only when raw_usage.is_byok is true. Missing flags or required amounts leave the comparison blank. Never
  add the two cost columns. Each has its own coverage and subtotal. Neither establishes the payer's invoice.
- cloud_call_records counts the separate execution ledger when available. One resolver stage can use several
  transport attempts. cloud_calls_outside_usage lists only unmatched cloud records. A request intent need not
  have reached a provider. Missing or unknown costs preclude a full total. Estimates are never actual charges.
- state_by_turn_player, property_holdings_by_turn and bank_inventory_by_turn distinguish the first saved
  checkpoint per turn (canonical) from a later terminal observation. End balances also appear in players.
  Estimated wealth is cash plus list prices and construction costs minus outstanding principal.
- Trace, failure, flow, thread and review_queue tables are regenerated. Review paths in review_queue.csv
  are relative to this export's tables directory and use its finding IDs. Any prior_review_queue contains
  manual or earlier-version items only. Do not join old labels by row order. Expanded metrics have their
  own definitions and denominators. Generated flags are leads for review, never ground truth.
"""


def _publish(saved: Path, stage: Path, *, name: str, source: str, plots: bool, archive: bool) -> Row:
    run = saved / "run" if (saved / "run").is_dir() else saved
    coverage = _inventory(saved, run)
    logs = read_logs(run, review=True)
    if not archive:
        name = logs.run_id
    summary = read_document(run, "summary.json", logs.hashes)
    out = stage / "analysis"
    expanded = write_metrics(logs, summary, out / "expanded_metrics", source=source)
    hashes = logs.hashes.copy()
    cloud_hashes: dict[str, str] = {}
    execution = read_document(saved, CLOUD_COST, cloud_hashes) if (saved / CLOUD_COST).is_file() else None
    tables = saved_tables(run, logs, summary, hashes, name, expanded["closing_deeds"], execution)
    for folder, group in (("coverage", coverage), ("tables", tables)):
        (out / folder).mkdir()
        for key, rows in group.items():
            write_csv(out / folder / (key + ".csv"), rows)
    if plots:
        _plots(out / "plots", tables)
    info = tables["run_summary"][0]
    manifest = {
        "schema_version": VERSION, "saved_game": name, "run_id": logs.run_id, "run_dir": source,
        "source_status": logs.source_status,
        "source_sha256": hashes, "board_canonical_sha256": expanded["board_canonical_sha256"],
        "cloud_source_sha256": cloud_hashes,
        "trace_analyzer_version": TRACE_ANALYZER_VERSION, "failure_taxonomy_version": FAILURE_TAXONOMY_VERSION,
        "expanded_metrics_version": expanded["schema_version"], "expanded_metrics_dir": "expanded_metrics",
        "standard_analysis_dir": "analysis", "quality_check_dir": "quality_check" if (saved / "quality_check").is_dir() else None,
        "tables": sorted(k + ".csv" for k in tables), "table_rows": {k: len(v) for k, v in tables.items()},
        "plots": sorted(path.name for path in (out / "plots").glob("*.png")),
        "reports": ["analysis_report.md", "coverage_report.md", "data_dictionary.md"],
        "artifact_presence": {r["artifact"]: r["exists"] for r in coverage["artifact_presence"]},
        "counts": {**{k: info[k] for k in ("usage_rows", "decision_starts", "decision_rows", "action_rows", "event_rows")},
                   "state_player_rows": len(tables["state_by_turn_player"]),
                   "property_holding_rows": len(tables["property_holdings_by_turn"]),
                   "quality_check_files": sum(r["area"] == "quality_check" for r in coverage["file_inventory"]),
                   **{"expanded_" + k: expanded["counts"][k] for k in ("trade_episodes", "auction_episodes", "mortgage_episodes")}},
    }
    _reports(out / "reports", tables, manifest)
    _json(out / "manifest.json", manifest)
    zip_name = f"{name}-analysis.zip" if archive else None
    if zip_name:
        with zipfile.ZipFile(stage / zip_name, "x") as bundle:
            for p in sorted(out.rglob("*")):
                if p.is_file():
                    entry = zipfile.ZipInfo(p.relative_to(stage).as_posix())
                    entry.file_size = p.stat().st_size
                    entry.compress_type = zipfile.ZIP_DEFLATED
                    with p.open("rb") as source_file, bundle.open(entry, "w") as dest_file:
                        shutil.copyfileobj(source_file, dest_file)
    _json(stage / "saved_game_manifest.json", {
        "schema_version": "saved_game_layout_v2", "run_id": logs.run_id, "saved_game": name,
        "layout": {"run_dir": source, "standard_analysis_dir": "analysis", "standard_analysis_zip": zip_name,
                   "quality_check_dir": manifest["quality_check_dir"] if run == stage / "run" or not archive else None},
        "analysis_manifest": "analysis/manifest.json", "file_inventory_summary": coverage["file_inventory_summary"],
    })
    return manifest


def generate_analysis(saved_dir: Path) -> Row:
    """Cloud finalizer hook for a private staging tree. The outer export already provides the ZIP."""
    if not (saved_dir / "run").is_dir():
        raise FileNotFoundError(saved_dir / "run")
    targets = ("analysis", "saved_game_manifest.json")
    for filename in targets:
        if os.path.lexists(saved_dir / filename):
            raise FileExistsError(saved_dir / filename)
    with TemporaryDirectory(dir=saved_dir) as temporary:
        stage = Path(temporary)
        manifest = _publish(saved_dir, stage, name=saved_dir.name, source="run", plots=True, archive=False)
        for filename in targets:
            (stage / filename).rename(saved_dir / filename)
    return manifest


def export_archive(saved: Path, output: Path, *, copy_run: bool = False, plots: bool = True) -> Row:
    """Read a standard or legacy flat directory. Publish only into a fresh, separate directory."""
    if os.path.lexists(output):
        raise FileExistsError(output)
    if output.resolve().is_relative_to(saved.resolve()) or saved.is_symlink():
        raise ValueError("Choose a separate output directory and an unlinked game directory")
    if (saved / "run").exists() and (saved / "events.jsonl").exists():
        raise ValueError("Ambiguous flat and nested run")
    run = saved / "run" if (saved / "run").is_dir() else saved
    if not (run / "events.jsonl").is_file():
        raise FileNotFoundError(run / "events.jsonl")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temporary:
        stage = Path(temporary)
        if copy_run:
            # Include the cost evidence without copying the entire cloud request store.
            inventory = _inventory(saved, run)
            for item in inventory["file_inventory"]:
                path = saved / item["relative_path"]
                if item["area"] == "run":
                    target = stage / "run" / path.relative_to(run)
                elif item["area"] == "quality_check" or item["relative_path"] == CLOUD_COST:
                    target = stage / item["relative_path"]
                else:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        source = "run" if copy_run else Path(os.path.relpath(run, output)).as_posix()
        manifest = _publish(stage if copy_run else saved, stage, name=saved.name, source=source, plots=plots, archive=True)
        stage.rename(output)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("saved_games", nargs="+", type=Path, help="Names relative to saved_games/")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "output" / "saved-analysis",
                        help="Destination root. Each game gets its own new subdirectory.")
    parser.add_argument("--copy-run", action="store_true", help="Also copy raw evidence and quality files (private)")
    parser.add_argument("--tables-only", action="store_true", help="Omit PNGs without importing Matplotlib")
    args = parser.parse_args()
    root = SAVED_ROOT.resolve()
    destinations = []
    for name in args.saved_games:
        saved = root / name
        if (name.is_absolute() or ".." in name.parts or not name.parts or saved.resolve() != saved
                or args.output_dir.resolve().is_relative_to(root)):
            parser.error("Use a saved game name and a separate output root outside saved_games/")
        output = args.output_dir / name
        export_archive(saved, output, plots=not args.tables_only, copy_run=args.copy_run)
        destinations.append(str(output))
    print(json.dumps({"archives": destinations}, indent=2))


if __name__ == "__main__":
    main()
