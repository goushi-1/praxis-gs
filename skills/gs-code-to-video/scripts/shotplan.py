"""Plan hard cuts using zero-based frames and cumulative audio sample boundaries."""

import argparse
from fractions import Fraction
import json


def plan(lengths, fps, rate):
    fps = Fraction(fps)
    if fps <= 0 or rate <= 0 or not lengths or any(n <= 0 for n in lengths):
        raise ValueError("fps, sample rate, and all shot lengths must be positive")

    def sample(frame):
        # Round cumulative boundaries, never individual shot durations.
        return round(frame * rate / fps)

    shots = []
    start = 0
    for count in lengths:
        end = start + count
        shots.append({
            "frames": [start, end],
            "samples": [sample(start), sample(end)],
            "inspect": sorted({start, start + count // 2, end - 1}),
        })
        start = end
    return {"fps": str(fps), "sample_rate": rate, "intervals": "[start,end)",
            "frames": start, "seconds": str(start / fps),
            "samples": sample(start), "shots": shots}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fps", required=True, help="e.g. 24 or 30000/1001")
    parser.add_argument("--rate", type=int, required=True, help="samples per second per channel")
    parser.add_argument("lengths", nargs="+", type=int, help="frame count of each shot")
    args = parser.parse_args()
    try:
        result = plan(args.lengths, args.fps, args.rate)
    except (ValueError, ZeroDivisionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
