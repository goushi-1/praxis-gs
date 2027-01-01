"""Compare a reviewed GitHub source ZIP with the pinned Blender reference.

Only --out writes, and only to a new candidate directory. Never extract or run
archive members. The Skill, practice notes and installed copies are not targets.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import zipfile

REPO = "LevyBytes/AI-SKILL-blender"
PIN = Path(__file__).resolve().parents[1] / "skills/gs-blender/references/upstream"
NOTICES = ("LICENSE-MIT", "LICENSE-APACHE", "NOTICE")
DATA = "pages.json.gz"
MAX_SIZE = 64 * 1024 * 1024


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect(archive, commit, version):
    if not re.fullmatch("[a-f0-9]{40}", commit) or archive.comment != commit.encode():
        raise ValueError("ZIP commit differs from the independently checked GitHub revision")
    if not re.fullmatch(r"\d+\.\d+", version):
        raise ValueError("use Blender major.minor")
    entries = archive.infolist()
    if len(entries) > 50000 or sum(f.file_size for f in entries) > MAX_SIZE:
        raise ValueError("review increased corpus size first")
    root = "AI-SKILL-blender-"
    names = {i.filename.split("/")[0] for i in entries}
    if len(names) != 1 or names.pop() not in (root + commit, root + "main"):
        raise ValueError("unexpected archive root")

    seen, pages, metadata = set(), {}, {}
    for item in entries:
        key = item.filename.partition("/")[2]
        if item.is_dir():
            continue
        if (not re.fullmatch(r"[\w./-]+", key, re.ASCII)
                or any(p in ("", ".", "..") for p in key.split("/"))
                or key.casefold() in seen or item.file_size > 2 * 1024 * 1024
                or (item.external_attr >> 16) & 0o170000 not in (0, 0o100000)):
            raise ValueError(f"unexpected archive member {key!r}")
        seen.add(key.casefold())
        if key in (*NOTICES, "SKILL.md"):
            metadata[key] = archive.read(item)
        elif key.startswith("references/"):
            if (not key.endswith((".json", ".md"))
                    and not (key.startswith("references/python-api/examples/")
                             and key.endswith(".py"))):
                raise ValueError(f"review new data type {key}")
            text = archive.read(item).decode("utf-8")
            if not text.strip() or "\0" in text or "\x1b" in text:
                raise ValueError(f"invalid text {key}")
            pages[key.removeprefix("references/")] = text

    if not all(metadata.get(k) for k in (*NOTICES, "SKILL.md")):
        raise ValueError("review missing or changed notices")
    if b"license: MIT OR Apache-2.0" not in metadata["SKILL.md"]:
        raise ValueError("review licensing before updating")
    if f"Blender {version}." not in pages.get("blender-version-and-context.md", ""):
        raise ValueError("review Blender version boundary")
    for index in ("INDEX.md", "manual/INDEX.md", "python-api/INDEX.md",
                  "python-api/types/INDEX.md", "python-api/operators/INDEX.md"):
        if index not in pages:
            raise ValueError(f"missing {index}")
    for catalog in ("topics.json", "manual/topics.json", "python-api/topics.json"):
        for topic in json.loads(pages[catalog])["topics"]:
            if topic["file"].removeprefix("references/") not in pages:
                raise ValueError(f"missing topic {topic['file']}")
    return pages, metadata


def build(archive, commit, version, out=None):
    with zipfile.ZipFile(archive) as z:
        pages, metadata = inspect(z, commit, version)
    raw = json.dumps(pages, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_SIZE:
        raise ValueError("uncompressed catalog too large")
    record = dict(source=f"https://github.com/{REPO}", commit=commit, blender=version,
                  entries=len(pages), examples=sum(k.endswith(".py") for k in pages),
                  sha256=sha(raw), notices={n: sha(metadata[n]) for n in NOTICES})
    print(json.dumps(record, indent=2))
    if PIN.exists():
        previous = json.loads((PIN / "source.json").read_text("utf-8"))
        old_raw = gzip.decompress((PIN / DATA).read_bytes())
        if sha(old_raw) != previous["sha256"]:
            raise ValueError("local reference drift")
        for name in NOTICES:
            if not (sha((PIN / name).read_bytes()) == previous["notices"][name]
                    == record["notices"][name]):
                raise ValueError(f"review notice change: {name}")
        old = json.loads(old_raw)
        print("Previous", previous["commit"], "Blender", previous["blender"])
        for label, paths in [
            ("added", pages.keys() - old.keys()), ("removed", old.keys() - pages.keys()),
            ("changed", {k for k in pages.keys() & old.keys() if pages[k] != old[k]})
        ]:
            print(label, len(paths), *sorted(paths)[:8])
    if out is not None:
        out.mkdir(exist_ok=False)
        for name in NOTICES:
            (out / name).write_bytes(metadata[name])
        with gzip.GzipFile(filename=str(out / DATA), mode="xb", mtime=0) as f:
            f.write(raw)
        (out / "source.json").write_text(json.dumps(record, indent=2) + "\n",
                                       encoding="utf-8", newline="\n")
    return record


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("archive", type=Path)
    cli.add_argument("--commit", required=True)
    cli.add_argument("--blender", required=True)
    cli.add_argument("--out", type=Path, help="new, non-existing directory")
    args = cli.parse_args()
    build(args.archive, args.commit, args.blender, args.out)
