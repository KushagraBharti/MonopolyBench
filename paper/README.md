# Research paper

## December research addendum

[Four mortgages, one deed left out](financing.pdf) · [LaTeX](financing.tex) · [Interactive figure](financing.html) · [Protocol and replication](../docs/review/README.md)

The addendum separates the historical payment result from a new controlled test of simple arithmetic policies. Download the HTML file and open it locally to compare rules and inspect a failed portfolio. Rebuild the PDF in this directory with `latexmk -lualatex financing.tex`. This working draft preserves the November release unchanged.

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

The existing `paper/figures/`, `paper/scripts/`, `paper/supplement/`, `claim_source_audit.md` and `final_build_manifest.json` are legacy materials from an earlier eight-game paper. They are retained for provenance. Use the links above for the current twenty-game paper.
