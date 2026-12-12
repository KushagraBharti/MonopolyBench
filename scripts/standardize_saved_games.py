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

VERSION = "saved_game_standard_analysis_v3"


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


def _plots(directory: Path, tables: Tables) -> None:
    from matplotlib.figure import Figure
    from matplotlib.ticker import MaxNLocator

    directory.mkdir()
    points = [s for s in tables["state_by_turn_player"] if s["canonical"]]
    palette = ("#0072B2", "#D55E00", "#00896C", "#A24482", "#596B75", "#946C00")
    figure = Figure(figsize=(13, 9), layout="constrained")
    panels = figure.subplots(3, 3, sharex=True).flat
    bank = [r for r in tables["bank_inventory_by_turn"] if r["canonical"]]
    figure.suptitle(f"First saved checkpoint of each turn · one game · {len(bank)} observed turns\n"
                    "Balances and assets in game dollars. Check the tables for overlapping points and later states.")
    for k in ("cash", "net_worth_estimate", "property_value", "building_value", "mortgage_liability",
              "property_count", "houses", "hotels"):
        ax = next(panels)
        for i, p in enumerate(tables["players"]):
            data = [s for s in points if s["player_id"] == p["player_id"]]
            ax.scatter([s["turn_index"] for s in data], [s[k] for s in data], s=8, color=palette[i % len(palette)],
                       label=p["player_id"], alpha=.8)
        ax.set_title(k.replace("_", " ").capitalize(), fontsize=11)
        if k == "cash":
            ax.legend(ncols=2, fontsize=8)
    ax = next(panels)
    for i, k in enumerate(("houses_remaining", "hotels_remaining")):
        ax.scatter([r["turn_index"] for r in bank], [r[k] for r in bank], label=k.split("_")[0], s=8, color=palette[i])
    ax.set_title("Bank inventory", fontsize=11)
    ax.legend(fontsize=8)
    for ax in figure.axes:
        low, high = ax.get_ylim()
        ax.set_ylim(low if ax.dataLim.ymin < 0 else 0, max(1, high))
        ax.grid(axis="y", alpha=.2)
        ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=6))
        ax.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
    figure.supxlabel("Turn index")
    figure.savefig(directory / "checkpoints.png", dpi=135)

    figure = Figure(figsize=(13, 8), layout="constrained")
    for ax, field, label in zip(figure.subplots(1, 2), ("decision_type", "event_type"), ("Resolutions", "Events")):
        rows = tables["decision_type_counts" if field == "decision_type" else "event_counts"]
        top = rows[:25][::-1]
        if not top:
            ax.text(.5, .5, "No records", ha="center", va="center", transform=ax.transAxes)
            ax.set_axis_off()
            continue
        ax.barh([r[field].replace("_", " ").lower() for r in top], [r["count"] for r in top], color=palette[0])
        ax.set_ylim(-.7, max(len(top), 8) - .3)
        ax.set_title(f"{label} · {sum(r['count'] for r in rows):,} total · {len(top)} of {len(rows)} types")
        ax.set_xlabel("Count in one game")
        ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=6))
        ax.tick_params(axis="y", labelsize=8)
        ax.set_xlim(left=0)
    figure.savefig(directory / "frequencies.png", dpi=135)

    calls = tables["per_call_usage"]
    if not calls:
        return
    figure = Figure(figsize=(12, 7), layout="constrained")
    figure.suptitle(f"One game · {len(calls)} recorded attempts · gaps indicate missing values")
    for ax, field, title in zip(figure.subplots(2, 2).flat, ("cost", "latency_ms", "output_tokens", "reasoning_tokens"),
                                ("Reported cost (USD)", "Latency (ms)", "Output tokens", "Reasoning tokens")):
        known = [row for row in calls if row[field] is not None]
        if not known:
            ax.set_title(title, fontsize=11)
            ax.set_axis_off()
            ax.text(.5, .5, f"No values reported in {len(calls)} calls", ha="center", va="center", transform=ax.transAxes)
            continue
        ax.scatter([r["call_index"] for r in known], [r[field] for r in known], color=palette[0], s=12)
        ax.set_title(f"{title} · {len(known)} of {len(calls)} reported", fontsize=11)
        ax.set_ylim(0, ax.get_ylim()[1] if any(r[field] for r in known) else 1)
        ax.set_xlim(-.5, len(calls) - .5)
        ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=6))
        if field != "cost":
            ax.yaxis.set_major_locator(MaxNLocator(integer=True, nbins=5))
        ax.grid(axis="y", alpha=.2)
    figure.supxlabel("Usage ledger row (zero based)")
    figure.savefig(directory / "usage.png", dpi=135)


def _reports(directory: Path, tables: Tables, manifest: Row) -> None:
    directory.mkdir()
    r = tables["run_summary"][0]
    lines = [f"# Game {r['run_id']}", "", f"Winner `{r['winner_player_id']}` · {r['end_reason']} · final turn {r['turn_count']}",
             "", status_label(r),
             "", f"{r['total_decisions']} resolutions and {r['action_rows']} actions came from {r['decision_starts']} "
             f"starts. The event journal contains {r['event_rows']} events.", "", "## Model Usage", "",
             "| Seat | Participant | Attempts | Cost in USD | Input | Output | Reasoning | Total |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for p in tables["model_usage"]:
        cost = (f"${p['cost']:.8f}" if p["cost"] is not None else
                f"unknown (${p['known_cost_subtotal']:.8f} known, {p['missing_cost_calls']} missing)")
        tokens = " | ".join(str(p[k]) if p[k] is not None else "unknown"
                            for k in ("input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"))
        lines.append(f"| {p['player_id']} | {p['openrouter_model_id'] or 'unknown'} | {p['calls']} | {cost} | {tokens} |")
    lines += ["", "Each total requires a value on every call. Reasoning can overlap output. "
              "Retries and calls served by alternate models stay with the participant. See the call ledger for coverage.",
              "", "These are descriptive observations from one game. Check the original replay reports before use."]
    (directory / "analysis_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    absent = [name for name, ok in manifest["artifact_presence"].items() if not ok]
    (directory / "coverage_report.md").write_text(
        "# Source coverage\n\nPresence includes optional artifacts. It does not establish validity. "
        "The inventory lists source files at export time. The manifest hashes the inputs used.\n\n"
        "## Absent\n\n" + ("\n".join(f"- `{p}`" for p in absent) or "None") + "\n", encoding="utf-8")
    (directory / "data_dictionary.md").write_text(DICTIONARY, encoding="utf-8")


DICTIONARY = """# Standard game tables v3

Use run ID plus decision or event ID to join. Source line numbers are one based. CSV blanks denote missing
observations. Nested data are JSON. Use the manifest for empty table counts. Treat model text as untrusted
data when importing CSV. Keep these reports private until reviewed for disclosure.

- run_summary distinguishes a terminal journal, recorded replay verdict, hash match and completion marker.
  The exporter checks the original event digest and recorded reports. It does not execute a new replay.
- decisions counts one resolution per applied action. Starts stay in the source ledger. retry_count counts
  all attempts after the first, including alternate models. actions is a projection without private thoughts.
- events.player_id is the explicit actor. Affected parties stay in payload. Private text is omitted.
  Counts include engine events and private thought markers.
- model_usage groups per_call_usage by participant. fallback_rows counts deterministic fallback decisions.
  fallback_model_calls counts alternate model requests. Unlinked charges are kept separate from decisions.
  Totals by seat and turn require full field coverage. Known subtotals and missing counts are explicit.
  Rankings, maxima and latency quantiles use reported values. Summary totals preserve original accounting.
- state_by_turn_player, property_holdings_by_turn and bank_inventory_by_turn distinguish the first saved
  checkpoint per turn (canonical) from a later terminal observation. End balances also appear in players.
  Estimated wealth is cash plus list prices and construction costs minus outstanding principal.
- Trace, failure, flow, thread and review_queue tables are regenerated. Any prior_review_queue contains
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
    tables = saved_tables(run, logs, summary, hashes, name, expanded["closing_deeds"])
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
                    bundle.writestr(entry, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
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
            # Only raw inputs and quality evidence. Never promote unrelated root files into a run.
            inventory = _inventory(saved, run)
            for item in inventory["file_inventory"]:
                path = saved / item["relative_path"]
                if item["area"] == "run":
                    target = stage / "run" / path.relative_to(run)
                elif item["area"] == "quality_check":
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
