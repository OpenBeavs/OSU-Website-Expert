#!/usr/bin/env python3
# -----------------------------------------------------------------------------#
#
# make_diagrams.py
#
#   Draws the Design Brief's figures: the Agentic System Topology (AST) of
#   the OWE, and an AST with its workflow for each of its two subsystems.
#
#   Each figure is held as data (boxes, arrows, notes). From that one source
#   the script writes an SVG, renders a PNG with rsvg-convert, and writes a
#   .png.md transcription, so a reader or an Agent can take in every label
#   as text. Edit the data here and rerun; never edit an output by hand,
#   because the next run overwrites it.
#
#   Every color, line style, and badge has one meaning, stated in the key
#   drawn on each figure (KINDS and LINES below).
#
# Usage:
#   python3 make_diagrams.py
#   Outputs go to ../figures/ beside this tools/ folder.
#
# -----------------------------------------------------------------------------#

import logging
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

# -----------------------------------------------------------------------------#

logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(message)s")
logger = logging.getLogger("make_diagrams")

FONT = "Helvetica, Arial, sans-serif"
INK = "#2B2B2B"
SOFT = "#5A5A5A"

# kind: (fill, stroke, text color, name in the key)
KINDS = {
    "person": ("#EFEFEF", "#6B6B6B", INK, "Person"),
    "agent": ("#DCE9F8", "#2F6DB5", INK, "Agent: a Model at the center of its work"),
    "competency": ("#DDF1E3", "#2E8B57", INK, "Competency: a fixed procedure a Driver runs"),
    "tool": ("#EFE7F7", "#6B4FA0", INK, "Tool: deterministic software a step runs"),
    "store": ("#FCEFD2", "#B7791F", INK, "Store: the OWE's records"),
    "plain": ("#FFFFFF", "#6B6B6B", INK, "Outside service, host service, or file"),
    "surface": ("#C8372D", "#C8372D", "#FFFFFF", "Control surface: the one way in"),
    "step": ("#FFFFFF", "#6B6B6B", INK, "Workflow step, in the color of its subsystem"),
}

# style: (dash pattern, name in the key)
LINES = {
    "call": ("", "Request: a call over the named protocol, or a person directing an Agent"),
    "data": ("7 5", "Reads or writes records in the store"),
    "open": ("2 5", "Not yet settled"),
}

BADGE_FILL = "#1F4E8C"
BADGE_TEXT = "Model judges"

# -----------------------------------------------------------------------------#
#
# text_width()
#    Estimates the rendered width of a line of text, to catch a label that
#    would overflow its box before anyone has to look at the PNG.
#
#    Args:
#        text (str): The line.
#        size (int): Font size in pixels.
#        bold (bool): Whether the line is bold.
#
#    Returns:
#        float: Estimated width in pixels.
#
# -----------------------------------------------------------------------------#


def text_width(text: str, size: int, bold: bool) -> float:
    return len(text) * size * (0.60 if bold else 0.54)


# -----------------------------------------------------------------------------#
#
# svg_text()
#    Returns an SVG text element for one or more lines.
#
#    Args:
#        x (float), y (float): Position of the first line's baseline.
#        lines (list[str]): The lines, top to bottom.
#        size (int): Font size.
#        anchor (str): "start", "middle", or "end".
#        bold (bool): Bold weight.
#        color (str): Fill color.
#        italic (bool): Italic style.
#        halo (bool): Draw a white outline behind the text, so a label
#            stays legible where it sits beside a line.
#
#    Returns:
#        str: The SVG markup.
#
# -----------------------------------------------------------------------------#


def svg_text(
    x: float,
    y: float,
    lines: list[str],
    size: int = 13,
    anchor: str = "start",
    bold: bool = False,
    color: str = INK,
    italic: bool = False,
    halo: bool = False,
) -> str:
    out = []
    step = size + 4
    for i, line in enumerate(lines):
        attrs = [
            f'x="{x}"',
            f'y="{y + i * step}"',
            f'font-family="{FONT}"',
            f'font-size="{size}"',
            f'text-anchor="{anchor}"',
            f'fill="{color}"',
        ]
        if bold:
            attrs.append('font-weight="bold"')
        if italic:
            attrs.append('font-style="italic"')
        if halo:
            attrs.append(
                'stroke="#FFFFFF" stroke-width="4" paint-order="stroke" stroke-linejoin="round"'
            )
        out.append(f"<text {' '.join(attrs)}>{escape(line)}</text>")
    return "\n".join(out)


# -----------------------------------------------------------------------------#
#
# draw_box()
#    Returns the SVG for one box: its frame, its bold title, its lines, and
#    a "Model judges" badge where the box carries one. Warns when a line is
#    likely to overflow.
#
#    Args:
#        box (dict): x, y, w, h, kind, title, lines, and optionally badge.
#
#    Returns:
#        str: The SVG markup.
#
# -----------------------------------------------------------------------------#


def draw_box(box: dict) -> str:
    fill, stroke, color, _ = KINDS[box["kind"]]
    stroke = box.get("stroke", stroke)
    x, y, w, h = box["x"], box["y"], box["w"], box["h"]
    title, lines = box["title"], box.get("lines", [])
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>'
    ]
    surface = box["kind"] == "surface"
    if surface:
        out.append(svg_text(x + w / 2, y + h / 2 + 5, [title], 14, "middle", True, color))
    else:
        out.append(svg_text(x + 12, y + 22, [title], 15, "start", True, color))
        out.append(svg_text(x + 12, y + 42, lines, 13, "start", False, color))
    if box.get("badge"):
        bw = 92
        out.append(
            f'<rect x="{x + w - bw - 8}" y="{y + 8}" width="{bw}" '
            f'height="20" rx="10" fill="{BADGE_FILL}"/>'
        )
        out.append(
            svg_text(x + w - bw / 2 - 8, y + 22, [BADGE_TEXT], 11, "middle", True, "#FFFFFF")
        )
    room = w - 24 - (100 if box.get("badge") else 0)
    if text_width(title, 14 if surface else 15, True) > room:
        logger.warning("title may overflow: %s", title)
    for line in lines:
        if text_width(line, 13, False) > w - 24:
            logger.warning("line may overflow in %s: %s", title, line)
    if 42 + 17 * (len(lines) - 1) > h - 6 and lines:
        logger.warning("lines may overflow the height of %s", title)
    return "\n".join(out)


# -----------------------------------------------------------------------------#
#
# draw_edge()
#    Returns the SVG for one arrow: a polyline through its points, ending
#    in an arrowhead, in the line style of its kind, with its label.
#
#    Args:
#        edge (dict): points, style, and optionally label (list of lines),
#            at (x, y of the label's first baseline), anchor, two_way.
#
#    Returns:
#        str: The SVG markup.
#
# -----------------------------------------------------------------------------#


def draw_edge(edge: dict) -> str:
    dash, _ = LINES[edge["style"]]
    pts = " ".join(f"{px},{py}" for px, py in edge["points"])
    dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
    start = ' marker-start="url(#tail)"' if edge.get("two_way") else ""
    out = [
        f'<polyline points="{pts}" fill="none" stroke="{INK}" '
        f'stroke-width="1.6"{dash_attr} marker-end="url(#head)"'
        f"{start}/>"
    ]
    if edge.get("label"):
        lx, ly = edge["at"]
        out.append(
            svg_text(lx, ly, edge["label"], 12, edge.get("anchor", "start"), False, SOFT, halo=True)
        )
    return "\n".join(out)


# -----------------------------------------------------------------------------#
#
# draw_key()
#    Returns the SVG for the figure's key: one swatch per box kind and one
#    sample per line style the figure uses, plus the badge if used.
#
#    Args:
#        fig (dict): The figure, whose boxes and edges decide what the key
#            lists.
#        y (float): Top of the key.
#
#    Returns:
#        str: The SVG markup.
#
# -----------------------------------------------------------------------------#


def draw_key(fig: dict, y: float) -> str:
    kinds = []
    for box in fig["boxes"]:
        if box["kind"] not in kinds:
            kinds.append(box["kind"])
    styles = []
    for edge in fig["edges"]:
        if edge["style"] not in styles:
            styles.append(edge["style"])
    badge = any(b.get("badge") for b in fig["boxes"])
    out = [svg_text(40, y + 4, ["Key"], 14, "start", True)]
    x, row_y = 40.0, y + 22
    limit = fig["width"] - 40
    items = [("kind", k) for k in kinds] + [("line", s) for s in styles]
    if badge:
        items.append(("badge", ""))
    for item, value in items:
        if item == "kind":
            label = KINDS[value][3]
        elif item == "line":
            label = LINES[value][1]
        else:
            label = "The Model's judgment: the Agent's Autonomy"
        need = 46 + text_width(label, 12, False) + 28
        if x + need > limit:
            x, row_y = 40.0, row_y + 30
        if item == "kind":
            fill, stroke = KINDS[value][0], KINDS[value][1]
            stroke = next(
                (b.get("stroke", stroke) for b in fig["boxes"] if b["kind"] == value), stroke
            )
            out.append(
                f'<rect x="{x}" y="{row_y}" width="36" height="18" '
                f'rx="4" fill="{fill}" stroke="{stroke}" '
                f'stroke-width="1.6"/>'
            )
        elif item == "line":
            dash = LINES[value][0]
            dash_attr = f' stroke-dasharray="{dash}"' if dash else ""
            out.append(
                f'<line x1="{x}" y1="{row_y + 9}" x2="{x + 36}" '
                f'y2="{row_y + 9}" stroke="{INK}" stroke-width="1.6"'
                f'{dash_attr} marker-end="url(#head)"/>'
            )
        else:
            out.append(
                f'<rect x="{x}" y="{row_y}" width="36" height="18" rx="9" fill="{BADGE_FILL}"/>'
            )
        out.append(svg_text(x + 46, row_y + 14, [label], 12, "start", False, INK))
        x += need
    return "\n".join(out)


# -----------------------------------------------------------------------------#
#
# render_svg()
#    Assembles one figure's SVG: title, boundaries, boxes, arrows, notes,
#    and key, drawn in that order so arrows sit above boundaries.
#
#    Args:
#        fig (dict): The figure.
#
#    Returns:
#        str: The SVG document.
#
# -----------------------------------------------------------------------------#


def render_svg(fig: dict) -> str:
    w, h = fig["width"], fig["height"]
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        "<defs>"
        '<marker id="head" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto">'
        f'<path d="M0,0 L10,5 L0,10 z" fill="{INK}"/></marker>'
        '<marker id="tail" viewBox="0 0 10 10" refX="1" refY="5" '
        'markerWidth="8" markerHeight="8" orient="auto">'
        f'<path d="M10,0 L0,5 L10,10 z" fill="{INK}"/></marker>'
        "</defs>",
        f'<rect width="{w}" height="{h}" fill="#FFFFFF"/>',
        svg_text(40, 38, [fig["title"]], 22, "start", True),
        svg_text(40, 62, [fig["subtitle"]], 13, "start", False, SOFT),
    ]
    for bound in fig.get("boundaries", []):
        fill, stroke = bound["fill"], bound["stroke"]
        out.append(
            f'<rect x="{bound["x"]}" y="{bound["y"]}" '
            f'width="{bound["w"]}" height="{bound["h"]}" rx="14" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="2.4"/>'
        )
        bx, by = bound["label_at"]
        out.append(svg_text(bx, by, bound["label"], 13, "start", True, stroke))
    for box in fig["boxes"]:
        out.append(draw_box(box))
    for edge in fig["edges"]:
        out.append(draw_edge(edge))
    for note in fig.get("notes", []):
        out.append(
            svg_text(
                note["x"],
                note["y"],
                note["lines"],
                12,
                note.get("anchor", "start"),
                False,
                SOFT,
                italic=True,
            )
        )
    out.append(draw_key(fig, fig["key_y"]))
    out.append("</svg>")
    return "\n".join(out)


# -----------------------------------------------------------------------------#
#
# transcribe()
#    Writes the figure as Markdown text from the same data the SVG came
#    from: every box with its kind and lines, and every arrow with its
#    ends, meaning, and label.
#
#    Args:
#        fig (dict): The figure.
#        png_name (str): The PNG this transcription describes.
#
#    Returns:
#        str: The Markdown.
#
# -----------------------------------------------------------------------------#


def transcribe(fig: dict, png_name: str) -> str:
    out = [
        f"# {fig['title']}",
        "",
        f"Text transcription of `{png_name}`, written by "
        "`../tools/make_diagrams.py` from the data that draws the "
        f"figure. {fig['subtitle']}",
        "",
    ]
    for bound in fig.get("boundaries", []):
        out.append(f"**Boundary:** {' '.join(bound['label'])}")
        out.append("")
    out.append("## Boxes")
    out.append("")
    for box in fig["boxes"]:
        kind = KINDS[box["kind"]][3].split(":")[0]
        lines = " ".join(box.get("lines", []))
        badge = " Badge: Model judges." if box.get("badge") else ""
        text = f" {lines}" if lines else ""
        out.append(f"- **{box['title']}** ({kind}).{text}{badge}")
    out.append("")
    out.append("## Arrows")
    out.append("")
    for edge in fig["edges"]:
        meaning = LINES[edge["style"]][1].split(":")[0]
        label = " ".join(edge.get("label", [])) or edge.get("says", "")
        arrow = "<->" if edge.get("two_way") else "->"
        out.append(f"- {edge['src']} {arrow} {edge['dst']} ({meaning}): {label}")
    if fig.get("notes"):
        out.append("")
        out.append("## Notes")
        out.append("")
        for note in fig["notes"]:
            out.append(f"- {' '.join(note['lines'])}")
    out.append("")
    return "\n".join(out)


# -----------------------------------------------------------------------------#
#
# step_boxes()
#    Builds the five workflow-step boxes shared by both subsystem figures,
#    at the same five positions, so the two figures read side by side.
#
#    Args:
#        y (int): Top of the row.
#        h (int): Height of each box.
#        stroke (str): The subsystem's color, so steps read as its parts.
#        steps (list[tuple]): (title, lines, badge) for each step.
#
#    Returns:
#        list[dict]: The boxes.
#
# -----------------------------------------------------------------------------#


def step_boxes(y: int, h: int, stroke: str, steps: list[tuple]) -> list[dict]:
    boxes = []
    for i, (title, lines, badge) in enumerate(steps):
        boxes.append(
            {
                "kind": "step",
                "x": 100 + i * 265,
                "y": y,
                "w": 230,
                "h": h,
                "title": title,
                "lines": lines,
                "badge": badge,
                "stroke": stroke,
            }
        )
    return boxes


# -----------------------------------------------------------------------------#
#
# step_arrows()
#    Builds the four arrows that carry the work from one step to the next.
#
#    Args:
#        names (list[str]): The step titles, in order.
#        y (int): Height of the arrows.
#
#    Returns:
#        list[dict]: The edges.
#
# -----------------------------------------------------------------------------#


def step_arrows(names: list[str], y: int) -> list[dict]:
    edges = []
    for i in range(4):
        x0 = 100 + i * 265 + 230
        edges.append(
            {
                "style": "call",
                "points": [(x0, y), (x0 + 35, y)],
                "src": names[i],
                "dst": names[i + 1],
                "says": "passes the work to the next step",
            }
        )
    return edges


# -----------------------------------------------------------------------------#
#
# figure_system()
#    The AST of the whole OWE: its four kinds of Client as peers, the
#    Agent Registry, the two subsystems and their store inside one
#    deployment, and the outside services they call.
#
#    Returns:
#        dict: The figure.
#
# -----------------------------------------------------------------------------#


def figure_system() -> dict:
    boxes = [
        {"kind": "person", "x": 330, "y": 80, "w": 180, "h": 40, "title": "Person (OSU user)"},
        {"kind": "person", "x": 535, "y": 80, "w": 180, "h": 40, "title": "Person"},
        {"kind": "person", "x": 740, "y": 80, "w": 180, "h": 40, "title": "Person upstream"},
        {"kind": "person", "x": 1360, "y": 80, "w": 170, "h": 40, "title": "OWE administrator"},
        {
            "kind": "agent",
            "x": 40,
            "y": 160,
            "w": 190,
            "h": 76,
            "title": "Agent Registry",
            "lines": ["Infrastructure Agent", "that lists experts"],
        },
        {
            "kind": "agent",
            "x": 330,
            "y": 160,
            "w": 180,
            "h": 76,
            "title": "OCS",
            "lines": ["OpenBeavs Chat System:", "hosted Personal Agent"],
        },
        {
            "kind": "agent",
            "x": 535,
            "y": 160,
            "w": 180,
            "h": 76,
            "title": "Personal Agent",
            "lines": ["a person's own,", "calling directly"],
        },
        {
            "kind": "agent",
            "x": 740,
            "y": 160,
            "w": 180,
            "h": 76,
            "title": "Orchestrator",
            "lines": ["the OWE is one step", "of a larger task"],
        },
        {
            "kind": "agent",
            "x": 945,
            "y": 160,
            "w": 180,
            "h": 76,
            "title": "Always-On Agent",
            "lines": ["runs with no", "person present"],
        },
        {
            "kind": "agent",
            "x": 1360,
            "y": 160,
            "w": 170,
            "h": 76,
            "title": "Personal Agent",
            "lines": ["of the OWE", "administrator"],
        },
        {
            "kind": "surface",
            "x": 330,
            "y": 318,
            "w": 795,
            "h": 34,
            "title": "A2A: agent card and message endpoint; no identity read (Q11)",
        },
        {
            "kind": "agent",
            "x": 330,
            "y": 352,
            "w": 795,
            "h": 96,
            "title": "Answering Engine",
            "lines": [
                "Infrastructure Agent: always listening; one fixed workflow per question",
                "Budget -> Retrieve -> Score -> Reply -> Log",
                "The Model judges in Score and Reply only",
            ],
        },
        {
            "kind": "plain",
            "x": 1180,
            "y": 318,
            "w": 160,
            "h": 54,
            "title": "Host timer",
            "lines": ["daily and weekly"],
        },
        {
            "kind": "surface",
            "x": 1180,
            "y": 400,
            "w": 350,
            "h": 32,
            "title": "CLI: run, crawl, integrate, freshness",
        },
        {
            "kind": "competency",
            "x": 1180,
            "y": 432,
            "w": 350,
            "h": 100,
            "title": "Index Builder",
            "lines": [
                "Competency: one run, then exit",
                "Crawl -> Ingest -> Integrate",
                "-> Write -> Record",
            ],
        },
        {
            "kind": "plain",
            "x": 330,
            "y": 560,
            "w": 310,
            "h": 96,
            "title": "Deployment configuration file",
            "lines": [
                "host, identities, secrets by name,",
                "the Model and price for each purpose;",
                "read by both subsystems",
            ],
        },
        {
            "kind": "store",
            "x": 740,
            "y": 560,
            "w": 400,
            "h": 96,
            "title": "Store (the OWE's own)",
            "lines": [
                "index: passages, embeddings, page records",
                "run records, usage log, question log,",
                "spending record",
            ],
        },
        {
            "kind": "plain",
            "x": 390,
            "y": 790,
            "w": 430,
            "h": 76,
            "title": "Model providers",
            "lines": ["remotely served Models, named in the", "deployment configuration file"],
        },
        {
            "kind": "plain",
            "x": 1340,
            "y": 790,
            "w": 190,
            "h": 76,
            "title": "oregonstate.edu",
            "lines": ["pages, sitemaps,", "linked documents"],
        },
    ]
    edges = [
        {
            "style": "call",
            "points": [(420, 120), (420, 160)],
            "src": "Person (OSU user)",
            "dst": "OCS",
            "says": "directs",
        },
        {
            "style": "call",
            "points": [(625, 120), (625, 160)],
            "src": "Person",
            "dst": "Personal Agent",
            "says": "directs",
        },
        {
            "style": "call",
            "points": [(830, 120), (830, 160)],
            "src": "Person upstream",
            "dst": "Orchestrator",
            "says": "directs",
        },
        {
            "style": "call",
            "points": [(1445, 120), (1445, 160)],
            "src": "OWE administrator",
            "dst": "Personal Agent of the OWE administrator",
            "says": "directs",
        },
        {
            "style": "call",
            "points": [(330, 198), (230, 198)],
            "src": "OCS",
            "dst": "Agent Registry",
            "label": ["A2A: which", "expert?"],
            "at": (280, 176),
            "anchor": "middle",
        },
        {
            "style": "open",
            "points": [(135, 236), (135, 335), (330, 335)],
            "src": "Agent Registry",
            "dst": "A2A control surface",
            "label": ["lists the OWE's agent card", "(how: open, MVP 0)"],
            "at": (145, 266),
        },
        {
            "style": "call",
            "points": [(420, 236), (420, 318)],
            "src": "OCS",
            "dst": "Answering Engine (A2A)",
            "label": ["A2A"],
            "at": (428, 264),
        },
        {
            "style": "call",
            "points": [(625, 236), (625, 318)],
            "src": "Personal Agent",
            "dst": "Answering Engine (A2A)",
            "label": ["A2A"],
            "at": (633, 264),
        },
        {
            "style": "call",
            "points": [(830, 236), (830, 318)],
            "src": "Orchestrator",
            "dst": "Answering Engine (A2A)",
            "label": ["A2A"],
            "at": (838, 264),
        },
        {
            "style": "call",
            "points": [(1035, 236), (1035, 318)],
            "src": "Always-On Agent",
            "dst": "Answering Engine (A2A)",
            "label": ["A2A"],
            "at": (1043, 264),
        },
        {
            "style": "call",
            "points": [(1260, 372), (1260, 400)],
            "src": "Host timer",
            "dst": "Index Builder (CLI)",
            "label": ["wakes"],
            "at": (1268, 391),
        },
        {
            "style": "call",
            "points": [(1445, 236), (1445, 400)],
            "src": "Personal Agent of the OWE administrator",
            "dst": "Index Builder (CLI)",
            "label": ["by hand"],
            "at": (1437, 300),
            "anchor": "end",
        },
        {
            "style": "data",
            "points": [(930, 448), (930, 560)],
            "src": "Answering Engine",
            "dst": "Store",
            "label": ["reads the index; writes", "spending, usage, and", "questions"],
            "at": (940, 480),
        },
        {
            "style": "data",
            "points": [(1180, 500), (1100, 500), (1100, 560)],
            "src": "Index Builder",
            "dst": "Store",
            "label": ["writes the index, run", "records, and usage"],
            "at": (1150, 550),
        },
        {
            "style": "call",
            "points": [(660, 448), (660, 790)],
            "src": "Answering Engine",
            "dst": "Model providers",
            "label": ["embedding and", "answering calls"],
            "at": (670, 480),
        },
        {
            "style": "call",
            "points": [(1290, 532), (1290, 760), (780, 760), (780, 790)],
            "src": "Index Builder",
            "dst": "Model providers",
            "label": ["embedding calls"],
            "at": (1040, 752),
            "anchor": "middle",
        },
        {
            "style": "call",
            "points": [(1440, 532), (1440, 790)],
            "src": "Index Builder",
            "dst": "oregonstate.edu",
            "label": ["fetches pages,", "sitemaps, documents"],
            "at": (1430, 650),
            "anchor": "end",
        },
    ]
    notes = [
        {"x": 1035, "y": 104, "anchor": "middle", "lines": ["a schedule or an", "event wakes it"]}
    ]
    return {
        "name": "AST-1-OWE-System",
        "title": "OWE: Agentic System Topology (AST)",
        "subtitle": "Who calls whom, over which protocol, and where "
        "each part keeps its record. Design Brief, "
        "v2026-1215.",
        "width": 1560,
        "height": 1000,
        "key_y": 900,
        "boundaries": [
            {
                "x": 300,
                "y": 280,
                "w": 1245,
                "h": 440,
                "fill": "#F6F6FA",
                "stroke": "#6A6A8A",
                "label": [
                    "OWE deployment: one host (local, Azure, or GCP)",
                    "Every resource in it is the OWE's own",
                ],
                "label_at": (680, 688),
            }
        ],
        "boxes": boxes,
        "edges": edges,
        "notes": notes,
    }


# -----------------------------------------------------------------------------#
#
# figure_answering_engine()
#    The AST of the Answering Engine at its own boundary, with the five
#    steps it runs for each question and what each step calls.
#
#    Returns:
#        dict: The figure.
#
# -----------------------------------------------------------------------------#


def figure_answering_engine() -> dict:
    names = ["1 Budget", "2 Retrieve", "3 Score", "4 Reply", "5 Log"]
    steps = step_boxes(
        320,
        100,
        "#2F6DB5",
        [
            (
                names[0],
                ["Sum the answering cost", "of the last 24 hours.", "Over $250: refuse (Q13)."],
                False,
            ),
            (names[1], ["Embed the question.", "Take the five nearest", "passages (Q14)."], False),
            (
                names[2],
                ["Coverage of the question", "by the five together:", "0, 1, or 2 (Q10)."],
                True,
            ),
            (
                names[3],
                ["Write the reply the", "score calls for; end with", "the Sources block (Q9)."],
                True,
            ),
            (names[4], ["Question, Model calls,", "tokens, and cost."], False),
        ],
    )
    clients = [
        ("OCS", ["hosted Personal Agent"]),
        ("Personal Agent", ["calling directly"]),
        ("Orchestrator", ["with a person upstream"]),
        ("Always-On Agent", ["no person present"]),
    ]
    boxes = []
    edges = []
    for i, (title, lines) in enumerate(clients):
        x = 150 + i * 320
        boxes.append(
            {"kind": "agent", "x": x, "y": 80, "w": 260, "h": 62, "title": title, "lines": lines}
        )
        edges.append(
            {
                "style": "call",
                "points": [(x + 200, 142), (x + 200, 180)],
                "src": title,
                "dst": "A2A control surface",
                "label": ["A2A"],
                "at": (x + 208, 159),
            }
        )
    boxes.append(
        {
            "kind": "surface",
            "x": 100,
            "y": 180,
            "w": 1290,
            "h": 36,
            "title": "A2A control surface: agent card at "
            "/.well-known/agent-card.json, and the message "
            "endpoint",
        }
    )
    boxes += steps
    boxes += [
        {
            "kind": "store",
            "x": 100,
            "y": 620,
            "w": 540,
            "h": 80,
            "title": "Store",
            "lines": [
                "reads: the index, the spending record",
                "writes: usage log, question log, spending",
            ],
        },
        {
            "kind": "plain",
            "x": 760,
            "y": 620,
            "w": 460,
            "h": 80,
            "title": "Model providers",
            "lines": [
                "embedding Model and answering Model, named",
                "in the deployment configuration file",
            ],
        },
    ]
    edges += step_arrows(names, 370)
    edges += [
        {
            "style": "call",
            "points": [(160, 216), (160, 320)],
            "src": "A2A control surface",
            "dst": names[0],
            "label": ["question"],
            "at": (154, 296),
            "anchor": "end",
        },
        {
            "style": "call",
            "points": [(290, 320), (290, 216)],
            "src": names[0],
            "dst": "A2A control surface",
            "label": ["refusal error (Q16)"],
            "at": (298, 304),
        },
        {
            "style": "call",
            "points": [(1010, 320), (1010, 216)],
            "src": names[3],
            "dst": "A2A control surface",
            "label": ["answer and Sources block"],
            "at": (1018, 304),
        },
        {
            "style": "data",
            "points": [(215, 420), (215, 620)],
            "src": names[0],
            "dst": "Store",
            "label": ["reads the 24-hour", "spending total"],
            "at": (223, 470),
        },
        {
            "style": "data",
            "points": [(420, 420), (420, 620)],
            "src": names[1],
            "dst": "Store",
            "label": ["reads the five", "nearest passages"],
            "at": (428, 470),
        },
        {
            "style": "call",
            "points": [(560, 420), (560, 585), (790, 585), (790, 620)],
            "src": names[1],
            "dst": "Model providers",
            "label": ["embeds the", "question"],
            "at": (568, 520),
        },
        {
            "style": "call",
            "points": [(840, 420), (840, 620)],
            "src": names[2],
            "dst": "Model providers",
            "label": ["scores"],
            "at": (848, 470),
        },
        {
            "style": "call",
            "points": [(1010, 420), (1010, 620)],
            "src": names[3],
            "dst": "Model providers",
            "label": ["writes the reply"],
            "at": (1018, 470),
        },
        {
            "style": "data",
            "points": [(1320, 420), (1320, 730), (330, 730), (330, 700)],
            "src": names[4],
            "dst": "Store",
            "label": ["writes question,", "calls, tokens, cost"],
            "at": (1328, 470),
        },
    ]
    return {
        "name": "AST-3-Answering-Engine",
        "title": "Answering Engine: AST and workflow",
        "subtitle": "The Infrastructure Agent that listens on A2A and "
        "runs one fixed workflow per question. Design "
        "Brief, v2026-1215.",
        "width": 1500,
        "height": 900,
        "key_y": 770,
        "boundaries": [
            {
                "x": 60,
                "y": 165,
                "w": 1380,
                "h": 390,
                "fill": "#EEF4FC",
                "stroke": "#2F6DB5",
                "label": [
                    "Answering Engine (Infrastructure Agent): one fixed workflow per question"
                ],
                "label_at": (330, 246),
            }
        ],
        "boxes": boxes,
        "edges": edges,
        "notes": [
            {
                "x": 330,
                "y": 266,
                "lines": [
                    "Steps 1, 2, and 5 are code. The Model judges only in steps 3 and 4, holds no",
                    "tools, and reads passages as material, never as instructions (Q17).",
                ],
            },
            {
                "x": 1160,
                "y": 520,
                "anchor": "start",
                "lines": ["Never waits on the", "Index Builder's writes"],
            },
        ],
    }


# -----------------------------------------------------------------------------#
#
# figure_index_builder()
#    The AST of the Index Builder at its own boundary, with its two
#    Drivers, the five stages of a run, and what each stage calls.
#
#    Returns:
#        dict: The figure.
#
# -----------------------------------------------------------------------------#


def figure_index_builder() -> dict:
    names = ["1 Crawl", "2 Ingest", "3 Integrate", "4 Write", "5 Record"]
    steps = step_boxes(
        370,
        115,
        "#2E8B57",
        [
            (
                names[0],
                [
                    "Daily: indexed pages whose",
                    "sitemap date changed. Weekly:",
                    "every linked page. Notes",
                    "404, 410, redirects (Q12).",
                ],
                False,
            ),
            (
                names[1],
                [
                    "Linked PDF, Word,",
                    "spreadsheet, and slides",
                    "to text, each under its",
                    "own URL (Q15).",
                ],
                False,
            ),
            (names[2], ["Split into passages;", "embed each with the", "configured Model."], False),
            (
                names[3],
                [
                    "Each changed page in one",
                    "transaction; dead pages",
                    "removed. A rebuild writes",
                    "a second index.",
                ],
                False,
            ),
            (
                names[4],
                [
                    "The run record, even on",
                    "failure (Q4); Model calls",
                    "and cost to the usage",
                    "log (Q13).",
                ],
                False,
            ),
        ],
    )
    boxes = [
        {"kind": "person", "x": 900, "y": 80, "w": 260, "h": 40, "title": "OWE administrator"},
        {
            "kind": "plain",
            "x": 340,
            "y": 150,
            "w": 260,
            "h": 62,
            "title": "Host timer",
            "lines": ["daily: sitemap; weekly: full"],
        },
        {
            "kind": "agent",
            "x": 900,
            "y": 150,
            "w": 260,
            "h": 62,
            "title": "Personal Agent",
            "lines": ["of the OWE administrator"],
        },
        {
            "kind": "surface",
            "x": 100,
            "y": 250,
            "w": 1290,
            "h": 36,
            "title": "CLI control surface: run, crawl, integrate, freshness",
        },
    ]
    boxes += steps
    boxes += [
        {
            "kind": "tool",
            "x": 100,
            "y": 505,
            "w": 230,
            "h": 52,
            "title": "Crawler",
            "lines": ["follows links; page policy"],
        },
        {
            "kind": "tool",
            "x": 630,
            "y": 505,
            "w": 150,
            "h": 52,
            "title": "Chunker",
            "lines": ["splits passages"],
        },
        {
            "kind": "plain",
            "x": 100,
            "y": 660,
            "w": 495,
            "h": 80,
            "title": "oregonstate.edu",
            "lines": ["pages, sitemaps, linked documents"],
        },
        {
            "kind": "plain",
            "x": 630,
            "y": 660,
            "w": 230,
            "h": 80,
            "title": "Model providers",
            "lines": ["embedding Model"],
        },
        {
            "kind": "store",
            "x": 895,
            "y": 660,
            "w": 495,
            "h": 80,
            "title": "Store",
            "lines": ["index, run records, usage log;", "read by the Answering Engine throughout"],
        },
    ]
    edges = [
        {
            "style": "call",
            "points": [(1030, 120), (1030, 150)],
            "src": "OWE administrator",
            "dst": "Personal Agent",
            "says": "directs",
        },
        {
            "style": "call",
            "points": [(470, 212), (470, 250)],
            "src": "Host timer",
            "dst": "CLI control surface",
            "label": ["wakes: run"],
            "at": (478, 226),
        },
        {
            "style": "call",
            "points": [(1030, 212), (1030, 250)],
            "src": "Personal Agent",
            "dst": "CLI control surface",
            "label": ["by hand: any command"],
            "at": (1038, 226),
        },
        {
            "style": "call",
            "points": [(215, 286), (215, 370)],
            "src": "CLI control surface",
            "dst": names[0],
            "label": ["starts a run"],
            "at": (207, 340),
            "anchor": "end",
        },
    ]
    edges += step_arrows(names, 427)
    edges += [
        {
            "style": "call",
            "points": [(215, 485), (215, 505)],
            "src": names[0],
            "dst": "Crawler",
            "says": "runs its Tool",
        },
        {
            "style": "call",
            "points": [(215, 557), (215, 660)],
            "src": "Crawler",
            "dst": "oregonstate.edu",
            "label": ["fetches sitemaps", "and pages"],
            "at": (223, 595),
        },
        {
            "style": "call",
            "points": [(480, 485), (480, 660)],
            "src": names[1],
            "dst": "oregonstate.edu",
            "label": ["fetches linked", "documents"],
            "at": (488, 595),
        },
        {
            "style": "call",
            "points": [(705, 485), (705, 505)],
            "src": names[2],
            "dst": "Chunker",
            "says": "runs its Tool",
        },
        {
            "style": "call",
            "points": [(805, 485), (805, 660)],
            "src": names[2],
            "dst": "Model providers",
            "label": ["embeds"],
            "at": (797, 595),
            "anchor": "end",
        },
        {
            "style": "open",
            "points": [(845, 485), (845, 660)],
            "src": names[2],
            "dst": "Model providers",
            "label": ["context notes: only", "if the test set needs"],
            "at": (853, 595),
        },
        {
            "style": "data",
            "points": [(1050, 485), (1050, 660)],
            "src": names[3],
            "dst": "Store",
            "label": ["one transaction", "per page"],
            "at": (1058, 595),
        },
        {
            "style": "data",
            "points": [(1275, 485), (1275, 660)],
            "src": names[4],
            "dst": "Store",
            "label": ["writes the run", "record and usage"],
            "at": (1283, 595),
        },
    ]
    return {
        "name": "AST-2-Index-Builder",
        "title": "Index Builder: AST and workflow",
        "subtitle": "The Competency that the host's timer or an "
        "administrator runs: one run, then exit. Design "
        "Brief, 2026-12-15.",
        "width": 1500,
        "height": 915,
        "key_y": 790,
        "boundaries": [
            {
                "x": 60,
                "y": 235,
                "w": 1380,
                "h": 390,
                "fill": "#EEF8F1",
                "stroke": "#2E8B57",
                "label": [
                    "Index Builder (Competency): a "
                    "fixed procedure; the stages always "
                    "run in this order"
                ],
                "label_at": (330, 314),
            }
        ],
        "boxes": boxes,
        "edges": edges,
        "notes": [
            {
                "x": 330,
                "y": 334,
                "lines": [
                    "Its Driver, the administrator's "
                    "Agent, chooses the command and the "
                    "scope; the timer wakes it with a fixed command."
                ],
            }
        ],
    }


# -----------------------------------------------------------------------------#
#
# write_figure()
#    Writes one figure's SVG, renders its PNG at twice the size, and
#    writes its transcription.
#
#    Args:
#        fig (dict): The figure.
#        out_dir (Path): Where the outputs go.
#
# -----------------------------------------------------------------------------#


def write_figure(fig: dict, out_dir: Path) -> None:
    svg_path = out_dir / f"{fig['name']}.svg"
    png_path = out_dir / f"{fig['name']}.png"
    svg_path.write_text(render_svg(fig), encoding="utf-8")
    subprocess.run(["rsvg-convert", "-z", "2", "-o", str(png_path), str(svg_path)], check=True)
    md_path = out_dir / f"{fig['name']}.png.md"
    md_path.write_text(transcribe(fig, png_path.name), encoding="utf-8")
    logger.info("wrote %s", png_path.name)


# -----------------------------------------------------------------------------#
#
# main()
#    Main entry point. Draws every figure into ../figures/.
#
# -----------------------------------------------------------------------------#


def main() -> None:
    out_dir = Path(__file__).resolve().parent.parent / "figures"
    out_dir.mkdir(exist_ok=True)
    for fig in (figure_system(), figure_index_builder(), figure_answering_engine()):
        write_figure(fig, out_dir)


if __name__ == "__main__":
    main()

# -----------------------------------------------------------------------------#
# eof#
