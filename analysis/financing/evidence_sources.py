"""Byte and quotation checks for the frozen November release. Standard library only."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Iterator
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
NOVEMBER = ROOT / "docs/research_raw/paper_finalization_2026-11-14/integrated"
OCTOBER = "docs/research_raw/paper_adversarial_2026-10-29/executable_audit"
ZIP_SHA = "0ac5a332817bc5f9350282277c3c441571d8af3bed0c38a84831baec5ec77c37"
Row = dict[str, Any]


def require(ok: bool, label: str) -> None:
    if not ok:
        raise ValueError(label)  # Avoid logging response text.


def release() -> Row:
    """Bind external source paths to the shipped ZIP before following any references."""
    archive = NOVEMBER / "release.zip"
    require(sha256(archive.read_bytes()).hexdigest() == ZIP_SHA, "Wrong November release")
    prefix = "monopolybench-paper/"
    data = {}
    with ZipFile(archive) as package:
        manifest = package.read(prefix + "release_manifest.json")
        require(manifest == (NOVEMBER / "release_manifest.json").read_bytes(), "Manifest changed")
        files = json.loads(manifest)["files"]
        members = [prefix + name for name in [*files, "release_manifest.json"]]
        require(len(files) == 95 and sorted(package.namelist()) == sorted(members), "Wrong ZIP inventory")
        for rel, digest in files.items():
            raw = package.read(prefix + rel)
            require(sha256(raw).hexdigest() == digest and raw == (NOVEMBER / rel).read_bytes(), rel)
            if rel.startswith("data/") and rel.endswith(".json"):
                data[Path(rel).stem] = json.loads(raw)
            if rel == "sections/cohort_table.tex":
                data["cohort_table"] = [line.split(" & ") for line in raw.decode().splitlines()
                                        if line[:1].isdigit()]
    return data


def references(data: Row) -> Iterator[Row]:
    """Direct, excerpted and cross-field references use different archival conventions."""
    for key in ("transcript", "opus_quote", "fable_quote", "additional_quote", "integration_quote",
                "finalization_quote"):
        manifest = data[key + "_manifest"]
        for quote in manifest["quotes"]:
            if "span_codepoints" in quote:
                spans = [{"span": quote["span_codepoints"], "text": quote["excerpt"]}]
            else:
                spans = quote.get("spans") or quote["excerpts"]
            require(bool(spans), quote["id"])
            for item in spans:
                field = manifest["fields"][item["field_id"]] if "field_id" in item else quote
                yield {**field, "excerpt": item["text"], "span": item["span"]}
    yield from data["initial_text_manifest"]["fields"]
    yield from data["all_channels_manifest"]["fields"]
    yield from data["assessment_subset"]["additional_fields"]


def field_text(row: Row, ref: Row) -> str:
    if "json_pointer" not in ref:  # The 21 additional readings select the note, else final explanation.
        note = row["final_action"].get("private_thought")
        channel = "authored note" if note else "returned explanation"
        require(channel == ref["selected_channel"], "Wrong assessment channel")
        text = note or row["attempts"][-1]["raw_response"]["choices"][0]["message"]["reasoning"]
    else:
        text = row
        for token in ref["json_pointer"].lstrip("/").split("/"):
            k = token.replace("~1", "/").replace("~0", "~")
            text = text[int(k)] if isinstance(text, list) else text[k]
    if not isinstance(text, str):
        raise ValueError("Non-text reference")
    return text


class Sources:
    """Consume each source once, checking full bytes and just the referenced JSON fields."""

    def __init__(self, data: Row):
        self.pending: dict[str, str] = {}
        self.fields: dict[tuple[str, int | None], list[Row]] = defaultdict(list)
        self.n_fields = 0
        self.decision_bytes = 0
        self.n_journals = 0
        require(len(data["input_hashes"]) == 53, "Wrong release inputs")
        for pins in (data["input_hashes"], data["source_hashes"],
                     data["initial_text_manifest"]["sources"], data["complete_financing_records"]["sources"]):
            for name, digest in pins.items():
                self.pin(name, digest)
        for source in [*data["integration_inputs"].values(), *data["annotation_sources"]["entries"]]:
            self.pin(source["source"], source["sha256"])
        for ref in references(data):
            self.pin(ref["source"], ref["source_sha256"])
            self.fields[ref["source"], ref["jsonl_line_1based"]].append(ref)
        audit = data["historical_audit_results"]
        self.pin(f"{OCTOBER}/run_audit.py", audit["runner_sha256"])
        manifest = f"{OCTOBER}/inputs_manifest.json"
        self.pin(manifest, audit["input_manifest_sha256"])
        for path, digest in self.document(manifest)["files"].items():
            self.pin(f"{OCTOBER}/{path}", digest)
        for number, folder in data["game_map"].items():
            self.pin(folder + "/actions.jsonl", self.pending[f"{OCTOBER}/inputs/g{int(number):02}/actions.jsonl"])

    def pin(self, name: str, digest: str) -> None:
        require(self.pending.setdefault(name, digest) == digest, f"Conflicting pins for {name}")

    def observe(self, name: str, line: int | None, row: Row) -> None:
        for ref in self.fields.pop((name, line), []):
            text = field_text(row, ref)
            require(sha256(text.encode()).hexdigest() == ref["field_sha256"], f"Field at {name}:{line}")
            for key in ("text", "full_field", "field_text"):
                # The four additional quotes use full_field as a completeness flag.
                if key == "full_field" and isinstance(ref.get(key), bool):
                    require(ref[key] == (ref["excerpt"] == text), f"Completeness at {name}:{line}")
                else:
                    require(key not in ref or text == ref[key], f"Full text at {name}:{line}")
            if "span" in ref:
                start, end = ref["span"]
                require(0 <= start < end <= len(text) and text[start:end] == ref["excerpt"],
                        f"Quote at {name}:{line}")
            self.n_fields += 1

    def document(self, name: str) -> Any:
        raw = (ROOT / name).read_bytes()
        require(sha256(raw).hexdigest() == self.pending.pop(name), name)
        obj = json.loads(raw)
        self.observe(name, None, obj)
        return obj

    def journal(self, name: str) -> Iterator[Row]:
        digest = sha256()
        size = 0
        with (ROOT / name).open("rb") as f:
            for i, line in enumerate(f, 1):
                digest.update(line)
                size += len(line)
                row = json.loads(line)
                self.observe(name, i, row)
                yield row
        require(digest.hexdigest() == self.pending.pop(name), name)
        if name.endswith("/decisions.jsonl"):
            self.decision_bytes += size
            self.n_journals += 1

    def finish(self) -> None:
        for name in list(self.pending):
            if (name, None) in self.fields:
                self.document(name)
            else:
                require(sha256((ROOT / name).read_bytes()).hexdigest() == self.pending.pop(name), name)
        require(not self.fields and self.n_fields == 132, "Missing source spans")
        require(self.n_journals == 20 and self.decision_bytes == 370_886_752, "Missing decision journal")
