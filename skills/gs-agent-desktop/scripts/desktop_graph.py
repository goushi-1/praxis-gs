"""Read-only canvas semantics. Document edges are never inferred from pixels or focus."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re

from desktop_task import TaskError, View, _inside, _protected, check, digest


@dataclass(frozen=True)
class Part:
    id: str
    label: str
    group: str | None = None
    is_group: bool = False


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    output: str | None = None
    input: str | None = None


def _word(v):
    return type(v) is str and v.strip() and len(v) <= 512 and "\0" not in v


@dataclass(frozen=True)
class Graph:
    """Only explicitly identified nodes, group membership and directed links."""
    parts: tuple[Part, ...]
    edges: tuple[Edge, ...]

    def __post_init__(self):
        check(type(self.parts) is tuple and 1 <= len(self.parts) <= 4096
              and type(self.edges) is tuple and len(self.edges) <= 16384, "invalid graph size")
        index = {}
        for p in self.parts:
            check(type(p) is Part and _word(p.id) and _word(p.label) and type(p.is_group) is bool
                  and (p.group is None or _word(p.group)), "need explicit IDs and labels")
            check(p.id not in index, "duplicate graph ID", "ambiguous")
            index[p.id] = p
        check(any(not p.is_group for p in self.parts), "no graph nodes", "missing")
        for p in self.parts:
            trail = set()
            while p.group is not None:
                check(p.group in index and index[p.group].is_group, "missing parent group", "missing")
                check(p.group not in trail and len(trail)<64, "cyclic or excessive group nesting")
                trail.add(p.group)
                p = index[p.group]
        for e in self.edges:
            check(type(e) is Edge and _word(e.source) and _word(e.target)
                  and all(v is None or _word(v) for v in (e.output, e.input)), "invalid edge")
            check(e.source in index and e.target in index, "missing edge endpoint", "missing")

    @classmethod
    def workflow(cls, document):
        """Explicit nodes/data.label/parentId and edges with optional port handles."""
        check(type(document) is dict and type(document.get("nodes")) is list
              and type(document.get("edges")) is list, "expected a workflow export")
        nodes, edges = [], []
        for n in document["nodes"]:
            check(type(n) is dict and type(n.get("data")) is dict, "missing node data")
            nodes.append(Part(n.get("id"), n["data"].get("label"), n.get("parentId"), n.get("type")=="group"))
        for e in document["edges"]:
            check(type(e) is dict, "invalid connection")
            edges.append(Edge(e.get("source"), e.get("target"), e.get("sourceHandle"), e.get("targetHandle")))
        return cls(tuple(nodes), tuple(edges))

    @classmethod
    def flowchart(cls, source):
        """Strict Mermaid subset. One declaration or directed chain per line, no execution."""
        check(type(source) is str and 0 < len(source) <= 262144, "need a bounded flowchart")
        lines = [s.strip() for s in source.splitlines() if s.strip()]
        check(lines and re.fullmatch(r"(flowchart|graph)\s+(LR|RL|TB|TD|BT)", lines[0]),
              "only a plain flowchart block is supported", "unsupported")
        identifier = r"[A-Za-z_][A-Za-z_0-9]*"
        token = re.compile(rf"({identifier})(?:\[([^\[\]<>&\x00]+)\])?")
        parts, edges, stack = {}, [], []
        for line in lines[1:]:
            if line == "end":
                check(stack, "unmatched end")
                stack.pop()
                continue
            group = re.fullmatch(rf"subgraph\s+({identifier})", line)
            parent = stack[-1] if stack else None
            if group:
                uid = group[1]
                check(uid not in parts, "duplicate group", "ambiguous")
                parts[uid] = Part(uid, uid, parent, True)
                stack.append(uid)
                continue
            previous = None
            for item in line.split("-->"):
                m = token.fullmatch(item.strip())
                check(m and m[1] not in {"end","subgraph","click","style","class","direction"},
                      "unsupported node, edge or directive", "unsupported")
                uid, caption = m.groups()
                if caption is not None:
                    part = Part(uid, caption, parent)
                    check(uid not in parts or parts[uid] == part, "conflicting node declarations", "ambiguous")
                    parts[uid] = part
                else:
                    check(uid in parts and not parts[uid].is_group,
                          "reference an explicitly declared node", "missing")
                if previous is not None:
                    edges.append(Edge(previous, uid))
                previous = uid
        check(not stack, "unclosed group")
        return cls(tuple(parts.values()), tuple(edges))

    @classmethod
    def parse(cls, source):
        """One caller-selected workflow export, flowchart, or fenced diagram."""
        if type(source) is dict:
            return cls.workflow(source)
        check(type(source) is str and 0 < len(source) <= 262144, "need one bounded source")
        if "```" in source:
            fences = [i for i, line in enumerate(source.splitlines()) if line.strip().startswith("```")]
            lines = source.splitlines()
            check(len(fences)==2 and lines[fences[0]].strip()=="```mermaid"
                  and lines[fences[1]].strip()=="```", "select one explicit diagram", "ambiguous")
            source = "\n".join(lines[fences[0]+1:fences[1]])
        return cls.flowchart(source)

    def discover(self, view, *, labels=None, pins=None):
        """Find a unique named/identified root with the complete label multiset."""
        check(not view.partial and view.root is None, "start from a complete window", "unavailable")
        labels = {"role":"statictext"} if labels is None else labels
        View._validate(labels)
        check(labels.get("role"), "need the label role")
        expected = Counter(p.label for p in self.parts)
        buckets = defaultdict(list)
        containers = {"group","grouping","region","pane","canvas","document","graphics","diagram"}
        for leaf in view._find(labels):
            for i in range(1,len(leaf)):
                path = leaf[:i]
                if view._nodes[path].get("role") in containers:
                    buckets[path].append(leaf)
        candidates = []
        for path, leaves in buckets.items():
            if len(leaves) != len(self.parts):
                continue
            n = view._project(path)
            if not (n["name"] or n["id"]) or not n["visible"] or not n["bounds"]:
                continue
            if Counter(view._project(x)["name"] for x in leaves) != expected:
                continue
            # Nested wrappers of the same label set are one candidate. Prefer
            # a named region over a generated wrapper ID. Never choose by order.
            rank = (bool(n["name"]), len(path))
            candidates.append((tuple(leaves), rank, path))
        check(candidates, "no canvas contains exactly the expected labels", "missing")
        check(len({c[0] for c in candidates})==1,
              "several canvases contain those labels, specify the root", "ambiguous")
        for _, _, path in sorted(candidates,key=lambda c:c[1],reverse=True):
            row = view._project(path)
            selector = {"role":row["role"]}
            if row["name"]:
                selector["name"] = row["name"]
            if row["id"]:
                selector["id"] = row["id"]
            if view._find(selector) == (path,):
                return dict(self.observe(view,selector,labels=labels,pins=pins), root=selector)
        raise TaskError("ambiguous", "cannot name a unique canvas anchor")

    def observe(self, view, root, *, labels=None, pins=None):
        """Bind the complete set of exposed labels within one live canvas, without input."""
        root_path = view._one(root, full=True)
        canvas = view._values(root_path)
        check(canvas["visible"] and canvas["bounds"], "canvas not visible", "unavailable")
        if labels is None:
            labels = {"role":"statictext"}
        View._validate(labels)
        check(labels and labels.get("role"), "explicit label role required")
        pins = {} if pins is None else pins
        check(type(pins) is dict and set(pins) <= {p.id for p in self.parts}, "unknown pin")
        wanted = Counter(p.label for p in self.parts)
        by_label = defaultdict(list)
        for path in view._find(labels):
            if len(path) <= len(root_path) or path[:len(root_path)] != root_path:
                continue
            check(not any(_protected(view._nodes[path[:i]]) for i in range(len(path)+1)),
                  "protected graph content", "permission")
            row = view._project(path)
            check(row["visible"] and _inside(row["bounds"], canvas["bounds"]) and row["name"],
                  "label clipped or unavailable", "unavailable")
            by_label[row["name"]].append(path)
        found = Counter({k:len(v) for k,v in by_label.items()})
        if found != wanted:
            raise TaskError("window_changed", "document and canvas labels disagree",
                            missing=sum((wanted-found).values()), extra=sum((found-wanted).values()))
        nodes, used = {}, set()
        for part in self.parts:
            matches = by_label[part.label]
            if len(matches)>1 and part.id not in pins:
                # Auto-disambiguate only when a unique UIA ID proves ownership.
                ids = view._find({"id":part.id})
                if len(ids)==1:
                    owner = ids[0]
                    if len(owner)>len(root_path) and owner[:len(root_path)]==root_path:
                        matches = [p for p in matches if p[:len(owner)]==owner]
            if part.id in pins:
                pin = pins[part.id]
                View._validate(pin)
                check((set(pin)=={"id"} and pin["id"]) or (set(pin)=={"within"}
                      and set(pin["within"])=={"id"} and pin["within"]["id"]), "pin by ID or ancestor ID")
                matches = [p for p in matches if view._match(p, pin)]
            if len(matches) != 1 or matches[0] in used:
                raise TaskError("ambiguous" if matches else "missing", "need distinct stable label bindings",
                                node=part.id, candidates=[{k:view._values(p)[k] for k in ("id","path","bounds")}
                                                          for p in matches[:5]])
            path = matches[0]
            used.add(path)
            nodes[part.id] = dict(label=part.label, group=part.group, is_group=part.is_group,
                                  label_bounds=view._project(path)["bounds"], incoming=[], outgoing=[])
        links = []
        for e in self.edges:
            links.append(dict(source=e.source, target=e.target, output=e.output, input=e.input))
            nodes[e.source]["outgoing"].append(e.target)
            nodes[e.target]["incoming"].append(e.source)
        return dict(nodes=nodes, links=links, topology="document", positions="screen_labels",
                    observation=digest([view.scope, view.sid, view.generation, root_path]),
                    model=digest([[vars(p) for p in self.parts], links]))


def _unresolved(items):
    """Diagnose literal endpoint hints without producing an edge or a direction."""
    groups = Counter(row["name"] for row in items if row["kind"] == "group" and row["name"])
    unresolved = []
    for index, row in enumerate(items):
        if row["kind"] != "switch":
            continue
        hints = {tuple(s.strip() for s in text.split("→"))
                 for text in (row["description"], row["name"]) if text and text.count("→")==1}
        item = dict(item=index, reason="unknown", endpoint_counts=None)
        if len(hints) > 1:
            item["reason"] = "conflicting_hints"
        elif hints:
            counts = [groups[name] for name in hints.pop()]
            item["endpoint_counts"] = counts
            item["reason"] = ("ambiguous" if max(counts)>1 else "missing" if min(counts)==0
                              else "unverified")
        unresolved.append(item)
    return unresolved


def semantic_index(view, root=None, *, source=None, labels=None, pins=None):
    """Read-only. Without a document report exactly the visible roles and ownership."""
    if source is not None:
        graph = source if isinstance(source, Graph) else Graph.parse(source)
        if root is None:
            return graph.discover(view, labels=labels, pins=pins)
        return dict(graph.observe(view, root, labels=labels, pins=pins), root=dict(root))
    check(root and labels is None and pins is None,
          "without a graph, identify the canvas root and inspect exposed content only")
    anchor = view._one(root, full=True)
    region = view._project(anchor)
    check(region["visible"] and region["bounds"], "canvas unavailable", "unavailable")
    roles = {"image":"asset", "graphic":"asset", "textfield":"editor", "textbox":"editor",
             "statictext":"label", "text":"label", "label":"label",
             "group":"group", "region":"group", "grouping":"group", "switch":"switch"}
    items, owners, counts = [], {}, Counter()
    for path in view._paths[view._start[anchor]+1:view._end[anchor]]:
        raw = view._nodes[path]
        kind = roles.get(raw.get("role"))
        if not kind:
            continue
        check(not any(_protected(view._nodes[path[:i]]) for i in range(len(path)+1)),
              "protected canvas content", "permission")
        row = view._project(path)
        if not row["visible"]:
            continue
        if not row["name"] and not row["id"] and kind=="group":
            continue
        inside = _inside(row["bounds"], region["bounds"])
        # A clipped anonymous SVG wrapper can still own fully visible labels.
        # Preserve only its observed ancestry. Never invent a bounding box.
        check(inside or (kind=="group" and not row["name"]),
              "incomplete visible canvas", "unavailable")
        parent = next((owners[path[:i]] for i in range(len(path)-1,len(anchor),-1)
                       if path[:i] in owners), None)
        if kind=="group":
            owners[path] = len(items)
        counts[kind] += 1
        items.append(dict(kind=kind, role=row["role"], name=row["name"], id=row["id"],
                          parent=parent, bounds=row["bounds"] if inside else None, selected=row["selected"]))
        if kind == "switch":
            items[-1]["description"] = row["description"]
    check(items, "no accessible canvas content", "missing")
    return dict(topology="unavailable", positions="screen", items=items, counts=dict(counts),
                unresolved=_unresolved(items), virtualized=view.virtualized,
                observation=digest([view.scope,view.sid,view.generation,anchor]))
