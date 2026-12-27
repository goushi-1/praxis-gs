"""Sample a piecewise-linear scroll plan for evenly spaced frames (no media I/O)."""
import argparse
from fractions import Fraction
import json
from math import ceil


def read_keys(tokens, segments):
    keys = []
    for token in tokens:
        left, _, right = token.partition(":")
        s, t = Fraction(left), Fraction(right)
        if keys and s <= keys[-1][0]:
            raise ValueError("scroll positions must strictly increase")
        if not 0 <= t <= segments:
            raise ValueError("clip position outside the plan")
        keys.append((s, t))
    if len(keys) < 2:
        raise ValueError("at least two s:t keys required")
    return keys


def position(keys, s):
    if s <= keys[0][0]:
        return keys[0][1]
    for (start, a), (end, b) in zip(keys, keys[1:]):
        if s <= end:
            return a + (b - a) * (s - start) / (end - start)
    return keys[-1][1]


def sample(keys, counts, s, *, neighbors=False):
    t = position(keys, s)
    clip = min(int(t), len(counts) - 1)
    x = (t - clip) * (counts[clip] - 1)
    frame = int(x + Fraction(1, 2))
    row = {"s": str(s), "t": str(t), "clip": clip, "frame": frame}
    if neighbors:
        row.update(lower=int(x), upper=ceil(x), upper_weight=str(x - int(x)))
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, nargs="+", required=True, metavar="COUNT")
    parser.add_argument("--keys", nargs="+", required=True, metavar="S:T")
    parser.add_argument("--at", nargs="+", required=True, metavar="S")
    parser.add_argument("--neighbors", action="store_true",
                        help="include bounding frames and the exact weight of the upper frame")
    args = parser.parse_args()
    if min(args.frames) < 1:
        parser.error("each clip must have at least one frame")
    try:
        keys = read_keys(args.keys, len(args.frames))
        rows = [sample(keys, args.frames, Fraction(s), neighbors=args.neighbors)
                for s in args.at]
    except (ValueError, ZeroDivisionError) as exc:
        parser.error(str(exc))
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
