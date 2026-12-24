import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def row(keys, clicks, impressions, position):
    """A Search Analytics row with a consistent CTR."""
    if isinstance(keys, str):
        keys = [keys]
    return {
        "keys": keys,
        "clicks": clicks,
        "impressions": impressions,
        "ctr": (clicks / impressions) if impressions else 0.0,
        "position": position,
    }
