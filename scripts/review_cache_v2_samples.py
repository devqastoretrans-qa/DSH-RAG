"""Weekly Semantic Cache V2 sample-review script for manual correctness audits."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.semantic_cache_v2 import get_semantic_cache_v2


def main() -> None:
    parser = argparse.ArgumentParser(description="Sample Semantic Cache V2 entries for weekly QA review.")
    parser.add_argument("--limit", type=int, default=20, help="Number of random entries to sample")
    parser.add_argument("--lane", default=None, help="Optional lane filter")
    parser.add_argument("--out", default=None, help="Optional JSON output path")
    args = parser.parse_args()

    cache = get_semantic_cache_v2()
    samples = cache.sample_entries(limit=args.limit)
    if args.lane:
        samples = [s for s in samples if s.get("lane") == args.lane]

    print(f"=== Semantic Cache V2 Weekly Sample ({len(samples)} entries) ===")
    for idx, row in enumerate(samples, start=1):
        print(
            f"[{idx}] id={row['entry_id']} lane={row['lane']} hits={row['hit_count']} "
            f"created={row['created_at']}"
        )
        print(f"    Q: {row['query']}")
        print(f"    A: {row['answer_preview']}")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(samples, indent=2), encoding="utf-8")
        print(f"Saved sample report to {out_path}")


if __name__ == "__main__":
    main()
