"""Find or read one Blender reference as text. No network, extraction or execution."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1] / "references" / "upstream"
# One short query per intent. Keep specific property and operator names intact.
ALIASES = {
    "修改器": "bpy.ops.object.modifier_add", "模式切换": "bpy.ops.object.mode_set",
    "关键帧": "bpy.types.FCurve.keyframe_points", "动作槽": "create and access action slots",
    "材质槽": "bpy.types.MaterialSlot", "共享材质": "bpy.types.MaterialSlot",
    "原理化": "Principled BSDF", "相机焦距": "bpy.types.Camera.lens",
    "灯光": "Light", "链接库": "Link Append", "追加": "bpy.ops.wm.append",
    "面板": "bpy.types.Panel Basic Panel Example", "注册类": "bpy.utils.register_class",
    "求值": "bpy.types.ID.evaluated_get", "几何节点": "Geometry Nodes",
    "烘焙": "render baking", "扩展": "creating extensions",
}


def load(root=ROOT):
    info = json.loads((root / "source.json").read_text(encoding="utf-8"))
    with gzip.open(root / "pages.json.gz", "rb") as stream:
        raw = stream.read(64 * 1024 * 1024 + 1)
    if len(raw) > 64 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != info["sha256"]:
        raise ValueError("reference checksum mismatch")
    for name in ("NOTICE", "LICENSE-MIT", "LICENSE-APACHE"):
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != info["notices"][name]:
            raise ValueError(f"notice mismatch: {name}")
    pages = json.loads(raw)
    if len(pages) != info["entries"]:
        raise ValueError("reference count mismatch")
    return info, pages


def terms(text):
    return re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.lower())


def find(pages, query, limit=5):
    query = ALIASES.get(query.strip(), query.strip())
    words = terms(query)
    if not words:
        return []
    phrase = " ".join(words)
    results = []
    required = set(words)
    literal = re.compile(r"(?<!\w)" + re.escape(query) + r"(?!\w)", re.I)
    for key, text in pages.items():
        if key.endswith(".json"):
            continue
        title = text.partition("\n")[0].lstrip("# ").strip() if key.endswith(".md") else key
        tokens = terms(title)
        heading = " ".join(tokens)
        if heading == phrase:
            rank = 0
        elif heading.startswith(phrase + " "):
            rank = 1
        elif " " + phrase + " " in " " + heading + " ":
            rank = 2
        elif required.issubset(tokens):
            rank = 3
        elif required.issubset(tokens + terms(key)):
            rank = 5
        else:
            # Some RNA classes group several members under one class heading.
            if len(words) >= 4 and words[:2] == ["bpy", "types"] and (
                    heading == " ".join(words[:3]) or heading.startswith(" ".join(words[:3]) + " ")):
                if not set(words[3:]).issubset(terms(text)):
                    continue
                rank = 4
            elif query.lower() in text.lower() and literal.search(text):
                rank = 6
            else:
                continue
        results.append((rank, key.endswith("/INDEX.md"), len(heading), key, title))
    return [(key, title) for _, _, _, key, title in sorted(results)[:limit]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group(required=True)
    command.add_argument("query", nargs="?")
    command.add_argument("--show", metavar="KEY", help="exact result key, e.g. manual/INDEX.md")
    command.add_argument("--check", action="store_true")
    parser.add_argument("--limit", type=int, default=5, choices=range(1, 21))
    args = parser.parse_args()
    info, pages = load()
    print(f"Blender {info['blender']} | {info['source']}/tree/{info['commit']}/references")
    if args.check:
        print(f"OK {len(pages)} records including {info['examples']} inert Python examples")
        return 0
    if args.show is not None:
        if args.show not in pages:
            parser.error("unknown reference key")
        print(args.show)
        print(pages[args.show])
        return 0
    results = find(pages, args.query, args.limit)
    for key, title in results:
        print(f"{key}\t{title}")
    if not results:
        print("No match. Use a Blender identifier or a short English term.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, EOFError) as error:
        sys.exit(f"Reference unavailable: {error}")
