"""Optional provenance check against the authors' extracted offline archive."""
import sys
from pathlib import Path
from hashlib import sha256
import json

from portfolios import BILLS, BOARD


def export(root):
    # Only run with a trusted local copy. The archived design generates the old draw.
    sys.path[:0] = [str(root / name) for name in ("analysis/difficulty_tier", "fresh_cases", "plan_study/design")]
    import screen
    import generate
    import issue
    import verify

    board, bank, prior, _, _ = screen.draw_inputs(root, issue, generate, verify)
    if board != json.loads(BOARD.read_bytes()) or sorted({c["debt"] for c in bank if 200 <= c["debt"] <= 1000}) != BILLS:
        raise ValueError("Board or bills differ")
    for seed in screen.SEEDS:
        cases, _ = issue.issue(seed, board, bank, prior, generate, verify)
        prior.update(screen.footprints(cases))
    if len(prior) != 313:
        raise ValueError("Unexpected prior ownership count")
    return sorted(sha256(",".join(sorted(keys)).encode()).hexdigest()
                  for keys in prior if 6 <= len(keys) <= 9)


if __name__ == "__main__":
    print(*export(Path(sys.argv[1]).resolve()), sep="\n")
