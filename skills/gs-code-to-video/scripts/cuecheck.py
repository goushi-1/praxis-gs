"""Map absolute audio times to CFR frame starts and audit observed visual events."""

import argparse
from fractions import Fraction
import json


def check(fps, cues):
    fps = Fraction(fps)
    if fps <= 0:
        raise ValueError("fps must be positive")
    events = []
    for cue in cues:
        parts = cue.split(",")
        if len(parts) > 3:
            raise ValueError("expected seconds[,onset_frame[,peak_frame]]")
        mark = Fraction(parts[0])
        if mark < 0:
            raise ValueError("use a common, nonnegative timeline")
        # Round each absolute mark once. Multiple marks may land on one frame.
        event = {"seconds": parts[0], "nearest_frame": round(mark * fps)}
        if len(parts) >= 2:
            onset = int(parts[1])
            if onset < 0:
                raise ValueError("onset must be nonnegative")
            event["onset_frame"] = onset
            event["offset_ms"] = round(float((onset / fps - mark) * 1000), 3)
        if len(parts) == 3:
            peak = int(parts[2])
            if peak < onset:
                raise ValueError("peak cannot precede onset")
            event["peak_frame"] = peak
            event["rise_frames"] = peak - onset
            event["rise_ms"] = round(float((peak - onset) * 1000 / fps), 3)
        events.append(event)
    return {"fps": str(fps), "events": events}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fps", required=True, help="e.g. 30 or 24000/1001")
    parser.add_argument("cues", nargs="+", metavar="seconds[,onset_frame[,peak_frame]]",
                        help="absolute seconds or sample/rate, optional zero-based visual frames")
    args = parser.parse_args()
    try:
        result = check(args.fps, args.cues)
    except (ValueError, ZeroDivisionError, OverflowError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
