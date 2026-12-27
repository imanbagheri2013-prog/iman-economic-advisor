"""Run the Iran swing screener against a locally available full-market mirror."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from iea.swing_screener import screen_market


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default="data/iran_market_live.json")
    parser.add_argument("--output", default="data/iran_swing_screen.json")
    parser.add_argument("--top", type=int, default=20)
    args = parser.parse_args()
    source = Path(args.input)
    if not source.exists():
        raise SystemExit(f"Market mirror not found: {source}")
    payload = json.loads(source.read_text(encoding="utf-8"))
    report = screen_market(payload, top_n=args.top)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: report.get(k) for k in ("status", "universe_size", "analyzed_symbols", "incomplete_symbols", "candidate_count")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
