"""Compare two independent original observations and one candidate, without running their code."""

import argparse
import json
from itertools import combinations
from pathlib import Path


def unique_keys(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate JSON key")
    return result


def nonfinite(_):
    raise ValueError("NaN and infinity are invalid JSON")


def number(token):
    # A tuple cannot come from JSON. Keep numeric spellings distinct from booleans and strings.
    return (token,)


def load(path):
    cases = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys,
                       parse_int=number, parse_float=number, parse_constant=nonfinite)
    if not isinstance(cases, dict) or not cases:
        raise ValueError("expected a non-empty object of cases")
    for key, case in cases.items():
        if not key.strip() or not isinstance(case, dict) or set(case) != {"input", "observed"}:
            raise ValueError("each named case needs exactly input and observed")
    return cases


def compare(first, repeat, candidate):
    results = {key: [] for key in ("matched", "changed", "unstable", "input_changed",
                                   "baseline_missing", "candidate_missing", "unexpected")}
    for key in sorted(first.keys() | repeat.keys() | candidate.keys()):
        if key not in first and key not in repeat:
            results["unexpected"].append(key)
            continue
        if key not in candidate:
            results["candidate_missing"].append(key)
        if key not in first or key not in repeat:
            results["baseline_missing"].append(key)
            continue
        same_input = first[key]["input"] == repeat[key]["input"]
        unstable = same_input and first[key]["observed"] != repeat[key]["observed"]
        if unstable:
            results["unstable"].append(key)
        if not same_input or (key in candidate and candidate[key]["input"] != first[key]["input"]):
            results["input_changed"].append(key)
        elif key in candidate and not unstable:
            if candidate[key]["observed"] != first[key]["observed"]:
                results["changed"].append(key)
            else:
                results["matched"].append(key)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("original", "repeat", "candidate"):
        parser.add_argument(arg, type=Path)
    paths = list(vars(parser.parse_args()).values())
    try:
        if any(a.samefile(b) for a, b in combinations(paths, 2)):
            parser.error("use three separate observation files")
        results = compare(*(load(p) for p in paths))
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(results, indent=2))
    if results["changed"]:
        return 1
    return 2 if any(ids for key, ids in results.items() if key != "matched") else 0


if __name__ == "__main__":
    raise SystemExit(main())
