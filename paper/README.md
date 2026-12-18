# Research paper

## December research addendum

[Four mortgages, one deed left out](financing.pdf) · [LaTeX](financing.tex) · [Interactive figure](financing.html) · [Protocol and replication](../docs/review/README.md)

The three-page addendum covers the historical payment census, a completed comparison of deterministic rules and the limits of the [proposed study](../analysis/financing/trial/protocol.md). No model has been tested on the new design. The [receipt reconciliation](../docs/review/receipt_totals.md) explains the different counts on the earlier model panel. Download the HTML and open it locally to compare all eight rules and inspect both instructions in a pilot case.

From the repository root, rebuild into a new directory. The timestamp is fixed to 12 December 2026 UTC. LuaTeX 1.24.0 with TeX Gyre Pagella and Heros produced the deposited PDF. Font and package versions can change the bytes.

```sh
mkdir -p output
build=$(mktemp -d "$PWD/output/financing-paper.XXXXXX")
(cd paper && SOURCE_DATE_EPOCH=1797033600 FORCE_SOURCE_DATE=1 TZ=UTC \
  latexmk -lualatex -halt-on-error -outdir="$build" financing.tex)
cmp "$build/financing.pdf" paper/financing.pdf
```

The [offline publication check](../analysis/financing/test_financing.py) reconciles the table and chart with the [saved numbers](../docs/review/summary.json). It requires no study run.

## November preprint

The current preprint is **Financial Assessment and Strategic Bargaining by LLM Agents in Twenty Complete Monopoly Games**, by Kushagra Bharti, November 2026. The main text occupies seven pages; the complete PDF has 30 pages with references and supplement.

- [Read the PDF](../docs/research_raw/paper_finalization_2026-11-14/integrated/manuscript.pdf).
- [Download the source and evidence ZIP](../docs/research_raw/paper_finalization_2026-11-14/integrated/release.zip).
- [Build instructions](../docs/research_raw/paper_finalization_2026-11-14/integrated/README.md), [LaTeX entry point](../docs/research_raw/paper_finalization_2026-11-14/integrated/manuscript.tex) and [active source files](../docs/research_raw/paper_finalization_2026-11-14/integrated/ACTIVE_SOURCES.md).
- [Evidence map](../docs/research_raw/paper_finalization_2026-11-14/integrated/evidence_map.md), [verification](../docs/research_raw/paper_finalization_2026-11-14/integrated/VERIFICATION.md) and [publication receipt](../docs/research_raw/paper_finalization_2026-11-14/PUBLICATION.json).
- [Complete drafts and review history](../docs/research_raw/paper_finalization_2026-11-14/README.md), including [final review decisions](../docs/research_raw/paper_finalization_2026-11-14/final_review/ADJUDICATION.md).

The release is preserved at tag [`paper-2026-11-15`](https://github.com/KushagraBharti/MonopolyBench/tree/paper-2026-11-15/docs/research_raw/paper_finalization_2026-11-14/integrated). The source ZIP builds without the saved-game archive. Optional record checks use the repository's historical inputs and saved games, identified by paths and hashes in the package.

## Where the materials live

The final manuscript, derived evidence and release archive remain together in `docs/research_raw/paper_finalization_2026-11-14/integrated/`. The surrounding finalization directory preserves all four complete drafts, reviews and integration decisions. Earlier revisions remain in their dated directories under `docs/research_raw/`; original gameplay artifacts remain under `saved_games/`.

The existing `paper/figures/`, `paper/scripts/`, `paper/supplement/`, `claim_source_audit.md` and [build manifest](final_build_manifest.json) belong to an earlier eight-game paper. Use an isolated copy at [the historical revision](https://github.com/KushagraBharti/MonopolyBench/tree/8591a7eb77e47159ffc6ef1c3c0fc3ad478d5e23/paper) to reconstruct those materials. The figure generator writes to the figure directory. The packaging script reuses a staging folder and replaces its ZIP. Neither script builds the twenty-game paper or this addendum.
