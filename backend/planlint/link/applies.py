"""What a view applies to: the plan elements each reference marks, and the finer views
those views call out in turn.

A callout names *which* view; where it is drawn says *what for*. On a plan:
- a section is the same bubble drawn at both ends of its cut line → every element the
  line crosses;
- an exterior elevation's marker stands outside the building facing one face → the
  openings in that face and what stands in front of it; an interior elevation's marker
  → the room it stands in;
- an enlarged-plan or detail bubble on a dashed outline → what the outline encloses
  (`dashed_outlines` rebuilds those outlines: CAD exports draw a dashed line as separate
  short strokes, so there is no dash style to read);
- any other reference — a lone bubble, a 'SEE 3/A1.7' note — → the element its leader
  ends on or it names, else the one it is written in, else the nearest one.
Each binding is a depth-0 `ViewHop` naming how it was made and the text it came from.
`follow_views` then walks into the views those views call out — finer, partial views only
(a detail of the stair plan, the chimney's section), never back up to a coarser view or
across to a sheet-filling drawing that every element would share. From a view many
elements share (a section, an elevation, an outline) the walk reaches an element only in
a view whose title names it ('EXTERIOR DOOR HEAD & SILL' for a door, 'KITCHEN ELEVATION'
for the kitchen): the eave detail a section calls out is part of the section, not of
every door the section cuts. A title that names a kind of element and a kind of space
('PORCH STAIR SECTION') fits only the elements in or beside such a space, and a view
another element's own reference names is that element's, unless it is typical.
A view no reference names at all is a typical detail: `typical_hops` applies it to every
element its title fits ('WINDOW DETAIL @ HEAD & SILL' → every window; 'EXTERIOR DOOR
DETAIL @ JAMB' → every door in a face of the building), as a general note applies to
every element of its scope.

Pure geometry over what the page already holds: no model calls, nothing guessed. A hop is
context and provenance; a measurement still has to be read and grounded inside the view
(`ingest/resolver.py`), and only the checker decides compliance.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations

from planlint.ingest.vector_geometry import Primitive, _box_distance, parse_scale
from planlint.link.linkers import (
    CONFIDENCE,
    MARKER_RADIUS_PT,
    OPENING_TYPES,
    SPACE_TYPES,
    _area,
    _Assets,
    _centre,
    _smallest,
    view_keys,
)
from planlint.models import (
    Annotation,
    AnnotationRole as R,
    AssetType,
    BBox,
    Detail,
    Link,
    LinkKind as K,
    LinkMethod as M,
    PhysicalAsset,
)

MAX_VIEW_DEPTH = 3  # hops from the plan into ever finer views
_ALIGN_PT = 6.0  # a section's two bubbles sit on its cut line's axis
_WALL_SLACK_PT = 6.0  # a room box may overrun its exterior wall this much
_INSIDE_FRAC = 0.6  # an element this much inside an outline is in it
_FACE_BAND = 0.25  # an opening in a face sits in the building's outer quarter on that side
_OUTDOOR = re.compile(r"\b(PORCH|DECK|PATIO|TERRACE|BALCONY|VERANDAH?|STOOP|YARD|DRIVE(?:WAY)?)\b")
# A dashed line, as CAD exports draw it: short strokes at a steady pitch along one line.
_DASH_PT = (2.0, 20.0)
_GAP_PT = (1.0, 10.0)
_MIN_DASHES = 5
_SAME_LINE_PT = 0.5
_CORNER_PT = 25.0  # rounded or open corners: an outline's edges stop short of each other
# How a reference that only points says what it's about, strongest first.
_POINTING = {M.LEADER: "its leader ends on it", M.KEY_MATCH: "it names it"}
# What a view's title calls an element: its kind's words, or its room's whole name.
_KIND_WORDS = {
    AssetType.DOOR: frozenset({"DOOR", "DOORS"}),
    AssetType.FIRE_EXIT: frozenset({"DOOR", "DOORS", "EXIT"}),
    AssetType.WINDOW: frozenset({"WINDOW", "WINDOWS"}),
    AssetType.STAIR: frozenset({"STAIR", "STAIRS", "STAIRCASE", "STAIRWAY", "WINDER"}),
    AssetType.RAMP: frozenset({"RAMP", "RAMPS"}),
}
_NAME_ALIASES = {"WC": ("WC", "WATER CLOSET", "TOILET"), "BATH": ("BATH", "BATHROOM"),
                 "BATHROOM": ("BATHROOM", "BATH")}
_UNNAMING = frozenset({"ROOM", "AREA", "SPACE"})  # 'LIVING ROOM' is named by LIVING
_WORD = re.compile(r"[A-Z0-9]+")
_TYPICAL = re.compile(r"\bTYP(?:ICAL)?\b")  # drawn once for every like condition
_TOUCH_PT = 12.0  # an element this near a space stands in or beside it…
_SHARED_EDGE = 0.3  # …along this much of the shorter side


@dataclass(frozen=True)
class ViewHop:
    """One element reaching one view (`key`, 'N/SHEET') `depth` hops from the plan:
    `method` and `rationale` say how, `via` is the annotation the binding came from and
    `parent` the view this one was reached through (None at depth 0)."""

    asset_id: str
    key: str
    depth: int
    method: str
    rationale: str
    via: str | None = None
    parent: str | None = None


@dataclass(frozen=True)
class _Cut:
    vertical: bool
    at: float  # the cut line's x (vertical) or y
    lo: float
    hi: float
    ends: tuple[str, str]  # the bubbles at its ends


def bind_page(
    annotations: Sequence[Annotation],
    assets: Sequence[PhysicalAsset],
    links: Sequence[Link],
    outlines: Sequence[BBox],
    views: Mapping[str, Detail],
) -> list[ViewHop]:
    """Every reference on one plan sheet bound to the elements it marks (depth 0).
    `links` supplies the leaders and names the rules already traced; `views` the kind of
    each view a reference names (an unknown view binds as a plain reference)."""
    if not assets:
        return []
    page = _Assets(assets)
    indoor = [a for a in assets if a.type in SPACE_TYPES and not _OUTDOOR.search(a.label.upper())]
    pointed = _pointed(annotations, links)
    hops: list[ViewHop] = []
    bubbles: dict[str, list[Annotation]] = defaultdict(list)
    for ann in annotations:
        for key in view_keys(ann):
            if ann.role is R.CALLOUT:
                bubbles[key].append(ann)
            else:
                hops += _plain(ann, key, page, pointed)
    for key, marks in bubbles.items():
        kind = views[key].kind if key in views else None
        if kind in ("section", None) and (cut := _cut(marks)) is not None:
            hops += _crossed(key, cut, assets)
            marks = [m for m in marks if m.id not in cut.ends]
        for mark in marks:
            hops += (
                (_faced(mark, key, assets, indoor) if kind == "elevation" else [])
                or (_enclosed(mark, key, outlines, assets) if kind not in ("section", "elevation") else [])
                or _plain(mark, key, page, pointed)
            )
    return _dedupe(hops, by_via=True)


def bind_by_ai(annotations: Sequence[Annotation], links: Sequence[Link], bound: set[str]) -> list[ViewHop]:
    """References no rule could place (`bound` holds the ones that were), bound where the
    AI linker's grounded proposal put them — context only, never a harvest seed."""
    targets: dict[str, list[str]] = defaultdict(list)
    for lk in links:
        if lk.method is M.AI and lk.target_label == "PhysicalAsset" and lk.kind in (K.ANNOTATES, K.MENTIONS):
            targets[lk.source_id].append(lk.target_id)
    return _dedupe(
        ViewHop(asset_id, key, 0, M.AI, f"the AI linker tied '{_short(ann.text)}' to it", ann.id)
        for ann in annotations
        if ann.id not in bound
        for key in view_keys(ann)
        for asset_id in targets.get(ann.id, ())
    )


def follow_views(
    start: Iterable[ViewHop],
    views: Mapping[str, Detail],
    calls: Mapping[str, Sequence[str]],
    names: Callable[[str, Detail], bool] | None = None,
    max_depth: int = MAX_VIEW_DEPTH,
) -> list[ViewHop]:
    """`start` and, breadth first, every view each reached view calls out (`calls`: view
    key → the keys printed inside it) that draws part of it (`draws_part_of`). From a
    binding by geometry — one view shared by every element it spans — a called-out view
    reaches the element only where `names(asset id, view)` says its title names it; the
    walk still passes through the views between (a door's head detail, called out from
    the porch-roof detail the section calls out)."""
    per_sheet = Counter(v.sheet_number for v in views.values())
    out: list[ViewHop] = []
    seen: set[tuple[str, str]] = set()  # reached
    walked: set[tuple[str, str]] = set()  # expanded
    claimed: dict[str, set[str]] = defaultdict(set)  # view key → elements their own references reach it from

    def titled_for(asset_id: str, child: Detail) -> bool:
        others = claimed.get(f"{child.number}/{child.sheet_number}", set()) - {asset_id}
        fits = names is not None and names(asset_id, child)
        return fits and (not others or bool(_TYPICAL.search(child.title.upper())))

    def walk(roots: Iterable[ViewHop]) -> None:
        queue = deque((hop, (hop.key,), True) for hop in roots)
        while queue:
            hop, path, reaches = queue.popleft()
            pair = (hop.asset_id, hop.key)
            if reaches and pair not in seen:
                seen.add(pair)
                out.append(hop)
            parent = views.get(hop.key)
            if pair in walked or parent is None or hop.depth >= max_depth:
                continue
            walked.add(pair)
            shared = hop.method in (M.GEOMETRY, M.SCOPE)  # one view, many elements
            for key in calls.get(hop.key, ()):
                child = views.get(key)
                if child is None or key in path or not draws_part_of(parent, child, per_sheet):
                    continue
                if shared:
                    named = titled_for(hop.asset_id, child)
                    rationale = f"{' → '.join(path + (key,))}, titled '{_short(child.title)}'"
                else:
                    named, rationale = True, f"{hop.key} calls out {key}"
                queue.append((ViewHop(hop.asset_id, key, hop.depth + 1, hop.method, rationale, hop.via,
                                      parent=_shown(path, seen, hop.asset_id)),
                              path + (key,), named))

    roots = sorted(start, key=lambda h: h.depth)
    walk(h for h in roots if h.method not in (M.GEOMETRY, M.SCOPE))  # what each element's own references reach
    for hop in out:
        claimed[hop.key].add(hop.asset_id)
    walk(h for h in roots if h.method in (M.GEOMETRY, M.SCOPE))
    return out


def title_namer(pages: Iterable[Sequence[PhysicalAsset]]) -> Callable[[str, Detail], bool]:
    """`names` for `follow_views` over each plan's elements: whether a view's title names
    the element (`title_names`) — where it says EXTERIOR or INTERIOR, an opening in (or
    not in) a face of the building; and where it names a kind of space as well ('PORCH
    STAIR SECTION'), an element in or beside such a space on its own plan."""
    by_id: dict[str, PhysicalAsset] = {}
    beside: dict[str, set[str]] = {}
    exterior: set[str] = set()
    heads: set[str] = set()  # what the plans' spaces are: PORCH, KITCHEN, BEDROOM…
    for assets in pages:
        assets = list(assets)
        spaces = [(a, _head(a.label)) for a in assets if a.type in SPACE_TYPES]
        heads |= {head for _, head in spaces if head}
        exterior |= exterior_openings(assets)
        for a in assets:
            by_id[a.id] = a
            beside[a.id] = {head for space, head in spaces
                            if head and space.id != a.id and _beside(a.bbox, space.bbox)}

    def names(asset_id: str, view: Detail) -> bool:
        asset = by_id.get(asset_id)
        if asset is None or not title_names(asset, view.title):
            return False
        if asset.type in SPACE_TYPES:
            return True
        words = set(_WORD.findall(view.title.upper()))
        if asset.type in OPENING_TYPES and ("EXTERIOR" in words or "INTERIOR" in words) \
                and (asset_id in exterior) != ("EXTERIOR" in words):
            return False
        spaces_named = words & heads - _KIND_WORDS.get(asset.type, frozenset())
        return not spaces_named or bool(spaces_named & beside[asset_id])

    return names


def _beside(box: BBox, space: BBox) -> bool:
    """Whether an element stands in or beside a space: near it along a shared stretch of
    edge — a corner meeting through a wall is not beside."""
    if _box_distance(box, space) > _TOUCH_PT:
        return False
    along_x = min(box[2], space[2]) - max(box[0], space[0])
    along_y = min(box[3], space[3]) - max(box[1], space[1])
    return (along_x >= _SHARED_EDGE * min(box[2] - box[0], space[2] - space[0])
            or along_y >= _SHARED_EDGE * min(box[3] - box[1], space[3] - space[1]))


def _head(label: str) -> str | None:
    """What a space is, by the last word of its name: 'FRONT PORCH' is a PORCH."""
    words = [w for w in _WORD.findall(label.upper()) if w not in _UNNAMING]
    return words[-1] if words else None


def title_names(asset: PhysicalAsset | None, title: str) -> bool:
    """Whether a view's title names an element: by its kind ('DOOR HEAD & SILL' names
    a door, 'WINDER STAIRS' a stair) or, for a room, by its whole name ('KITCHEN
    ELEVATION' names the kitchen; 'BACK PORCH' never names the front porch)."""
    if asset is None:
        return False
    upper = " ".join(title.upper().split())
    words = set(_WORD.findall(upper))
    if words & _KIND_WORDS.get(asset.type, frozenset()):
        return True
    if asset.type not in SPACE_TYPES:
        return False
    name = [w for w in _WORD.findall(asset.label.upper()) if w not in _UNNAMING]
    if len(name) == 1:
        return any(re.search(rf"\b{re.escape(alias)}\b", upper) for alias in _NAME_ALIASES.get(name[0], name))
    return bool(name) and all(w in words for w in name)


def draws_part_of(parent: Detail, child: Detail, views_per_sheet: Mapping[str, int]) -> bool:
    """Whether a view that `parent` calls out draws part of what it shows: a finer scale
    does; a coarser one is the drawing it came from; at the same (or an unprinted)
    scale it must share its sheet with other views — the only view on a sheet is a
    whole-building plan, section or elevation, not a part of this one."""
    a, b = parse_scale(parent.scale), parse_scale(child.scale)
    if a is not None and b is not None:
        if b > a * (1 + 1e-6):
            return False
        if b < a * (1 - 1e-6):
            return True
    return views_per_sheet.get(child.sheet_number, 0) > 1


def view_calls(annotations: Sequence[Annotation], views: Sequence[Detail]) -> dict[str, list[str]]:
    """What each view on a sheet calls out: the references printed inside it (inside the
    smallest view holding them, when views nest)."""
    calls: dict[str, list[str]] = defaultdict(list)
    for ann in annotations:
        keys = view_keys(ann)
        cx, cy = _centre(ann.bbox)
        holding = [v for v in views if v.bbox[0] <= cx <= v.bbox[2] and v.bbox[1] <= cy <= v.bbox[3]]
        if not keys or not holding:
            continue
        home = min(holding, key=lambda v: _area(v.bbox))
        own = f"{home.number}/{home.sheet_number}"
        for key in keys:
            if key != own and key not in calls[own]:
                calls[own].append(key)
    return dict(calls)


def applies_links(hops: Iterable[ViewHop]) -> list[Link]:
    """Each depth-0 binding as a link from the reference to the element it applies to
    (AI bindings already carry the AI linker's own link)."""
    return [
        Link(source_id=h.via, source_label="Annotation", target_id=h.asset_id, target_label="PhysicalAsset",
             kind=K.APPLIES_TO, method=M(h.method), confidence=CONFIDENCE[M(h.method)], rationale=h.rationale)
        for h in hops
        if h.depth == 0 and h.via and h.method != M.AI
    ]


# ------------------------------------------------------------------- the rules


def _cut(marks: Sequence[Annotation]) -> _Cut | None:
    """A section's cut line: the farthest pair of its bubbles on one axis."""
    best: _Cut | None = None
    for a, b in combinations(marks, 2):
        (ax, ay), (bx, by) = _centre(a.bbox), _centre(b.bbox)
        if abs(ax - bx) <= _ALIGN_PT < abs(ay - by):
            cut = _Cut(True, (ax + bx) / 2, min(ay, by), max(ay, by), (a.id, b.id))
        elif abs(ay - by) <= _ALIGN_PT < abs(ax - bx):
            cut = _Cut(False, (ay + by) / 2, min(ax, bx), max(ax, bx), (a.id, b.id))
        else:
            continue
        if best is None or cut.hi - cut.lo > best.hi - best.lo:
            best = cut
    return best


def _crossed(key: str, cut: _Cut, assets: Sequence[PhysicalAsset]) -> list[ViewHop]:
    hops = []
    for a in assets:
        x0, y0, x1, y1 = a.bbox
        (c0, c1), (l0, l1) = ((x0, x1), (y0, y1)) if cut.vertical else ((y0, y1), (x0, x1))
        if c0 <= cut.at <= c1 and l1 >= cut.lo and l0 <= cut.hi:
            hops += [ViewHop(a.id, key, 0, M.GEOMETRY, f"section {key} cuts through it", end) for end in cut.ends]
    return hops


def _faced(mark: Annotation, key: str, assets: Sequence[PhysicalAsset],
           indoor: Sequence[PhysicalAsset]) -> list[ViewHop]:
    """An elevation marker inside a room is that room's interior elevation; outside the
    building it looks at the face toward it: the openings in that face (nothing indoors
    beyond them on the marker's side) and what stands between the face and the marker."""
    if not indoor:
        return []
    cx, cy = _centre(mark.bbox)
    home = _smallest(a for a in indoor if a.bbox[0] <= cx <= a.bbox[2] and a.bbox[1] <= cy <= a.bbox[3])
    if home is not None:
        return [ViewHop(home.id, key, 0, M.CONTAINMENT, f"interior elevation {key} is marked in it", mark.id)]
    ex0, ey0, ex1, ey1 = envelope = _envelope(indoor)
    out_x = ex0 - cx if cx < ex0 else cx - ex1 if cx > ex1 else 0.0
    out_y = ey0 - cy if cy < ey0 else cy - ey1 if cy > ey1 else 0.0
    if out_x <= 0 and out_y <= 0:
        return []  # in a notch of the building: no one face to look at
    vertical = out_y >= out_x  # the marker is above or below the building: it looks along y
    toward = (1 if cy > ey1 else -1) if vertical else (1 if cx > ex1 else -1)

    def in_face(a: PhysicalAsset) -> bool:
        return _in_face(a, vertical, toward, envelope, indoor)

    def before_face(a: PhysicalAsset) -> bool:
        ax, ay = _centre(a.bbox)
        if vertical:
            beyond = ey1 < ay < cy if toward > 0 else cy < ay < ey0
            return beyond and a.bbox[2] >= ex0 and a.bbox[0] <= ex1
        beyond = ex1 < ax < cx if toward > 0 else cx < ax < ex0
        return beyond and a.bbox[3] >= ey0 and a.bbox[1] <= ey1

    hops = []
    for a in assets:
        if a.type in OPENING_TYPES and in_face(a):
            hops.append(ViewHop(a.id, key, 0, M.GEOMETRY, f"in the face elevation {key} looks at", mark.id))
        elif a.type not in OPENING_TYPES and a not in indoor and before_face(a):
            hops.append(ViewHop(a.id, key, 0, M.GEOMETRY, f"before the face elevation {key} looks at", mark.id))
    return hops


def _envelope(indoor: Sequence[PhysicalAsset]) -> BBox:
    return (min(a.bbox[0] for a in indoor), min(a.bbox[1] for a in indoor),
            max(a.bbox[2] for a in indoor), max(a.bbox[3] for a in indoor))


def _in_face(a: PhysicalAsset, vertical: bool, toward: int, envelope: BBox,
             indoor: Sequence[PhysicalAsset]) -> bool:
    """Whether an opening sits in the building's face on one side (`vertical`: the
    face across y, `toward` +1 the larger side): in a wall parallel to that face, in the
    building's outer band on that side, with no room beyond it."""
    ex0, ey0, ex1, ey1 = envelope
    x0, y0, x1, y1 = a.bbox
    if (x1 - x0 < y1 - y0) if vertical else (y1 - y0 < x1 - x0):
        return False  # in a wall at right angles to the face
    ox, oy = _centre(a.bbox)
    band_y, band_x = _FACE_BAND * (ey1 - ey0), _FACE_BAND * (ex1 - ex0)
    if vertical and ((oy < ey1 - band_y) if toward > 0 else (oy > ey0 + band_y)):
        return False  # deep in the building, or in the face across from it
    if not vertical and ((ox < ex1 - band_x) if toward > 0 else (ox > ex0 + band_x)):
        return False
    for s in indoor:
        sx0, sy0, sx1, sy1 = s.bbox
        if vertical and sx0 <= ox <= sx1:
            if (sy1 > y1 + _WALL_SLACK_PT) if toward > 0 else (sy0 < y0 - _WALL_SLACK_PT):
                return False  # a room lies beyond it: an interior wall
        if not vertical and sy0 <= oy <= sy1:
            if (sx1 > x1 + _WALL_SLACK_PT) if toward > 0 else (sx0 < x0 - _WALL_SLACK_PT):
                return False
    return True


def exterior_openings(assets: Sequence[PhysicalAsset]) -> set[str]:
    """The openings in a face of the building — its exterior doors and windows."""
    indoor = [a for a in assets if a.type in SPACE_TYPES and not _OUTDOOR.search(a.label.upper())]
    if not indoor:
        return set()
    envelope = _envelope(indoor)
    return {
        a.id for a in assets
        if a.type in OPENING_TYPES and any(_in_face(a, vertical, toward, envelope, indoor)
                                           for vertical in (True, False) for toward in (1, -1))
    }


def typical_hops(
    views: Mapping[str, Detail],
    referenced: set[str],
    pages: Iterable[Sequence[PhysicalAsset]],
    names: Callable[[str, Detail], bool],
) -> list[ViewHop]:
    """Each view no reference names (`referenced`: the keys some reference names) applied
    to every element its title fits (`names`) on each plan: a typical detail is drawn
    for every element like it. 'EXTERIOR' / 'INTERIOR' in the title keeps it to the
    openings in (or not in) a face of the building (`title_namer`)."""
    hops: list[ViewHop] = []
    plans = [list(assets) for assets in pages]
    for key, view in views.items():
        if key in referenced:
            continue
        words = set(_WORD.findall(view.title.upper()))
        side = "exterior" if "EXTERIOR" in words else "interior" if "INTERIOR" in words else ""
        for assets in plans:
            for a in assets:
                if not names(a.id, view):
                    continue
                what = a.type.value.replace("_", " ") if a.type not in SPACE_TYPES else (a.label.lower() or "room")
                every = f"{side} {what}" if side else what
                hops.append(ViewHop(a.id, key, 0, M.SCOPE, f"typical: '{_short(view.title)}' is drawn for every {every}"))
    return hops


def _enclosed(mark: Annotation, key: str, outlines: Sequence[BBox],
              assets: Sequence[PhysicalAsset]) -> list[ViewHop]:
    """A bubble on a dashed outline: what the nearest outline within a marker's reach
    encloses."""
    near = [(gap, o) for o in outlines if (gap := _gap_to_outline(mark.bbox, o)) <= MARKER_RADIUS_PT]
    if not near:
        return []
    outline = min(near, key=lambda pair: (pair[0], _area(pair[1])))[1]
    return [ViewHop(a.id, key, 0, M.GEOMETRY, f"inside the outline callout {key} marks", mark.id)
            for a in assets if _share_inside(a.bbox, outline) >= _INSIDE_FRAC]


def _plain(ann: Annotation, key: str, page: _Assets,
           pointed: Mapping[str, tuple[M, list[str]]]) -> list[ViewHop]:
    """A reference with no geometry of its own: what its leader ends on or it names;
    else a bubble's element (`marker_target`) or the element a note is written in; else
    the element printed nearest it."""
    if ann.id in pointed:
        method, targets = pointed[ann.id]
        return [ViewHop(t, key, 0, method, _POINTING[method], ann.id) for t in targets]
    centre = _centre(ann.bbox)
    if ann.role is R.CALLOUT:
        target = page.marker_target(ann.bbox)
        on, beside = f"callout {key} is drawn on it", f"callout {key} is drawn beside it"
    else:
        target = _smallest(page.spaces.containing(centre) + page.elements.containing(centre))
        if target is None:
            near = page.elements.near(ann.bbox, MARKER_RADIUS_PT) + page.spaces.near(ann.bbox, MARKER_RADIUS_PT)
            target = min(near, key=lambda pair: pair[0])[1] if near else None
        on, beside = f"'{_short(ann.text)}' is written in it", f"'{_short(ann.text)}' is printed beside it"
    if target is None:
        return []
    x0, y0, x1, y1 = target.bbox
    if x0 <= centre[0] <= x1 and y0 <= centre[1] <= y1:
        return [ViewHop(target.id, key, 0, M.CONTAINMENT, on, ann.id)]
    return [ViewHop(target.id, key, 0, M.PROXIMITY, beside, ann.id)]


def _pointed(annotations: Sequence[Annotation], links: Sequence[Link]) -> dict[str, tuple[M, list[str]]]:
    """Each annotation's elements by the strongest pointing the rules traced: a drawn
    leader, else the element's own name or mark in its text."""
    ids = {a.id for a in annotations}
    found: dict[str, dict[M, list[str]]] = defaultdict(lambda: defaultdict(list))
    for lk in links:
        if lk.source_id in ids and lk.target_label == "PhysicalAsset" and lk.method in _POINTING \
                and lk.kind in (K.ANNOTATES, K.MENTIONS) and lk.target_id not in found[lk.source_id][lk.method]:
            found[lk.source_id][lk.method].append(lk.target_id)
    return {
        ann_id: next((m, by[m]) for m in _POINTING if by.get(m))
        for ann_id, by in found.items()
        if any(by.values())
    }


# ---------------------------------------------------------------- dashed outlines


def dashed_outlines(primitives: Sequence[Primitive]) -> list[BBox]:
    """Closed dashed outlines on a sheet, as boxes: dashes chained into dashed lines, the
    lines with a loose end pruned away (a hidden line that merely starts near a corner),
    and what is left joined end to end at its corners."""
    across: list[tuple[float, float, float]] = []  # (y, x0, x1): along x
    down: list[tuple[float, float, float]] = []  # (x, y0, y1): along y
    for p in primitives:
        if p.is_curve or not _DASH_PT[0] <= p.length <= _DASH_PT[1]:
            continue
        (x0, y0), (x1, y1) = p.p0, p.p1
        if abs(y1 - y0) <= 0.3:
            across.append(((y0 + y1) / 2, min(x0, x1), max(x0, x1)))
        elif abs(x1 - x0) <= 0.3:
            down.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1)))
    lines = [(True, *line) for line in _dashed_lines(across)] + [(False, *line) for line in _dashed_lines(down)]
    ends = [((lo, at), (hi, at)) if horizontal else ((at, lo), (at, hi)) for horizontal, at, lo, hi in lines]
    # corners[i][e]: the lines end e of line i meets — a corner joins a line along x to one along y
    corners: list[tuple[set[int], set[int]]] = [(set(), set()) for _ in lines]
    for i, j in combinations(range(len(lines)), 2):
        if lines[i][0] == lines[j][0]:
            continue
        for a, end_a in enumerate(ends[i]):
            for b, end_b in enumerate(ends[j]):
                if abs(end_a[0] - end_b[0]) <= _CORNER_PT and abs(end_a[1] - end_b[1]) <= _CORNER_PT:
                    corners[i][a].add(j)
                    corners[j][b].add(i)
    alive = set(range(len(lines)))
    while loose := {i for i in alive if not (corners[i][0] & alive and corners[i][1] & alive)}:
        alive -= loose
    outlines, seen = [], set()
    for start in sorted(alive):
        if start in seen:
            continue
        members, stack = [], [start]
        while stack:
            i = stack.pop()
            if i in seen:
                continue
            seen.add(i)
            members.append(i)
            stack += [j for j in (corners[i][0] | corners[i][1]) & alive if j not in seen]
        if len(members) >= 4:
            xs = [end[0] for i in members for end in ends[i]]
            ys = [end[1] for i in members for end in ends[i]]
            outlines.append((min(xs), min(ys), max(xs), max(ys)))
    return outlines


def _dashed_lines(strokes: list[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
    """(at, lo, hi) for each run of at least `_MIN_DASHES` strokes on one line, each a
    dash-gap from the last."""
    lines: list[tuple[float, float, float]] = []
    strokes = sorted(strokes)
    i = 0
    while i < len(strokes):
        j = i
        while j + 1 < len(strokes) and strokes[j + 1][0] - strokes[i][0] <= _SAME_LINE_PT:
            j += 1
        row = sorted(strokes[i:j + 1], key=lambda s: s[1])
        at = sum(s[0] for s in row) / len(row)
        lo, hi, count = row[0][1], row[0][2], 1
        for _, s_lo, s_hi in row[1:]:
            gap = s_lo - hi
            if gap < _GAP_PT[0]:
                hi = max(hi, s_hi)  # overlapping or touching: one stroke
            elif gap <= _GAP_PT[1]:
                hi, count = s_hi, count + 1
            else:
                if count >= _MIN_DASHES:
                    lines.append((at, lo, hi))
                lo, hi, count = s_lo, s_hi, 1
        if count >= _MIN_DASHES:
            lines.append((at, lo, hi))
        i = j + 1
    return lines


# ------------------------------------------------------------------- helpers


def _shown(path: tuple[str, ...], seen: set[tuple[str, str]], asset_id: str) -> str | None:
    """The nearest view up a walked path that the element itself reaches — the parent
    a view reached past unnamed ones hangs under."""
    return next((key for key in reversed(path) if (asset_id, key) in seen), None)


def _gap_to_outline(box: BBox, outline: BBox) -> float:
    cx, cy = _centre(box)
    if outline[0] <= cx <= outline[2] and outline[1] <= cy <= outline[3]:
        return min(cx - outline[0], outline[2] - cx, cy - outline[1], outline[3] - cy)
    return _box_distance(box, outline)


def _share_inside(box: BBox, outline: BBox) -> float:
    """How much of `box` lies inside `outline` (a line-thin box: whether its centre does)."""
    area = _area(box)
    if area <= 0:
        cx, cy = _centre(box)
        return float(outline[0] <= cx <= outline[2] and outline[1] <= cy <= outline[3])
    overlap = (max(0.0, min(box[2], outline[2]) - max(box[0], outline[0]))
               * max(0.0, min(box[3], outline[3]) - max(box[1], outline[1])))
    return overlap / area


def _short(text: str, width: int = 40) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _dedupe(hops: Iterable[ViewHop], by_via: bool = False) -> list[ViewHop]:
    """One hop per element and view (per reference too, with `by_via`: each end of a
    section's cut applies it)."""
    seen: set[tuple] = set()
    out = []
    for h in hops:
        mark = (h.asset_id, h.key, h.via) if by_via else (h.asset_id, h.key)
        if mark not in seen:
            seen.add(mark)
            out.append(h)
    return out
