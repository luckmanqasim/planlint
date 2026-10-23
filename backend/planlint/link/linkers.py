"""Deterministic linkers: connect a page's text to the elements, definitions, sheets
and details it is about — each link carrying the evidence that established it (its
LinkMethod), a confidence, and a one-line rationale a reviewer can read.

All linkers are pure functions over one page's artifacts and never link on position
alone when position is ambiguous:
- a tag links to the nearest element of ITS kind within a tag's reach (a door tag
  never lands on the window beside it);
- a marker (keynote, callout) prefers the nearest real element over the room it
  happens to sit in, while a spec code — a finish or fixture of the room — prefers
  the room;
- a leader links only where a drawn line actually joins the text to an element;
- a reference links only to a sheet that exists in this set, never to the page it
  is printed on;
- a general note links only to the types it names.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

from planlint.ingest.schedule import _normalize_mark as normalize_mark
from planlint.ingest.vector_geometry import _box_distance, _contains, _inflate, Primitive
from planlint.link.box_index import BoxIndex
from planlint.link.definitions import DefinitionIndex
from planlint.models import (
    Annotation,
    AnnotationRole as R,
    AssetType,
    BBox,
    Definition,
    Detail,
    Link,
    LinkKind as K,
    LinkMethod as M,
    PhysicalAsset,
)

OPENING_TYPES = frozenset({AssetType.DOOR, AssetType.FIRE_EXIT, AssetType.WINDOW})
SPACE_TYPES = frozenset({AssetType.ROOM, AssetType.CORRIDOR})

TAG_RADIUS_PT = 24.0  # an opening tag sits on or beside its opening (as spatial._resolve_callout)
MARKER_RADIUS_PT = 40.0  # keynote / callout / spec markers (as references._REF_RADIUS_PT)
IDENTITY_RADIUS_PT = 40.0  # an element's own label beside it
_TIE_PT = 0.5  # equally near, to drawing precision
TOPOLOGY_GAP_PT = 10.0  # a door box spans its wall, touching the rooms either side
LEADER_PAD_PT = 3.0  # a leader starts at the text box
LEADER_TARGET_PAD_PT = 6.0  # and ends on (or at the edge of) its element
LEADER_HOPS = 3  # polyline leaders: follow at most this many segments
ARROWHEAD_PT = 10.0  # shorter segments at a leader's end are its arrowhead

CONFIDENCE: dict[M, float] = {
    M.CONTAINMENT: 0.9,
    M.LEADER: 0.9,
    M.PROXIMITY: 0.8,
    M.KEY_MATCH: 0.95,
    M.DIMENSION_LINE: 0.95,
    M.SCOPE: 0.8,
    M.GEOMETRY: 0.85,
    M.REGISTRY: 0.9,
    M.AI: 0.7,
}
MENTION_CONFIDENCE = 0.7

_OPENING_KIND_TYPES = {"door": (AssetType.DOOR, AssetType.FIRE_EXIT), "window": (AssetType.WINDOW,)}
_CONTAINED_ROLES = frozenset({R.ROOM_NAME, R.ROOM_NUMBER, R.AREA, R.LEVEL})
_LEADER_ROLES = frozenset({R.NOTE, R.OTHER, R.CODE_CITATION, R.LEVEL, R.KEYNOTE_TAG, R.SPEC_TAG, R.CALLOUT})
_MENTION_ROLES = frozenset({R.NOTE, R.CODE_CITATION, R.OTHER, R.LEGEND})
_TOKEN = re.compile(r"[A-Z0-9][A-Z0-9.\-]*")


def _label_of(node) -> str:
    if isinstance(node, Annotation):
        return "Annotation"
    if isinstance(node, PhysicalAsset):
        return "PhysicalAsset"
    if isinstance(node, Detail):
        return "Detail"
    return "Definition"


def link(source, target, kind: K, method: M, rationale: str = "",
         confidence: float | None = None) -> Link:
    """A link between two in-memory nodes (Annotation / PhysicalAsset / Definition / Detail)."""
    return Link(
        source_id=source.id, source_label=_label_of(source),
        target_id=target.id, target_label=_label_of(target),
        kind=kind, method=method,
        confidence=CONFIDENCE[method] if confidence is None else confidence,
        rationale=rationale,
    )


def _centre(box: BBox) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _area(box: BBox) -> float:
    return max(box[2] - box[0], 0.0) * max(box[3] - box[1], 0.0)


def _norm(text: str) -> str:
    return " ".join(text.upper().split())


def _smallest(assets: Iterable[PhysicalAsset]) -> PhysicalAsset | None:
    return min(assets, key=lambda a: _area(a.bbox), default=None)


class _Assets:
    """The page's assets, indexed once for the queries every linker makes."""

    def __init__(self, assets: Sequence[PhysicalAsset]):
        self.all = list(assets)
        self.spaces = BoxIndex([(a.bbox, a) for a in assets if a.type in SPACE_TYPES])
        self.elements = BoxIndex([(a.bbox, a) for a in assets if a.type not in SPACE_TYPES])

    def containing_space(self, box: BBox) -> PhysicalAsset | None:
        return _smallest(self.spaces.containing(_centre(box)))

    def nearest_element(self, box: BBox, radius: float, types: frozenset | tuple | None = None):
        for _distance, asset in self.elements.near(box, radius):
            if types is None or asset.type in types:
                return asset
        return None

    def marker_target(self, box: BBox) -> PhysicalAsset | None:
        """What a marker (keynote, callout) beside an element is about: the nearest
        real element, else the space it sits in."""
        return self.nearest_element(box, MARKER_RADIUS_PT) or self.containing_space(box)

    def spec_target(self, box: BBox) -> PhysicalAsset | None:
        """What a finish/fixture code is about: the room it sits in, else the
        nearest element."""
        return self.containing_space(box) or self.nearest_element(box, MARKER_RADIUS_PT)


def link_identity(annotations: Sequence[Annotation], assets: Sequence[PhysicalAsset]) -> list[Link]:
    """An element's own label (on or beside it), and the room name / number / area /
    level printed inside a space."""
    index = _Assets(assets)
    nearby = BoxIndex([(a.bbox, a) for a in assets])
    labelled = {a.id for a in assets if a.label.strip()}
    links: list[Link] = []
    for ann in annotations:
        text = _norm(ann.text)
        named = [
            (distance, asset)
            for distance, asset in nearby.near(ann.bbox, IDENTITY_RADIUS_PT)
            if asset.id in labelled and _norm(asset.label) == text
        ]
        # A label printed inside an element names that element — never a same-named
        # neighbour across the wall; a label beside its element names the nearest one.
        holding = [asset for _d, asset in named if _contains(asset.bbox, _centre(ann.bbox))]
        if holding:
            links += [link(ann, asset, K.ANNOTATES, M.CONTAINMENT, "its own label") for asset in holding]
        elif named:
            nearest = named[0][0]
            links += [
                link(ann, asset, K.ANNOTATES, M.PROXIMITY, "its own label")
                for distance, asset in named if distance <= nearest + _TIE_PT
            ]
        if ann.role in _CONTAINED_ROLES:
            space = index.containing_space(ann.bbox)
            if space is not None:
                links.append(link(ann, space, K.ANNOTATES, M.CONTAINMENT, "printed inside it"))
    return dedupe_links(links)


def _opening_kind(mark: str, index: DefinitionIndex, sheet_id: str) -> tuple[str | None, Definition | None]:
    for kind in ("door", "window"):
        definition = index.get(kind, mark, sheet_id)
        if definition is not None:
            return kind, definition
    if mark.startswith("D"):
        return "door", None
    if mark.startswith("W"):
        return "window", None
    return None, None


def link_tags(
    annotations: Sequence[Annotation],
    assets: Sequence[PhysicalAsset],
    index: DefinitionIndex,
    spec_ids: Mapping[str, str],
) -> list[Link]:
    """Tags → what they mean (their definition) and what they're on (their element)."""
    page = _Assets(assets)
    links: list[Link] = []
    for ann in annotations:
        key = ann.key
        if not key:
            continue
        if ann.role is R.OPENING_TAG:
            kind, row = _opening_kind(key, index, ann.sheet_id)
            if row is not None:
                links.append(link(ann, row, K.KEYED_TO, M.KEY_MATCH, f"tag {key} → {row.title}"))
            types = _OPENING_KIND_TYPES.get(kind or "", tuple(OPENING_TYPES))
            opening = page.nearest_element(ann.bbox, TAG_RADIUS_PT, types)
            if opening is not None:
                links.append(link(ann, opening, K.ANNOTATES, M.PROXIMITY, f"tag {key} beside it"))
                if row is not None:
                    links.append(link(opening, row, K.DEFINED_BY, M.KEY_MATCH, f"tagged {key}"))
        elif ann.role is R.ROOM_NUMBER:
            row = index.get("room", key, ann.sheet_id)
            space = page.containing_space(ann.bbox)
            if row is not None:
                links.append(link(ann, row, K.KEYED_TO, M.KEY_MATCH, f"room {key} → {row.title}"))
            if space is not None:
                links.append(link(ann, space, K.ANNOTATES, M.CONTAINMENT, "printed inside it"))
                if row is not None:
                    links.append(link(space, row, K.DEFINED_BY, M.KEY_MATCH, f"numbered {key}"))
        elif ann.role is R.SPEC_TAG:
            spec_id = spec_ids.get(key)
            if spec_id is not None:
                links.append(
                    Link(source_id=ann.id, source_label="Annotation", target_id=spec_id,
                         target_label="Definition", kind=K.KEYED_TO, method=M.KEY_MATCH,
                         confidence=CONFIDENCE[M.KEY_MATCH], rationale=f"code {key}")
                )
            target = page.spec_target(ann.bbox)
            if target is not None:
                links.append(link(ann, target, K.ANNOTATES, M.PROXIMITY, f"code {key} on it"))
        elif ann.role is R.KEYNOTE_TAG:
            keynote = index.get("keynote", key, ann.sheet_id)
            target = page.marker_target(ann.bbox)
            if keynote is not None:
                links.append(link(ann, keynote, K.KEYED_TO, M.KEY_MATCH, f"keynote {key}"))
            if target is not None:
                links.append(link(ann, target, K.ANNOTATES, M.PROXIMITY, f"keynote {key} beside it"))
                if keynote is not None:
                    links.append(
                        link(keynote, target, K.APPLIES_TO, M.PROXIMITY, f"keynote {key} is tagged on it")
                    )
    return dedupe_links(links)


def _segment_box(p: Primitive) -> BBox:
    return (min(p.p0[0], p.p1[0]), min(p.p0[1], p.p1[1]), max(p.p0[0], p.p1[0]), max(p.p0[1], p.p1[1]))


def leader_tips(
    annotations: Sequence[Annotation], primitives: Sequence[Primitive]
) -> dict[str, list[tuple[float, float]]]:
    """Where each annotation's drawn leaders end: a segment that leaves the text box
    (an underline stays inside it), followed through at most LEADER_HOPS connected
    segments, stopping at a branch or an arrowhead."""
    segments = [p for p in primitives if not p.is_curve and p.length >= 2.0]
    by_box = BoxIndex([(_segment_box(p), i) for i, p in enumerate(segments)])
    ends = BoxIndex(
        [((x - 1.0, y - 1.0, x + 1.0, y + 1.0), (i, end))
         for i, p in enumerate(segments) for end, (x, y) in enumerate((p.p0, p.p1))]
    )

    def walk(start: int, end: int) -> tuple[float, float]:
        current = start
        point = segments[current].p1 if end == 0 else segments[current].p0
        for _hop in range(LEADER_HOPS - 1):
            nxt = [
                (j, e) for _d, (j, e) in ends.near((point[0], point[1], point[0], point[1]), 0.0)
                if j != current
            ]
            if len(nxt) != 1 or segments[nxt[0][0]].length < ARROWHEAD_PT:
                break  # a branch, an arrowhead, or the end of the line
            current, e = nxt[0]
            point = segments[current].p1 if e == 0 else segments[current].p0
        return point

    tips: dict[str, list[tuple[float, float]]] = {}
    for ann in annotations:
        start_box = _inflate(ann.bbox, LEADER_PAD_PT)
        for _d, i in by_box.near(start_box, 0.0):
            p = segments[i]
            for end, point in enumerate((p.p0, p.p1)):
                other = p.p1 if end == 0 else p.p0
                if not _contains(start_box, point) or _contains(start_box, other):
                    continue  # not leaving the text
                tip = walk(i, end)
                if not _contains(_inflate(ann.bbox, LEADER_TARGET_PAD_PT), tip):
                    tips.setdefault(ann.id, []).append(tip)
    return tips


def link_leaders(
    annotations: Sequence[Annotation],
    primitives: Sequence[Primitive],
    assets: Sequence[PhysicalAsset],
) -> list[Link]:
    """A note joined to an element by a drawn leader line (`leader_tips`) ending on
    the element. Dimension text is excluded — the line through it is its dimension
    line, not a leader."""
    eligible = {a.id: a for a in annotations if a.role in _LEADER_ROLES}
    targets = BoxIndex([(_inflate(a.bbox, LEADER_TARGET_PAD_PT), a) for a in assets])
    links: list[Link] = []
    for ann_id, tips in leader_tips(list(eligible.values()), primitives).items():
        found: dict[str, PhysicalAsset] = {}
        for tip in tips:
            target = _smallest(targets.containing(tip))
            if target is not None:
                found[target.id] = target
        ann = eligible[ann_id]
        links += [link(ann, t, K.ANNOTATES, M.LEADER, "a leader line points to it") for t in found.values()]
    return links


def view_keys(ann: Annotation) -> list[str]:
    """The views an annotation points at ('3/A4.0') — a callout's own key when it
    predates the parsed list."""
    if ann.callouts:
        return list(ann.callouts)
    return [ann.key] if ann.role is R.CALLOUT and ann.key and "/" in ann.key else []


def link_references(
    annotations: Sequence[Annotation],
    assets: Sequence[PhysicalAsset],
    sheet_ids_by_number: Mapping[str, str],
    views_by_key: Mapping[str, str] | None = None,
) -> list[Link]:
    """Callouts and notes → the view they name ('3/A4.0' → view 3 on A4.0, on any sheet,
    this one included), or the sheet they name when that view isn't known; a callout
    also annotates the element it's drawn on. Other sheet mentions → that sheet (only a
    sheet in this set, never the text's own page)."""
    views = views_by_key or {}
    page = _Assets(assets)
    links: list[Link] = []

    def to_sheet(ann: Annotation, sheet_number: str, rationale: str) -> Link | None:
        target = sheet_ids_by_number.get(sheet_number)
        if target is None or target == ann.sheet_id:
            return None
        return Link(source_id=ann.id, source_label="Annotation", target_id=target,
                    target_label="Sheet", kind=K.REFERS_TO, method=M.REGISTRY,
                    confidence=CONFIDENCE[M.REGISTRY], rationale=rationale)

    for ann in annotations:
        keys = view_keys(ann)
        word = "callout" if ann.role is R.CALLOUT else "points at"
        named: set[str] = set()  # sheets reached through a view or a view key
        for key in keys:
            sheet_number = key.split("/", 1)[1]
            if key in views:
                links.append(Link(source_id=ann.id, source_label="Annotation", target_id=views[key],
                                  target_label="Detail", kind=K.REFERS_TO, method=M.REGISTRY,
                                  confidence=CONFIDENCE[M.REGISTRY], rationale=f"{word} {key}"))
                named.add(sheet_number)
            elif (sheet_link := to_sheet(ann, sheet_number, f"{word} {key}")) is not None:
                links.append(sheet_link)
                named.add(sheet_number)
        if ann.role is R.CALLOUT and named:
            target = page.marker_target(ann.bbox)
            if target is not None:
                links.append(link(ann, target, K.ANNOTATES, M.PROXIMITY, f"callout {ann.key} on it"))
        for sheet_number in ann.refs:
            if sheet_number in named:
                continue
            mention = to_sheet(ann, sheet_number, f"mentions {sheet_number}")
            if mention is not None:
                links.append(mention)
    return dedupe_links(links)


def link_mentions(
    annotations: Sequence[Annotation],
    assets: Sequence[PhysicalAsset],
    index: DefinitionIndex,
) -> list[Link]:
    """Notes that name an element or a schedule mark outright ("HARDWARE AT D1") —
    whole tokens only, so D10 never matches D1."""
    labels = [(_norm(a.label), a) for a in assets if len(_norm(a.label)) >= 2]
    marks = {kind: index.keys(kind) for kind in ("door", "window")}
    links: list[Link] = []
    for ann in annotations:
        if ann.role not in _MENTION_ROLES:
            continue
        upper = _norm(ann.text)
        tokens = {normalize_mark(t) for t in _TOKEN.findall(upper)}
        for label, asset in labels:
            if upper == label:
                continue  # the element's own label is identity, not a mention
            if " " in label:
                hit = re.search(rf"(?<![A-Z0-9]){re.escape(label)}(?![A-Z0-9])", upper) is not None
            else:
                hit = normalize_mark(label) in tokens
            if hit:
                links.append(link(ann, asset, K.MENTIONS, M.KEY_MATCH, f"names {asset.label}",
                                  confidence=MENTION_CONFIDENCE))
        for kind, keys in marks.items():
            for mark in sorted(tokens & keys):
                row = index.get(kind, mark)
                if row is not None:
                    links.append(link(ann, row, K.MENTIONS, M.KEY_MATCH, f"names {mark}",
                                      confidence=MENTION_CONFIDENCE))
    return dedupe_links(links)


def link_general_notes(definitions: Iterable[Definition], assets: Sequence[PhysicalAsset]) -> list[Link]:
    """A general note → every element of the types it explicitly governs."""
    links: list[Link] = []
    for note in definitions:
        if note.kind != "general_note" or not note.applies_to:
            continue
        scope = set(note.applies_to)
        links += [
            link(note, asset, K.APPLIES_TO, M.SCOPE, f"{note.title} governs it")
            for asset in assets
            if asset.type in scope
        ]
    return links


def link_topology(assets: Sequence[PhysicalAsset]) -> list[Link]:
    """How elements relate in plan: an opening CONNECTS the (at most two) spaces its
    box touches; any other element sits WITHIN the smallest space containing it."""
    spaces = BoxIndex([(a.bbox, a) for a in assets if a.type in SPACE_TYPES])
    links: list[Link] = []
    for asset in assets:
        if asset.type in OPENING_TYPES:
            for _distance, space in spaces.near(asset.bbox, TOPOLOGY_GAP_PT)[:2]:
                links.append(link(asset, space, K.CONNECTS, M.GEOMETRY, "opens into it"))
        elif asset.type not in SPACE_TYPES:
            space = _smallest(spaces.containing(_centre(asset.bbox)))
            if space is not None:
                links.append(link(asset, space, K.WITHIN, M.GEOMETRY, "inside it"))
    return links


def link_details(annotations: Sequence[Annotation], details_by_key: Mapping[str, str]) -> list[Link]:
    """References → the specific view they name, for views found after the page was
    linked (the resolver's vision-located ones); `details_by_key` maps 'N/SHEET' to the
    Detail id."""
    return [
        Link(source_id=ann.id, source_label="Annotation", target_id=details_by_key[key],
             target_label="Detail", kind=K.REFERS_TO, method=M.REGISTRY,
             confidence=CONFIDENCE[M.REGISTRY],
             rationale=f"{'callout' if ann.role is R.CALLOUT else 'points at'} {key}")
        for ann in annotations
        for key in view_keys(ann)
        if key in details_by_key
    ]


def link_within(annotations: Sequence[Annotation], views: Sequence[Detail]) -> list[Link]:
    """Everything printed inside a view → that view (its notes, dimensions, tags, its
    own title bar): the smallest view holding the text's centre, when views nest."""
    links: list[Link] = []
    for ann in annotations:
        cx, cy = _centre(ann.bbox)
        holding = [v for v in views if v.bbox[0] <= cx <= v.bbox[2] and v.bbox[1] <= cy <= v.bbox[3]]
        if holding:
            view = min(holding, key=lambda v: (v.bbox[2] - v.bbox[0]) * (v.bbox[3] - v.bbox[1]))
            links.append(link(ann, view, K.WITHIN, M.CONTAINMENT, f"printed in view {view.number}/{view.sheet_number}"))
    return links


def dedupe_links(links: Iterable[Link]) -> list[Link]:
    """One link per (source, target, kind) — the most confident — in first-seen order."""
    best: dict[tuple[str, str, K], Link] = {}
    for lk in links:
        key = (lk.source_id, lk.target_id, lk.kind)
        if key not in best or lk.confidence > best[key].confidence:
            best[key] = lk
    return list(best.values())
