"""Generate the bundled multi-sheet drawing set: a true VECTOR PDF drawn with PyMuPDF
primitives at architect's scale 1/4" = 1'-0" (1 real foot = 18 pt, 1 inch = 1.5 pt).

It exists to exercise the link graph end to end, fully offline:

- A0.0 COVER SHEET — sheet index, numbered GENERAL NOTES (note 1 scopes "ALL DOORS"
  and cites ADA 404.2.3), code analysis.
- A1.1 FIRST FLOOR PLAN — column grid A–C / 1–3; rooms tagged name + number (OFFICE
  101, CORRIDOR 102, CONFERENCE 103, TOILET 104); doors tagged D1–D4; finish and
  fixture codes; a keynote with its legend; a stacked and an inline detail callout;
  a note with a leader; a code citation.
- A6.1 SCHEDULES — door schedule (MARK, SIZE, TYPE, FRAME, FIRE RATING, HARDWARE,
  REMARKS), room finish schedule, finish and fixture schedules.
- A8.1 DETAILS — the details the callouts point to.

D4 is a deliberate drawing conflict: its schedule size is 3'-0" but the opening is
drawn — and dimensioned — at 2'-6". PlanLint must not pick one silently: the
cross-source rule sends it to review.

Run:  uv run --project ../backend python generate_drawing_set.py
"""

from pathlib import Path

import pymupdf

OUT = Path(__file__).parent / "sample_drawing_set.pdf"

FT = 18.0  # 1/4" = 1'-0"  ->  1 ft = 18 pt
IN = FT / 12  # 1.5 pt per real inch
W, H = 1224, 792  # 17" x 11" sheets


def title_block(page, number: str, title: str) -> None:
    page.draw_rect(pymupdf.Rect(950, 640, 1200, 770), width=1)
    page.insert_text((960, 662), "PLANLINT SAMPLE CLINIC", fontsize=9)
    page.insert_text((960, 678), "123 EXAMPLE ST, SPRINGFIELD", fontsize=7)
    page.insert_text((960, 694), "ISSUED FOR PERMIT 2026-10-20", fontsize=7)
    page.insert_text((960, 715), title, fontsize=11)
    page.insert_text((1110, 755), number, fontsize=20)


def wall(page, p0, p1) -> None:
    page.draw_line(p0, p1, width=2)


def door_on_horizontal_wall(page, x0: float, y: float, width_in: float, into: int) -> None:
    """A door in a horizontal wall at y: gap [x0, x0 + width], leaf swung 90° into
    the room above (into=-1) or below (into=+1), with its swing arc."""
    leaf = width_in * IN
    tip = (x0, y + into * leaf)
    page.draw_line((x0, y), tip, width=0.7)  # leaf, hinged at x0
    page.draw_bezier((x0 + leaf, y), (x0 + leaf, y + into * leaf * 0.55),
                     (x0 + leaf * 0.55, y + into * leaf), tip, width=0.4)  # swing


def door_on_vertical_wall(page, x: float, y0: float, width_in: float, into: int) -> None:
    leaf = width_in * IN
    tip = (x + into * leaf, y0)
    page.draw_line((x, y0), tip, width=0.7)
    page.draw_bezier((x, y0 + leaf), (x + into * leaf * 0.55, y0 + leaf),
                     (x + into * leaf, y0 + leaf * 0.55), tip, width=0.4)


def dashed(page, p0, p1, dash=12.0, gap=8.0) -> None:
    (x0, y0), (x1, y1) = p0, p1
    length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    t = 0.0
    while t < length:
        e = min(t + dash, length)
        page.draw_line((x0 + ux * t, y0 + uy * t), (x0 + ux * e, y0 + uy * e), width=0.3)
        t = e + gap


def bubble(page, centre, text: str) -> None:
    page.draw_circle(centre, 9, width=0.6)
    page.insert_text((centre[0] - 3.2, centre[1] + 3.6), text, fontsize=10)


def cover(doc) -> None:
    page = doc.new_page(width=W, height=H)
    page.insert_text((60, 80), "COVER SHEET", fontsize=24)
    page.insert_text((60, 130), "SHEET INDEX", fontsize=12)
    for i, row in enumerate(["A0.0 COVER SHEET", "A1.1 FIRST FLOOR PLAN", "A6.1 SCHEDULES", "A8.1 DETAILS"]):
        page.insert_text((60, 152 + 16 * i), row, fontsize=9)
    page.insert_text((420, 130), "GENERAL NOTES", fontsize=12)
    notes = [
        ("1. ALL DOORS SHALL PROVIDE A CLEAR WIDTH OF", '32" MINIMUM PER ADA 404.2.3.'),
        ("2. VERIFY ALL DIMENSIONS IN FIELD BEFORE", "STARTING WORK."),
        ("3. SEE A8.1 FOR DOOR JAMB AND THRESHOLD", "DETAILS."),
    ]
    y = 152
    for first, cont in notes:
        page.insert_text((420, y), first, fontsize=9)
        page.insert_text((434, y + 12), cont, fontsize=9)
        y += 34
    page.insert_text((780, 130), "CODE ANALYSIS", fontsize=12)
    for i, row in enumerate(["OCCUPANCY: B", "CONSTRUCTION TYPE: V-B", "SPRINKLERED: YES PER NFPA 13"]):
        page.insert_text((780, 152 + 16 * i), row, fontsize=9)
    title_block(page, "A0.0", "COVER SHEET")


def plan(doc) -> None:
    page = doc.new_page(width=W, height=H)
    page.insert_text((360, 60), "FIRST FLOOR PLAN", fontsize=20)
    page.insert_text((60, 610), 'SCALE: 1/4" = 1\'-0"', fontsize=9)

    # Column grid — bubbles beyond the building, dashed lines through it.
    for label, x in (("A", 120), ("B", 420), ("C", 720)):
        bubble(page, (x, 88), label)
        dashed(page, (x, 100), (x, 520))
    for label, y in (("1", 120), ("2", 300), ("3", 480)):
        bubble(page, (82, y), label)
        dashed(page, (94, y), (760, y))

    # Walls (single-line), with door gaps: D2 x160–211 and D1 x460–514 on y=300,
    # D3 x150–204 on y=390, D4 y315–360 on the east wall x=720.
    wall(page, (120, 120), (720, 120))  # north
    wall(page, (120, 480), (720, 480))  # south
    wall(page, (120, 120), (120, 480))  # west
    wall(page, (720, 120), (720, 315))  # east, above D4
    wall(page, (720, 360), (720, 480))  # east, below D4
    wall(page, (420, 120), (420, 300))  # office | conference
    wall(page, (120, 300), (160, 300))
    wall(page, (211, 300), (460, 300))
    wall(page, (514, 300), (720, 300))  # rooms | corridor
    wall(page, (120, 390), (150, 390))
    wall(page, (204, 390), (720, 390))  # corridor | south rooms
    wall(page, (360, 390), (360, 480))  # toilet | storage

    door_on_horizontal_wall(page, 160, 300, 34, into=+1)  # D2 office → corridor
    door_on_horizontal_wall(page, 460, 300, 36, into=+1)  # D1 conference → corridor
    door_on_horizontal_wall(page, 150, 390, 36, into=+1)  # D3 corridor → toilet
    door_on_vertical_wall(page, 720, 315, 30, into=+1)  # D4 corridor → exterior

    # Door tags (bare marks keyed to the door schedule).
    page.insert_text((180, 290), "D2", fontsize=8)
    page.insert_text((480, 290), "D1", fontsize=8)
    page.insert_text((170, 380), "D3", fontsize=8)
    page.insert_text((700, 342), "D4", fontsize=8)
    # D4's opening is dimensioned — and the dimension disagrees with its schedule size.
    page.draw_line((740, 315), (740, 360), width=0.4)
    page.draw_line((735, 315), (745, 315), width=0.4)
    page.draw_line((735, 360), (745, 360), width=0.4)
    page.insert_text((744, 341), "2'-6\"", fontsize=7)

    # Room tags: name over number.
    for name, number, x, y in (
        ("OFFICE", "101", 284, 204),
        ("CONFERENCE", "103", 572, 204),
        ("CORRIDOR", "102", 396, 372),
        ("TOILET", "104", 254, 434),
    ):
        page.insert_text((x, y), name, fontsize=9)
        page.insert_text((x + 8, y + 12), number, fontsize=8)

    # Finish and fixture codes, a keynote, callouts, a leader note, a citation.
    page.insert_text((300, 250), "F-60", fontsize=8)  # office floor finish
    page.insert_text((300, 462), "X-40", fontsize=8)  # toilet lavatory
    page.insert_text((322, 446), "3", fontsize=8)  # keynote 3, inside the toilet
    page.insert_text((196, 418), "1", fontsize=8)  # detail bubble: 1 over A8.1…
    page.insert_text((190, 429), "A8.1", fontsize=8)  # …beside D3
    page.insert_text((750, 302), "2/A8.1", fontsize=7)  # threshold detail at D4
    page.insert_text((560, 250), "ADA 404.2.3", fontsize=7)
    page.draw_line((558, 248), (500, 300))  # its leader onto D1
    page.insert_text((800, 420), "PANIC HARDWARE REQUIRED AT EXIT DOOR", fontsize=7)
    page.draw_line((798, 418), (760, 380))
    page.draw_line((760, 380), (726, 340))  # leader, bent, onto D4

    page.insert_text((800, 130), "KEYNOTES", fontsize=10)
    page.insert_text((800, 146), "3", fontsize=8)
    page.insert_text((814, 146), "PROVIDE GRAB BARS PER ADA 604.5", fontsize=8)
    title_block(page, "A1.1", "FIRST FLOOR PLAN")


def schedules(doc) -> None:
    page = doc.new_page(width=W, height=H)
    page.insert_text((360, 50), "SCHEDULES", fontsize=20)

    def table(y: float, title: str, cols: list[tuple[str, float]], rows: list[list[str]]) -> float:
        page.insert_text((60, y), title, fontsize=11)
        for label, x in cols:
            page.insert_text((x, y + 20), label, fontsize=8)
        for r, row in enumerate(rows):
            for (_label, x), cell in zip(cols, row):
                if cell:
                    page.insert_text((x, y + 38 + 16 * r), cell, fontsize=8)
        return y + 38 + 16 * len(rows) + 30

    y = table(90, "DOOR SCHEDULE",
              [("MARK", 60), ("SIZE", 110), ("TYPE", 200), ("FRAME", 250), ("FIRE RATING", 310),
               ("HARDWARE", 400), ("REMARKS", 480)],
              [["D1", "3'-0\"x7'-0\"", "A", "HM", "-", "HW-1", ""],
               ["D2", "2'-10\"x7'-0\"", "A", "HM", "-", "HW-1", ""],
               ["D3", "3'-0\"x7'-0\"", "B", "HM", "20 MIN", "HW-2", "CLOSER"],
               ["D4", "3'-0\"x7'-0\"", "C", "HM", "-", "HW-3", "EXIT"]])
    y = table(y, "ROOM FINISH SCHEDULE",
              [("NO.", 60), ("ROOM NAME", 100), ("FLOOR", 200), ("BASE", 260), ("WALLS", 320),
               ("CEILING", 380), ("CLG HT", 450)],
              [["101", "OFFICE", "F-60", "RB-1", "PT-1", "ACT-1", "9'-0\""],
               ["102", "CORRIDOR", "VCT-1", "RB-1", "PT-1", "ACT-1", "9'-0\""],
               ["103", "CONFERENCE", "CPT-1", "RB-1", "PT-2", "ACT-1", "9'-0\""],
               ["104", "TOILET", "CT-1", "CT-B", "CT-W", "GWB", "8'-0\""]])
    page.insert_text((60, y), "FINISH SCHEDULE", fontsize=11)
    page.insert_text((60, y + 20), "F-60", fontsize=8)
    page.insert_text((110, y + 20), "HARDWOOD FLOOR, 3/4 IN OAK", fontsize=8)
    y += 50
    page.insert_text((60, y), "FIXTURE SCHEDULE", fontsize=11)
    page.insert_text((60, y + 20), "X-40", fontsize=8)
    page.insert_text((110, y + 20), "LAVATORY, WALL HUNG, ADA COMPLIANT", fontsize=8)
    title_block(page, "A6.1", "SCHEDULES")


def details(doc) -> None:
    page = doc.new_page(width=W, height=H)
    page.insert_text((360, 50), "DETAILS", fontsize=20)
    page.draw_rect(pymupdf.Rect(60, 90, 520, 560), width=0.5)
    page.insert_text((80, 540), "1  DOOR JAMB DETAIL", fontsize=11)
    page.insert_text((80, 556), 'SCALE: 3" = 1\'-0"', fontsize=8)
    page.insert_text((120, 200), "HOLLOW METAL FRAME", fontsize=8)
    page.draw_rect(pymupdf.Rect(560, 90, 1020, 560), width=0.5)
    page.insert_text((580, 540), "2  THRESHOLD DETAIL", fontsize=11)
    page.insert_text((620, 200), '1/2" MAX THRESHOLD, BEVELED 1:2', fontsize=8)
    title_block(page, "A8.1", "DETAILS")


def main() -> None:
    doc = pymupdf.open()
    cover(doc)
    plan(doc)
    schedules(doc)
    details(doc)
    doc.save(OUT)
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
