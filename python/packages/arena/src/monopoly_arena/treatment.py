"""Version the executable treatment without including generated run artifacts."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from .paths import resolve_repo_root
from .player_config import PlayerConfig


@lru_cache(maxsize=1)
def treatment_fingerprint() -> str:
    root = resolve_repo_root()
    paths: list[Path] = []
    for package in ("engine", "arena"):
        paths.extend((root / "python" / "packages" / package / "src").rglob("*.py"))
    paths.extend((root / "contracts" / "schemas").glob("*.json"))
    paths.extend((root / "contracts" / "data").glob("*.json"))
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def local_run_id(
    prefix: str, seed: int, players: list[PlayerConfig], *,
    max_turns: int | None, max_trade_exchanges: int, max_auction_actions: int,
) -> str:
    """Keep the established CLI and API names aligned, including explicit null settings."""
    settings = {
        "seed": seed,
        "treatment_fingerprint": treatment_fingerprint(),
        "max_turns": max_turns,
        "max_trade_exchanges": max_trade_exchanges,
        "max_auction_actions": max_auction_actions,
        "players": [
            {"player_id": p.player_id, "name": p.name, "openrouter_model_id": p.openrouter_model_id,
             "system_prompt": p.system_prompt, "provider": p.provider, "reasoning": p.reasoning}
            for p in players
        ],
    }
    digest = hashlib.sha1(json.dumps(settings, sort_keys=True).encode()).hexdigest()[:8]
    return f"{prefix}-{seed}-{digest}"
