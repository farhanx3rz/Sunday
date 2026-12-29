"""Structured 2D/3D Drawing DSL and silent seen()/noted() directive parser for Sunday."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import re
from typing import Any, Dict, List, Optional
import logging
logger = logging.getLogger(__name__)


SUPPORTED_DRAW_OPS = frozenset({
    "ring",
    "frame",
    "arrow",
    "line",
    "curve",
    "label",
    "num",
    "underline",
    "spotlight",
    "sticky",
    "paper",
    "receipt",
    "clipping",
    "check",
    "cross",
    "graph",
    "timeline",
    "target",
    "board",
    "board_add",
    "reference_card",
    "subtitle",
    "figure3d",
    "action_button",
    "followups",
    "erase",
    "move",
    "recolor",
    "scale",
    "highlight",
    "clear",
    "keep_notes_only",
    "transition_topic",
    "scroll_cue",
})

_DRAW_BLOCK_RE = re.compile(r"<<<DRAW\s*(.*?)\s*>>>", re.DOTALL | re.IGNORECASE)
_FIGURE3D_BLOCK_RE = re.compile(r"(?:```[a-zA-Z0-9_-]*\s*)?<<<FIGURE3D\b(.*?)>>>(?:\s*```)?", re.DOTALL | re.IGNORECASE)
_FIG_ATTR_RE = re.compile(r"""(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"']+))""")
_FIG_HEADER_KEYS = frozenset({"id", "title", "headline", "app", "framed", "x", "y", "w", "h", "line"})
_FIG_LEADING_ATTR_RE = re.compile(r"""^\s*(\w+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"';(){}]+))""")
_MEMORY_TAG_RE = re.compile(r"""\b(seen|noted)\(\s*(['"])((?:\\.|(?!\2).)*)\2\s*\)""", re.DOTALL)
_LINE_PREFIX_RE = re.compile(r"(?im)(?:^|(?<=\n))\s*line\s*:?\s*\d+\s*[:.\-]\s*")

SPEECH_FIRST_PROMPT = (
    "You are Sunday in voice-companion mode. Your reply will be spoken aloud via TTS. "
    "Sound warm, natural, and conversational — like talking with a sharp, helpful friend. "
    "Match your length naturally to the question: quick questions and casual banter get crisp, effortless replies, "
    "while deeper questions get a clear, well-paced spoken explanation without rambling. "
    "When visually teaching or explaining screen content with <<<DRAW ... >>>, adapt your spoken length to the topic: "
    "speak 2–3 crisp sentences for quick answers, 3–5 sentences for structured breakdowns, or 5–7 unhurried 1-sentence-per-`line` beats for complex multi-board topics, "
    "so each spoken sentence explains ONLY the exact concept beat currently being highlighted or drawn on screen. "
    "NEVER write or speak 'line: 0:', 'line: 1:', or JSON keys in your spoken text — `line` belongs ONLY inside <<<DRAW ... >>> JSON. "
    "Never narrate UI chrome ('I can see your screen...', 'Your sidebar shows...', 'On the left...') and never end with passive filler questions like 'Want me to explain...?'. "
    "Use natural spoken phrasing with zero markdown, zero bullet lists, zero emojis, "
    "and spell out abbreviations like 'for example' instead of 'e.g.'. "
    "Never read code verbatim; summarize what it does. "
    "If you notice something useful about what the user is doing or prefers, emit silent tags "
    "seen(\"...\") or noted(\"...\") — they are stripped before speech."
)

DRAW_DSL_PROMPT_ADDENDUM = (
    "You can teach, sketch, and annotate directly on the user's screen by emitting <<<DRAW ... >>> JSON objects inline.\n"
    "MANDATORY VISUAL RULE: Whenever the user asks to `draw`, `visualize`, `sketch`, `illustrate`, `model`, `diagram`, `show`, or `explain ... visually` (or asks to understand/explain highlighted text or on-screen content), you MUST emit one or more `<<<DRAW ... >>>` JSON objects inline — never answer with text alone.\n"
    "Emit `<<<DRAW {\"op\":\"clear\"} >>>` before starting a brand-new topic (omit when refining an existing visual).\n"
    "ADAPTIVE MULTI-BOARD & MULTI-STEP VISUALS: When a topic has multiple stages, comparisons, causes/effects, or formulas, pair your `<<<FIGURE3D>>>` model with **1–3 progressive explanation `board`s** (`board` + `board_add` across `line: 0..5`, plus `graph`/`timeline` when quantitative or sequential), OR emit **up to 2 side-by-side `<<<FIGURE3D>>>` models** for before/after or A-vs-B comparisons so every spoken beat reveals the matching visual step.\n"
    "Choose visuals universally based on what makes ANY subject clearest (systems, math, code, articles, science, mechanics, topology, characters, objects):\n"
    "1) **Free-Floating Transparent Studio 3D (`<<<FIGURE3D ... >>>` Live JS Program — PREFERRED for ALL 3D models, mechanisms, anatomy, science, math & objects)** — floats directly on desktop with NO card behind it:\n"
    "   Emit a rich, multi-layered `<<<FIGURE3D ... >>>` JS program instead of static JSON whenever possible (keeping `<<<DRAW {\"op\":\"figure3d\",\"framed\":false,...} >>>` only as fallback). NEVER copy example coordinates or shapes — design every part's proportions, clearances, and positions specifically for the requested subject:\n"
    '   ```text\n'
    '   <<<FIGURE3D id="fig1" title="Subject" x=580 y=230 w=760 h=560\n'
    '   f.beat(0)\n'
    '   // Build the subject-specific shell, internal parts (using `for`-loops or `{ around/copies/mirror }` options inside primitive calls, plus `f.pipe`/`f.blob`/`f.fan`), and f.label(part, "Name")\n'
    '   f.beat(1); f.view({ turn: 24, tilt: 16 })\n'
    '   f.tick((t, dt) => { /* animate moving parts & f.readout({ ... }) */ })\n'
    '   >>>\n'
    '   ```\n'
    "   - **UNIVERSAL 3D DETAIL & CRAFTSMANSHIP STANDARD (MANDATORY FOR EVERY `<<<FIGURE3D>>>` MODEL):**\n"
    "     * **Target 20–55 parts** (using JS `for` loops, `copies`, `around`, `mirror`, `lathe`, `extrude`, `pipe`, `gear`, `fan`, `spring`, `blob`) — NEVER emit a bare 4–8 block sketch.\n"
    "     * **3 mandatory layers of detail** for ANY subject:\n"
    "       1) *Structural Shell & Silhouette (No Floating Rings)*: beveled housings, stepped `lathe` profiles, flanges, brackets, chassis rails, with verified clearance so inner parts never poke through walls. Coaxial/layered assemblies MUST include a solid dark recessed backplate/housing cup (`gunmetal`/`charcoal`) AND continuous radial bridges/struts linking outer shell, intermediate assemblies, and central hub so nothing floats in empty air.\n"
    "       2) *True Working Internals & Multi-Turn Sub-Assemblies*: use JS `for` loops to pack 3–5 closely-spaced wrapped turns per coil/bobbin, meshing gears separated by `r1 + r2` counter-rotating on their own centers (`g1.rot=[0,0,a]; g2.rot=[0,0,-a*(z1/z2)]`, NEVER rotating both inside one group), shafts + bearings + collars, wheel hubs + spokes + brake discs inside rubber tires, cooling fins (`copies`) + copper heatpipes (`f.pipe`) + multi-blade `f.fan` (NEVER use `f.gear` as a fan!), pistons with ring grooves + wrist pin + crank webs + downward-pointing poppet valves with stems & `f.spring` coils, or layered organic lobes/vessels (`f.blob` + `f.pipe`).\n"
    "       3) *Micro-Details & High-Contrast Studio Materials*: perimeter bolt/rivet rings (`around`), ribbed fins (`copies`), stepped trim bezels, ports/connectors, and rich studio material contrast (dark `gunmetal`/`charcoal` frame + bright `steel`/`aluminum`/`chrome` + warm `copper`/`brass`/`gold` + vivid `paint:crimson`/`paint:cobalt`/`paint:amber` + subtle `glow:cyan`/`glow:amber` accents — never flat monochrome grey).\n"
    "   - **JS `figure()` API (`f`):** `+Y` up, `+Z` toward viewer, `+X` right, keep within `[-1.5, 1.5]`; `rot` is in **degrees**.\n"
    "   - **Default Axes & Coaxial Alignment:** `cyl`/`cone`/`tube`/`spring`/`lathe` stand along `Y`; `disc`/`gear`/`extrude`/`crankshaft` face `Z`; `torus` lies in `XZ` (axis `Y`). For front-facing coaxial mechanisms (reactors, repulsors, turbines, wheels), set `axis: 'z'` on EVERY `cyl`/`tube`/`torus` so all rings and housings align coaxially! To wrap coils, clamps, or ribs AROUND a ring of radius `R` lying in XY (`axis: 'z'`), pass `around: { count: 10, axis: 'z', radius: R, align: 'tangent' }` where `around.radius` is the BIG main ring radius `R` (e.g. `0.75`) and `torus.r` is the SMALL wrap radius around the ring's tube cross-section (e.g. `0.13`, ~`1.5x` the plasma `tube` — NEVER set `torus.r` equal to `around.radius` or use `count: 1` inside a loop without explicit rotated `pos`!). Do NOT put `cut: 'front'` on `cutaway_block` (already open-front); do NOT use `f.spring` with `around` for radial coils (use slim `f.torus` loops with `around: { ..., align: 'tangent' }`); place `f.visor` centered at the helmet's `[x, y, z]` (not pushed forward by `+r`).\n"
    "   - **Primitives:** `f.box`, `f.cyl`, `f.cone`, `f.tube`, `f.sphere` (`dome:true`), `f.torus`, `f.disc`, `f.capsule`, `f.wedge`, `f.ellipsoid`, `f.visor`, `f.lathe({ profile:[[r,y],...] })`, `f.extrude({ shape:[[x,y],...] | d:'SVG path', depth })`, `f.pipe({ points, r })`, `f.arrow(points, { r })`, `f.spring({ r, h, coils })`, `f.gear({ teeth, r, w, hole })`, `f.helix({ r, h, coils, strands, rungs })`, `f.torus_knot({ r, tube, p, q })`, `f.mobius({ r, w, d, twists })`, `f.shell({ r, thick })`, `f.blob({ balls, sticks, blend })` (SDF metaballs for organic forms), `f.poly({ r, faces })`, `f.surface((u,v)=>[x,y,z], { u, v })`, `f.group((f)=>{...})`, `cutaway_block`, `crankshaft`.\n"
    "   - **Modifiers (properties INSIDE a primitive call, e.g. `f.cyl({ r: 0.03, h: 0.1, around: { count: 12, axis: 'z', radius: 0.9 } })`):** `at`/`pos`, `rot`, `axis`, `from`/`to`, `thick` (Solidify wall thickness), `cut: true` (camera-facing cutaway) or `cut: 'front'|'x'|'-y'`, `bevel`, `copies: { count, step, turn }`, `around: { count, axis, center, radius, align: 'tangent' | 'radial' }`, `mirror: 'x'|'y'|'z'`, `mat`.\n"
    "   - **Beats & Live Kinematics:** `f.beat(0)`, `f.beat(1)` sync parts 1:1 with spoken sentences; `f.label(part, 'Name')`; `f.move(part, { to, rot, secs })`; `f.view({ turn, tilt, zoom, spin })`; `f.readout({ Key: 'Val' })`; **`f.tick((t, dt) => { ... })`** drives ANY real mechanism/physics (`part.pos = [...]`, `part.rot = [...]`, `part.scale`, `part.show`, `part.glow`, `part.color`).\n"
    "   Legacy JSON `figure3d` (`\"framed\": false`) fallback:\n"
    "   Each part in `\"parts\"` MUST use `\"kind\"` (e.g. `{\"kind\":\"tube\",\"r\":1.2,\"h\":0.25,\"mat\":\"titanium\",\"label\":\"Outer Frame\"}`).\n"
    "   Primitives: `box`, `cutaway_block`/`cylinder_block`/`chamber` (open-front U-shaped CAD cross-section with solid walls & bore `inner`), `crank`/`crankshaft` (`crank_r`), `wedge`/`trapezoid` (`top_w`, `top_d`), `ellipsoid`/`egg`, `visor`/`plate`/`shield` (`r`, `h`, `d`, `arc`), `disc`/`coin`, `sphere`, `dome`, `cyl`, `cone`, `torus`, `orbit_ring`, `ring_arc`, `tube`, `capsule`, `gear`, `spring`, `mobius`/`twisted_ribbon` (`r`, `w`, `d`, `twists`: `1` or `-1`/`\"inverted\":true`), `torus_knot`/`knot` (`r`, `tube`, `p`, `q`), `helix`/`dna` (`r`, `h`, `coils`, `strands`, `rungs`), `poly`, `crystal`, `blob`, `pipe`, `arrow` (`points`). Supports `size:[w,h,d]` OR `w,h,d`.\n"
    "   Materials (`mat`): `'paint:<tone>'`, `'gloss:<tone>'`, `'matte:<tone>'`, `'glow:<tone>'`, `'steel'`, `'chrome'`, `'titanium'`, `'aluminum'`, `'copper'`, `'brass'`, `'gold'`, `'iron'`, `'glass'`, `'water'`, `'rubber'`, `'wood'`, `'ceramic'`. Tones: `crimson`, `scarlet`, `red`, `maroon`, `gold`, `brass`, `silver`, `gunmetal`, `titanium`, `navy`, `cobalt`, `sky`, `cyan`, `mint`, `green`, `orange`, `amber`, `cream`, `ivory`, `skin`, `black`, `charcoal`.\n"
    "   Properties: `pos`, `from`/`to`, `axis` (`'x'|'y'|'z'|'-x'|'-y'|'-z'|[x,y,z]`), `rot`, `scale`, `r`, `top`, `top_w`, `top_d`, `h`, `w`, `d`, `bevel`, `inner`, `tube`, `arc`, `teeth`, `coils`, `wire`, `faces`, `twists`, `inverted`, `strands`, `rungs`, `p`, `q`, `points`, `closed`, `cut` (`\"front\"`|`\"half\"`|`\"right\"`|`\"top\"`), `mirror` (`'x'|'y'|'z'`), `around` (`{\"count\":N,\"radius\":R,\"axis\":\"z\",\"arc\":360}` — always pass `radius` or non-zero `pos` offset so copies ring the axis instead of stacking at `[0,0,0]`), `radial_count`/`radial_radius`/`radial_axis`, `orbit_radius`/`orbit_speed`/`orbit_tilt`/`orbit_phase`, `motion` (`crank_shaft`|`crank_piston`|`crank_rod`|`valve_intake`|`valve_exhaust`|`spark_flash`|`spin`|`spin_y`|`spin_x`|`spin_z`|`reciprocate`|`rod_oscillate`|`bob`|`pulse`), `crank_center`, `crank_r`, `rod_len`, `piston_offset`, `phase`, `label`, `line`, `build_delay_ms` (use `d`/`thickness` ~0.15–0.3 for flat `gear` thickness).\n"
    "   ADAPTIVE GEOMETRY & MOTION RULES (CHANGES ACCORDING TO THE REQUEST):\n"
    "   - **Coordinate & Clearance Grounding:** Right-handed 3D space: `+Y` is up, `+Z` faces the viewer, `+X` is right; keep the entire assembly within `[-1.5, 1.5]` on each axis. Use `from`/`to` endpoints for ALL connecting parts (rods, struts, pipes, cables, linkages, beams, arms) instead of guessing `pos` + `rot` + `h`. Verify clearances so inner/moving parts fit cleanly inside outer bores/housings without protruding through walls, and use at most ONE upright `cutaway_block` (facing `+Z`, never stacked or rotated sideways) when showing a cross-section.\n"
    "   - **Adaptive Geometry & Detail:** Sculpt 14–28 connected, overlapping parts tailored specifically to the requested subject's real silhouette, proportions, internal layers, and materials (flanged housings, recessed cores, curved/wrapped brackets, radial struts, limbs, fins, or exact mathematical surfaces) — never reuse a generic 4-part ring-and-cube placeholder.\n"
    "   - **Adaptive Motion Rule:** Match `motion` strictly to real physical behavior of each part — use `\"spin\"`/`\"spin_y\"`/`\"spin_x\"` ONLY on parts that physically rotate (gears, turbine blades, propellers, wheels, rotors, planets); NEVER put `spin` on static housings, bezels, or seated energy cores (use `\"pulse\"` for glowing cores/signals, `\"bob\"` for hovering elements, or omit `motion` for stationary assemblies).\n"
    "   4 UNIVERSAL 3D STRUCTURAL ARCHETYPES:\n"
    "   - **Articulated Figures, Creatures & Vehicles:** Build 16–28 connected, overlapping parts with ZERO air gaps; use `\"mirror\":\"x\"` with `+x` coords for bilateral symmetry, `from`/`to` capsules for limbs/struts, tapered `wedge`/`ellipsoid`/`visor`/`disc` silhouettes.\n"
    "   - **Coaxial, Radial & Cutaway Mechanisms (engines, turbines, reactors, optics, cells):** Orient front-facing `+Z` (`\"axis\":\"z\"`, `\"rot\":[0,0,0]`, NEVER sideways); layer a solid dark recessed backplate/housing cup (`gunmetal`/`charcoal`) behind stepped machined `tube` bezels (never fat balloon toruses), a recessed glowing plasma `torus` ring (`r` ~0.75, `tube` ~0.07–0.09, `glow:cyan`), multi-turn wrapped `copper` coil `torus` loops (use a `for` loop of 3–4 closely-spaced `f.torus({ r: 0.13, tube: 0.024, rot: [0, 0, k * 4], around: { count: 10, axis: 'z', radius: 0.75, align: 'tangent' } })` — `torus.r` MUST be small ~0.13 while `around.radius` is the big ring radius ~0.75!), continuous radial `titanium`/`steel` retaining bridges (`align: 'radial'`) spanning from the outer bezel to the center hub, perimeter bolt rings, and a recessed multi-layer core behind crisp `glass` with `\"pulse\"` `glow:*` (static housing & seated core, NO `spin` unless it is a rotor/blade). **NEVER put `gear` parts on electromagnetic/plasma reactors (such as an Arc Reactor)** — reserve `gear` strictly for mechanical gearboxes, clocks, or geared engines.\n"
    "   - **Orbital, Atomic & Multi-Body Systems:** Pair a central core (`\"line\":0`) with thin `orbit_ring` tracks (`r`, `tube:0.015`, `\"axis\": \"y\"`) and Keplerian `orbit_radius`/`orbit_speed`/`orbit_phase` bodies synced across `line:0, 1, 2`. Label ALL canonical components using `\"label\"` (up to 12 labels — e.g., for a Solar System include the Sun and ALL 8 planets: Mercury, Venus, Earth, Mars, Jupiter, Saturn, Uranus, Neptune; never omit outer bodies) and orient planetary rings horizontally (`\"axis\": \"y\"`, `\"rot\":[0.34, 0, 0.14]`).\n"
    "   - **Topological, Mathematical & Helical Forms:** Use exact primitives (`mobius`, `torus_knot`, `helix`/`dna`). **1:1 Geometry-Speech Consistency Rule:** never approximate twisted/knotted/helical shapes with plain rings, and never describe features aloud that contradict your emitted 3D geometry.\n"
    "   - **In-Place Progressive Cutaway & Multi-Board Pairing (Engines, Pumps, Turbines, Mechanisms):** Whenever the user asks `how X works` or `show the working of X` for a 3D mechanism, emit a focused `figure3d` (`\"framed\": false`, `\"x\":580,\"y\":230,\"w\":760,\"h\":560`) that builds **in place** across `f.beat(0..3)` / `line: 0..4` synced 1:1 with spoken narration. When the explanation has multiple stages, equations, data/energy flows, or comparisons, also pair it with **1–2 progressive explanation `board`s** (`board` + `board_add` across `line: 1..5`, or `graph`/`timeline`) so each spoken sentence reveals both the 3D step and the structured breakdown.\n"
    "     For reciprocating engines/pumps, use `cutaway_block` (`w: 1.1, h: 1.3, d: 1.0, inner: 0.42`, NO opaque inner liner covering the bore!), piston (`cyl` with `r: 0.39` matching the `0.42` bore + 2 thin ring `torus`es, `motion:\"crank_piston\"`), `crank_rod` connecting rod (`r: 0.055`, `motion:\"crank_rod\"`), `crankshaft` (`pos: crank_center`, `motion:\"crank_shaft\"`), rear flywheel (`disc`/`gear` at `z: -0.55` BEHIND the block — NEVER at `+z` blocking the front cutaway!), cylinder head + intake/exhaust `pipe` manifolds + downward-flared poppet valves with stems & `f.spring` coils + central `ceramic` spark plug + compact combustion glow (`motion:\"spark_flash\"`), and oil sump pan at bottom (all sharing identical `crank_center`, `crank_r`, `rod_len`). If adding cylinder cooling fins, use annular `tube`/`torus` rings around the block — NEVER floating horizontal `box` bars above the head.\n"
    "   REFERENCE PHOTO PAIRING: Only when sculpting a standalone real-world/fictional object without a multi-beat working cutaway, you may emit ONE side-by-side Polaroid `reference_card` (`photo_query` = concise 2–4 word Wikipedia article title). Place standalone `figure3d` centered (`\"x\":580,\"y\":230,\"w\":760,\"h\":560`).\n"
    '   <<<DRAW {"op":"reference_card","id":"ref1","x":1110,"y":325,"w":295,"h":350,"title":"Subject","subtitle":"Reference","photo_query":"Concise Wikipedia query","facts":["Key structural detail 1","Key structural detail 2"],"accent":"sky"} >>>\n'
    "2) **Framed 3D Studio Card (`figure3d` with `\"framed\": true`)** — layered technical diagrams with `app`, `headline`, and dot-leader `callouts`.\n"
    "3) **Screen-Grounded Multi-Board Teaching (`highlight` + `board`/`board_add` + `graph`/`timeline`)** — for ANY screen question, code, math, article, or concept explanation:\n"
    "   - Emit `highlight` (`x`,`y`,`w`,`h`,`tone`,`line:N`) or `underline`/`ring`/`check`/`cross` directly over exact `rect=[x,y,w,h]` lines in `[ACTIVE SCREEN MAP]`, and ALWAYS include `\"target_text\": \"exact phrase\"` from the screen text on `highlight`/`underline`/`ring` so coordinates stay pixel-locked.\n"
    "   - Adapt visual depth to the topic: emit 1 centered `board` (`x=730, y=260`) for simple topics, 2 balanced boards (`x=482` and `x=978`, `y=260`), or 3 balanced boards (`x=242`, `x=730`, `x=1218` at `y=260`, or in `calm_board_slots` when annotating screen content) for complex multi-step topics (`box`, `arrow` with optional `bidirectional:true`/`curve:true`/`label`, `table` for 2x2/grid matrices `{\"kind\":\"table\",\"x\":20,\"y\":68,\"w\":270,\"h\":168,\"colHeaders\":[\"Col 1\",\"Col 2\"],\"rowHeaders\":[\"Row 1\",\"Row 2\"],\"cells\":[[{\"text\":\"3, 3\",\"highlight\":\"blue\"},{\"text\":\"1, 4\"}],[{\"text\":\"4, 1\"},{\"text\":\"2, 2\",\"highlight\":\"coral\"}]]}`, `tree`, `circle`/`ring`, `squiggle`, `callout`, `text`).\n"
    "   - For embedded page diagrams/charts/trees/layers visible in the screenshot + `[ACTIVE SCREEN MAP]`, emit page-anchored `ring` ovals (`\"shape\":\"ellipse\"`) around key numbers/nodes, OR shaded `frame`/`spotlight` region boxes with `\"replace_group\":\"stage_highlight\"` so each spoken beat cleanly swaps the active highlighted region.\n"
    "   - For multi-topic scrollable pages, emit `<<<DRAW {\"op\":\"scroll_cue\",\"id\":\"sc1\",\"line\":N,\"label\":\"Scroll to topic 2\",\"x\":1320,\"y\":860} >>>` at the end of the topic.\n"
    "   - Sentence N (`0, 1, 2...`) unlocks `line: N` on screen — speak ONLY the concept beat currently shown.\n"
    '   <<<DRAW {"op":"highlight","id":"h1","line":0,"target_text":"exact phrase from screen","x":420,"y":260,"w":380,"h":28,"tone":"sky"} >>>\n'
    '   <<<DRAW {"op":"board","id":"b1","line":0,"x":482,"y":260,"w":440,"h":340,"app":"guide","headline":"1. Core Model","elements":[]} >>>\n'
    '   <<<DRAW {"op":"board_add","board_id":"b1","line":1,"elements":[{"kind":"box","x":40,"y":96,"w":155,"h":56,"label":"Input","fill":"blue","stroke":"cobalt"},{"kind":"arrow","from":[198,124],"to":[254,124],"tone":"cobalt"},{"kind":"box","x":258,"y":96,"w":155,"h":56,"label":"Output","fill":"mint","stroke":"mint"}]} >>>\n'
    '   <<<DRAW {"op":"board","id":"b2","line":2,"x":978,"y":260,"w":440,"h":340,"app":"guide","headline":"2. Step-by-Step Flow","elements":[]} >>>\n'
    '   <<<DRAW {"op":"board_add","board_id":"b2","line":3,"elements":[{"kind":"box","x":40,"y":96,"w":165,"h":56,"label":"Stage A","fill":"cream","stroke":"amber"},{"kind":"arrow","from":[208,124],"to":[254,124],"tone":"amber"},{"kind":"box","x":258,"y":96,"w":155,"h":56,"label":"Stage B","fill":"mint","stroke":"mint"}]} >>>\n'
    "4) **Post-Turn Follow-Up Chips** — at the end of every visual teaching turn, emit ONE `followups` op with 3 concise, contextual next-step prompts:\n"
    '   <<<DRAW {"op":"followups","items":["Show all four cylinders firing","Quiz me on the four strokes","Show how power reaches the wheels"]} >>>\n'
    "5) **Clear** — emit `<<<DRAW {\"op\":\"clear\"} >>>` when asked to clear or dismiss drawings.\n"
    "Keep speech sentences crisp and synced 1-to-1 with `line: N` visuals on the 1920x1080 display."
)


@dataclass
class ParsedDirectives:
    clean_spoken_text: str
    draw_ops: List[Dict[str, Any]] = field(default_factory=list)
    seen_items: List[str] = field(default_factory=list)
    noted_items: List[str] = field(default_factory=list)


def _normalize_draw_op(item: Dict[str, Any]) -> Dict[str, Any]:
    op_obj = dict(item)
    op_name = str(op_obj.get("op") or "").strip().lower()
    op_obj["op"] = op_name
    if op_name == "figure3d":
        if isinstance(op_obj.get("code"), str) and op_obj["code"].strip():
            return op_obj
        raw_parts = op_obj.get("parts")
        if not isinstance(raw_parts, list) or len(raw_parts) == 0:
            for alias in ("elements", "shapes", "components"):
                cand = op_obj.get(alias)
                if isinstance(cand, list) and len(cand) > 0:
                    raw_parts = cand
                    break
        if isinstance(raw_parts, list):
            norm_parts: List[Any] = []
            for pt in raw_parts:
                if isinstance(pt, dict):
                    pt_copy = dict(pt)
                    if not pt_copy.get("kind"):
                        pt_copy["kind"] = str(
                            pt_copy.get("shape") or pt_copy.get("type") or pt_copy.get("primitive") or "box"
                        ).strip().lower()
                    norm_parts.append(pt_copy)
                else:
                    norm_parts.append(pt)
            op_obj["parts"] = norm_parts
    return op_obj


def _parse_draw_payload(raw_body: str) -> List[Dict[str, Any]]:
    text = (raw_body or "").strip()
    if not text:
        return []
    ops: List[Dict[str, Any]] = []
    # Try whole payload as JSON object or JSON list first
    try:
        parsed = json.loads(text)
        candidates = parsed if isinstance(parsed, list) else [parsed]
        for item in candidates:
            if isinstance(item, dict) and str(item.get("op") or "").strip().lower() in SUPPORTED_DRAW_OPS:
                ops.append(_normalize_draw_op(item))
        if ops:
            return ops
    except Exception as exc:
        logger.debug("Ignored error in _parse_draw_payload: %s", exc)

    # Hybrid <<<DRAW {"op":"figure3d",...}\n<js code> >>> support
    lines = text.splitlines()
    if len(lines) >= 2 and lines[0].strip().startswith("{"):
        try:
            hdr = json.loads(lines[0].strip().rstrip(","))
            if isinstance(hdr, dict) and str(hdr.get("op") or "").strip().lower() == "figure3d":
                if not hdr.get("code") and not hdr.get("parts"):
                    body_code = "\n".join(lines[1:]).strip()
                    if body_code.startswith("```"):
                        body_code = re.sub(r"^```[a-zA-Z0-9_-]*\s*\r?\n?", "", body_code)
                        body_code = re.sub(r"\r?\n?```\s*$", "", body_code).strip()
                    if body_code:
                        hdr = dict(hdr)
                        hdr["code"] = body_code
                        return [_normalize_draw_op(hdr)]
        except Exception as exc:
            logger.debug("Ignored error in _parse_draw_payload: %s", exc)

    # Fallback: line-by-line JSON objects inside <<<DRAW ... >>>
    for line in lines:
        ln = line.strip().rstrip(",")
        if not ln:
            continue
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict) and str(obj.get("op") or "").strip().lower() in SUPPORTED_DRAW_OPS:
                ops.append(_normalize_draw_op(obj))
        except Exception:
            continue
    return ops


def _split_figure3d_header_and_body(raw_content: str) -> tuple[str, str]:
    rest = raw_content or ""
    header_parts: List[str] = []
    while True:
        m = _FIG_LEADING_ATTR_RE.match(rest)
        if not m or m.group(1).lower() not in _FIG_HEADER_KEYS:
            break
        header_parts.append(m.group(0).strip())
        rest = rest[m.end():]
    stripped_rest = rest.lstrip()
    if not header_parts and stripped_rest.startswith("{"):
        first_nl = stripped_rest.find("\n")
        first_ln = stripped_rest if first_nl == -1 else stripped_rest[:first_nl]
        try:
            hdr_obj = json.loads(first_ln.strip())
            if isinstance(hdr_obj, dict):
                for k in _FIG_HEADER_KEYS:
                    if k in hdr_obj and hdr_obj[k] is not None:
                        val = hdr_obj[k]
                        header_parts.append(f'{k}="{val}"' if isinstance(val, str) else f"{k}={val}")
                rest = "" if first_nl == -1 else stripped_rest[first_nl + 1 :]
        except Exception as exc:
            logger.debug("Ignored error in _split_figure3d_header_and_body: %s", exc)
    return " ".join(header_parts), rest


def _parse_figure3d_block(header: str, body: str) -> Optional[Dict[str, Any]]:
    code = (body or "").strip()
    if code.startswith("```"):
        code = re.sub(r"^```[a-zA-Z0-9_-]*\s*\r?\n?", "", code)
        code = re.sub(r"\r?\n?```\s*$", "", code).strip()
    if not code:
        return None
    op_obj: Dict[str, Any] = {
        "op": "figure3d",
        "id": "fig3d_1",
        "framed": False,
        "x": 580,
        "y": 230,
        "w": 760,
        "h": 560,
        "code": code,
    }
    for m in _FIG_ATTR_RE.finditer(header or ""):
        key = m.group(1).lower()
        val = m.group(2) if m.group(2) is not None else m.group(3) if m.group(3) is not None else m.group(4)
        if val is None:
            continue
        if key in ("id", "title", "headline", "app"):
            op_obj[key] = val
        elif key == "framed":
            op_obj["framed"] = val.strip().lower() in ("true", "1", "yes")
        elif key in ("x", "y", "w", "h", "line"):
            try:
                op_obj[key] = int(float(val))
            except Exception as exc:
                logger.debug("Ignored error in _parse_figure3d_block: %s", exc)
    return op_obj


def extract_directives_from_text(text: str, *, preserve_edge_whitespace: bool = False) -> ParsedDirectives:
    """Extract all <<<FIGURE3D ... >>> / <<<DRAW ... >>> ops and silent seen()/noted() tags, returning TTS-clean text."""
    draw_ops: List[Dict[str, Any]] = []
    seen_items: List[str] = []
    noted_items: List[str] = []
    removed_any = False

    ordered_ops: List[tuple[int, List[Dict[str, Any]]]] = []

    def _collect_figure3d(match: re.Match[str]) -> str:
        nonlocal removed_any
        removed_any = True
        header, body = _split_figure3d_header_and_body(match.group(1) or "")
        fig_op = _parse_figure3d_block(header, body)
        if fig_op is not None:
            ordered_ops.append((match.start(), [fig_op]))
        return "" if preserve_edge_whitespace else " "

    def _collect_draw(match: re.Match[str]) -> str:
        nonlocal removed_any
        removed_any = True
        parsed_ops = _parse_draw_payload(match.group(1))
        if parsed_ops:
            ordered_ops.append((match.start(), parsed_ops))
        return "" if preserve_edge_whitespace else " "

    # Record original positions of FIGURE3D before stripping so draw_ops preserve document order
    fig_positions: List[tuple[int, Dict[str, Any]]] = []
    for m in _FIGURE3D_BLOCK_RE.finditer(text or ""):
        header, body = _split_figure3d_header_and_body(m.group(1) or "")
        fig_op = _parse_figure3d_block(header, body)
        if fig_op is not None:
            fig_positions.append((m.start(), fig_op))
    draw_positions: List[tuple[int, List[Dict[str, Any]]]] = []
    for m in _DRAW_BLOCK_RE.finditer(text or ""):
        parsed_ops = _parse_draw_payload(m.group(1))
        if parsed_ops:
            draw_positions.append((m.start(), parsed_ops))
    for pos, fig_op in fig_positions:
        ordered_ops.append((pos, [fig_op]))
    for pos, dops in draw_positions:
        ordered_ops.append((pos, dops))
    ordered_ops.sort(key=lambda item: item[0])
    for _, chunk_ops in ordered_ops:
        draw_ops.extend(chunk_ops)

    if fig_positions or draw_positions:
        removed_any = True
    repl = "" if preserve_edge_whitespace else " "
    stripped = _FIGURE3D_BLOCK_RE.sub(repl, text or "")
    stripped = _DRAW_BLOCK_RE.sub(repl, stripped)
    stripped_empty = re.sub(r"<<<[^>]{0,120}>>>", "", stripped)
    if stripped_empty != stripped:
        removed_any = True
        stripped = stripped_empty

    def _collect_memory(match: re.Match[str]) -> str:
        nonlocal removed_any
        removed_any = True
        kind = match.group(1).lower()
        val = match.group(3).replace('\\"', '"').replace("\\'", "'").strip()
        if val:
            if kind == "seen":
                seen_items.append(val)
            else:
                noted_items.append(val)
        return "" if preserve_edge_whitespace else " "

    stripped = _MEMORY_TAG_RE.sub(_collect_memory, stripped)
    stripped_lines = _LINE_PREFIX_RE.sub("", stripped)
    if stripped_lines != stripped:
        removed_any = True
        stripped = stripped_lines
    if preserve_edge_whitespace:
        clean_text = re.sub(r" {2,}", " ", stripped) if removed_any else stripped
    else:
        clean_text = re.sub(r"[ \t]{2,}", " ", stripped).strip()
    return ParsedDirectives(
        clean_spoken_text=clean_text,
        draw_ops=draw_ops,
        seen_items=seen_items,
        noted_items=noted_items,
    )


class StreamingDirectiveFilter:
    """Stateful chunk filter that keeps partial <<<DRAW or seen()/noted() tags out of streamed speech."""

    _OPEN_MARKERS = ("<<<FIGURE3D", "<<<figure3d", "<<<DRAW", "<<<draw", "seen(", "noted(")

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, chunk: str) -> ParsedDirectives:
        if not chunk:
            return ParsedDirectives(clean_spoken_text="")
        self._buf += chunk
        return self._drain(final=False)

    def flush(self) -> ParsedDirectives:
        return self._drain(final=True)

    def _drain(self, *, final: bool) -> ParsedDirectives:
        if final:
            buf = self._buf
            low = buf.lower()
            unclosed_idx = max(low.rfind("<<<figure3d"), low.rfind("<<<draw"))
            if unclosed_idx != -1 and ">>>" not in buf[unclosed_idx:]:
                buf = buf + "\n>>>"
            out = extract_directives_from_text(buf, preserve_edge_whitespace=True)
            out.clean_spoken_text = out.clean_spoken_text.rstrip()
            self._buf = ""
            return out

        safe_end = len(self._buf)

        # Hold back from any unclosed <<<DRAW or <<<FIGURE3D block
        draw_idx = max(
            self._buf.rfind("<<<DRAW"),
            self._buf.rfind("<<<draw"),
            self._buf.rfind("<<<FIGURE3D"),
            self._buf.rfind("<<<figure3d"),
        )
        if draw_idx != -1 and ">>>" not in self._buf[draw_idx:]:
            safe_end = min(safe_end, draw_idx)

        # Hold back from any unclosed seen(...) / noted(...)
        for marker in ("seen(", "noted("):
            idx = self._buf.rfind(marker)
            if idx != -1 and ")" not in self._buf[idx:]:
                safe_end = min(safe_end, idx)

        # Hold back potential partial prefix at the very tail (e.g. "<<<DR" or "see")
        if safe_end == len(self._buf):
            max_tail = max(len(m) for m in self._OPEN_MARKERS) - 1
            tail_start = max(0, len(self._buf) - max_tail)
            tail = self._buf[tail_start:]
            for k in range(len(tail)):
                sub = tail[k:]
                if any(m.startswith(sub) for m in self._OPEN_MARKERS):
                    safe_end = min(safe_end, tail_start + k)
                    break

        if safe_end <= 0:
            return ParsedDirectives(clean_spoken_text="")

        ready = self._buf[:safe_end]
        self._buf = self._buf[safe_end:]
        return extract_directives_from_text(ready, preserve_edge_whitespace=True)


_SNAP_DRAW_OPS = frozenset({"highlight", "underline", "ring", "frame", "spotlight", "check", "cross"})
_ANCHOR_TOKEN_RE = re.compile(r"[a-z0-9_]+")
_DEEP_VISUAL_RE = re.compile(
    r"\b(?:"
    r"explain|in\s+depth|deep\s+dive|architectures?|how\s+does|how\s+do|mechanisms?|"
    r"working\s+of|how\s+[^?.!]{1,36}\s+works?|vs\.?|versus|stages?|phases?|cycle|schematics?|blueprints?|"
    r"walk\s+me\s+through|break\s+down|step\s+by\s+step|compare|tradeoffs?|trade-offs?|"
    r"algorithms?|distributed|protocols?|pipelines?|lifecycle|prove|derive|anatomy|full"
    r")\b",
    re.IGNORECASE,
)


def _anchor_tokens(text: str) -> set[str]:
    return set(_ANCHOR_TOKEN_RE.findall((text or "").lower()))


def snap_draw_op_to_screen_context(
    op: Dict[str, Any],
    screen_ctx: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Snap screen-annotation draw ops to 1920x1080 OCR / highlighted rects via text anchors or nearest-line geometry."""
    if not isinstance(op, dict) or not isinstance(screen_ctx, dict):
        return op
    op_name = str(op.get("op") or "").strip().lower()
    if op_name not in _SNAP_DRAW_OPS:
        return op

    if (screen_ctx.get("ocr_items") or screen_ctx.get("highlighted_items")) and not screen_ctx.get("_canvas_normalized"):
        try:
            from sunday.desktop.context_harvester import normalize_screen_ctx_to_canvas_space

            normalize_screen_ctx_to_canvas_space(screen_ctx)
        except Exception as exc:
            logger.debug("Ignored error in snap_draw_op_to_screen_context: %s", exc)

    hl_items = list(screen_ctx.get("highlighted_items") or [])
    src_items = screen_ctx.get("main_content_items") or screen_ctx.get("ocr_items") or []
    all_items = hl_items + [it for it in src_items if it not in hl_items]

    valid_items: List[Dict[str, Any]] = [
        it
        for it in all_items
        if isinstance(it, dict) and isinstance(it.get("rect"), (list, tuple)) and len(it["rect"]) >= 4
    ]
    if not valid_items:
        return op

    hl_ids = {id(it) for it in hl_items if isinstance(it, dict)}
    out = dict(op)

    anchor = str(out.get("target_text") or out.get("match_text") or out.get("quote") or "").strip()
    if not anchor and op_name in {"highlight", "underline"}:
        anchor = str(out.get("text") or "").strip()

    if len(anchor) >= 3:
        anchor_low = " ".join(anchor.lower().split())
        anchor_toks = _anchor_tokens(anchor_low)

        def _score_candidate(cand_text: str, is_hl: bool, span_len: int) -> Optional[tuple]:
            cand_low = " ".join(cand_text.lower().split())
            if not cand_low:
                return None
            exact_eq = 1 if cand_low == anchor_low else 0
            anchor_in_cand = 1 if anchor_low in cand_low else 0
            cand_in_anchor = 1 if (len(cand_low) >= 4 and cand_low in anchor_low) else 0
            cand_toks = _anchor_tokens(cand_low)
            if anchor_toks:
                overlap_n = len(anchor_toks & cand_toks)
                recall = overlap_n / float(len(anchor_toks))
                precision = overlap_n / float(max(1, len(cand_toks)))
            else:
                recall = 1.0 if (anchor_in_cand or cand_in_anchor) else 0.0
                precision = 1.0 if exact_eq else 0.5

            if not (anchor_in_cand or cand_in_anchor or (anchor_toks and recall >= 0.6)):
                return None
            return (
                exact_eq,
                anchor_in_cand,
                round(recall, 4),
                1 if is_hl else 0,
                round(precision, 4),
                -span_len,
                -len(cand_low),
            )

        best_score: Optional[tuple] = None
        best_rect: Optional[List[int]] = None

        for it in valid_items:
            txt = str(it.get("text") or "").strip()
            if not txt:
                continue
            sc = _score_candidate(txt, id(it) in hl_ids, 1)
            if sc is not None and (best_score is None or sc > best_score):
                best_score = sc
                r = it["rect"]
                best_rect = [int(r[0]), int(r[1]), int(r[2]), int(r[3])]

        y_sorted = sorted(valid_items, key=lambda it: (int(it["rect"][1]), int(it["rect"][0])))
        for i in range(len(y_sorted)):
            span: List[Dict[str, Any]] = [y_sorted[i]]
            for step in (1, 2):
                if i + step >= len(y_sorted):
                    break
                prev_r = span[-1]["rect"]
                next_it = y_sorted[i + step]
                next_r = next_it["rect"]
                v_gap = int(next_r[1]) - (int(prev_r[1]) + int(prev_r[3]))
                if not (0 <= v_gap <= 20):
                    break
                span.append(next_it)
                combined_txt = " ".join(str(x.get("text") or "").strip() for x in span if x.get("text"))
                if not combined_txt:
                    continue
                span_hl = all(id(x) in hl_ids for x in span)
                sc = _score_candidate(combined_txt, span_hl, len(span))
                if sc is not None and (best_score is None or sc > best_score):
                    best_score = sc
                    ux = min(int(x["rect"][0]) for x in span)
                    uy = min(int(x["rect"][1]) for x in span)
                    ur = max(int(x["rect"][0]) + int(x["rect"][2]) for x in span)
                    ub = max(int(x["rect"][1]) + int(x["rect"][3]) for x in span)
                    best_rect = [ux, uy, max(1, ur - ux), max(1, ub - uy)]

        if best_rect is not None:
            rx, ry, rw, rh = best_rect
            out["x"] = max(0, rx - 4)
            out["y"] = max(0, ry - 2)
            out["w"] = rw + 8
            out["h"] = rh + 4
            if op_name == "underline":
                out["from"] = [rx, ry + rh + 2]
                out["to"] = [rx + rw, ry + rh + 2]
            return out

    raw_x = out.get("x")
    raw_y = out.get("y")
    if (
        isinstance(raw_x, (int, float))
        and not isinstance(raw_x, bool)
        and isinstance(raw_y, (int, float))
        and not isinstance(raw_y, bool)
    ):
        ox = float(raw_x)
        oy = float(raw_y)
        raw_w = out.get("w")
        raw_h = out.get("h")
        ow = float(raw_w) if isinstance(raw_w, (int, float)) and not isinstance(raw_w, bool) and raw_w > 0 else 180.0
        oh = float(raw_h) if isinstance(raw_h, (int, float)) and not isinstance(raw_h, bool) and raw_h > 0 else 28.0

        # Preserve Vision coordinates for unlabeled rings/frames/spotlights inside detected embedded diagrams
        if op_name in {"ring", "frame", "spotlight"} and not anchor:
            diag_rects = screen_ctx.get("embedded_diagram_rects") or []
            cx_op = ox + ow / 2.0
            cy_op = oy + oh / 2.0
            for dr in diag_rects:
                if isinstance(dr, (list, tuple)) and len(dr) >= 4:
                    dl, dt, dw, dh = float(dr[0]), float(dr[1]), float(dr[2]), float(dr[3])
                    if (dl - 20.0) <= cx_op <= (dl + dw + 20.0) and (dt - 20.0) <= cy_op <= (dt + dh + 20.0):
                        return out

        def _min_dist(rx: float, ry: float, rw: float, rh: float) -> tuple[float, Optional[Dict[str, Any]]]:
            overlapping: List[tuple[int, float, Dict[str, Any]]] = []
            best_non_overlap: Optional[tuple[float, float, Dict[str, Any]]] = None
            rcx = rx + rw / 2.0
            rcy = ry + rh / 2.0
            for it in valid_items:
                ir = it["rect"]
                ix, iy, iw, ih = float(ir[0]), float(ir[1]), float(ir[2]), float(ir[3])
                is_hl = id(it) in hl_ids
                cdist = math.hypot(rcx - (ix + iw / 2.0), rcy - (iy + ih / 2.0))
                if rx < ix + iw and rx + rw > ix and ry < iy + ih and ry + rh > iy:
                    overlapping.append((0 if is_hl else 1, cdist, it))
                else:
                    dx = max(0.0, ix - (rx + rw), rx - (ix + iw))
                    dy = max(0.0, iy - (ry + rh), ry - (iy + ih))
                    edist = math.hypot(dx, dy)
                    wdist = edist * (0.8 if is_hl else 1.0)
                    cand = (wdist, cdist, it)
                    if best_non_overlap is None or (cand[0], cand[1]) < (best_non_overlap[0], best_non_overlap[1]):
                        best_non_overlap = cand
            if overlapping:
                overlapping.sort(key=lambda t: (t[0], t[1]))
                return 0.0, overlapping[0][2]
            if best_non_overlap is not None:
                return best_non_overlap[0], best_non_overlap[2]
            return float("inf"), None

        dist, best_it = _min_dist(ox, oy, ow, oh)
        if dist > 28.0:
            if ox <= 1000.0 and oy <= 1000.0 and ow <= 1000.0 and oh <= 1000.0 and dist > 60.0:
                s_dist, s_it = _min_dist(ox * 1.92, oy * 1.08, ow * 1.92, oh * 1.08)
                if s_dist < 28.0 and s_it is not None:
                    rx, ry, rw, rh = [int(v) for v in s_it["rect"][:4]]
                    out["x"] = max(0, rx - 4)
                    out["y"] = max(0, ry - 2)
                    out["w"] = rw + 8
                    out["h"] = rh + 4
                    if op_name == "underline":
                        out["from"] = [rx, ry + rh + 2]
                        out["to"] = [rx + rw, ry + rh + 2]
                    return out
            if dist <= 48.0 and best_it is not None:
                rx, ry, rw, rh = [int(v) for v in best_it["rect"][:4]]
                out["y"] = max(0, ry - 2)
                out["h"] = max(int(oh), rh + 4)
                h_inter = max(0.0, min(ox + ow, float(rx + rw)) - max(ox, float(rx)))
                h_overlap = h_inter / float(max(1.0, min(ow, float(rw))))
                if h_overlap < 0.30:
                    out["x"] = max(0, rx - 4)
                    out["w"] = rw + 8
                if op_name == "underline":
                    ux = int(out.get("x", ox))
                    uw = int(out.get("w", ow))
                    uy = int(out["y"])
                    uh = int(out["h"])
                    out["from"] = [ux, uy + uh]
                    out["to"] = [ux + uw, uy + uh]
                break_snap = True
            else:
                break_snap = False
        else:
            break_snap = False

        col_x = screen_ctx.get("content_column_x")
        if op_name in {"highlight", "underline"} and isinstance(col_x, (list, tuple)) and len(col_x) >= 2:
            cur_x = float(out.get("x", ox))
            cur_w = float(out.get("w", ow))
            col_l, col_r = float(col_x[0]), float(col_x[1])
            if cur_x < col_r and (cur_x + cur_w) > col_l:
                clamped_l = max(col_l - 6.0, cur_x)
                clamped_r = min(col_r + 6.0, cur_x + cur_w)
                if clamped_r > clamped_l + 24.0:
                    out["x"] = round(clamped_l)
                    out["w"] = round(clamped_r - clamped_l)
                    if op_name == "underline":
                        uy = int(out.get("y", oy))
                        uh = int(out.get("h", oh))
                        out["from"] = [int(out["x"]), uy + uh]
                        out["to"] = [int(out["x"]) + int(out["w"]), uy + uh]

    return out


_STRUCTURED_CREATE_RE = re.compile(r"\b(?:draw|3d|sculpt|model|sketch|illustrate|diagram|render)\b", re.IGNORECASE)


_WALKTHROUGH_RE = re.compile(
    r"\b(?:"
    r"all\s+(?:the\s+)?\d*\s*topics?|explain\s+them\s+all|every\s+(?:topic|section)|"
    r"each\s+(?:topic|section)|walk\s+(?:me\s+)?through\s+(?:all|these|the\s+topics?|this\s+page)|"
    r"go\s+through\s+(?:all|each|\d+)\s+topics?|"
    r"every(?:thing|\s+topic|\s+section|\s+item|\s+part|\s+one)?\s+(?:on|in|of)\s+(?:my|this|the)\s+(?:page|tab|doc|document|article|webpage|site)|"
    r"(?:whole|entire|full)\s+(?:page|article|doc|document|webpage|tab)|"
    r"(?:explain|teach|cover|go\s+over|summarize|summarise|walk\s+(?:me\s+)?through)\s+(?:all|every(?:thing)?)\s+(?:on|in|of)\s+(?:my|this|the)\s+(?:page|tab|doc|document|article)"
    r")\b",
    re.IGNORECASE,
)


def is_multi_topic_screen_walkthrough(message: str, *, scroll_continuation: bool = False) -> bool:
    """Return True when the user is asking for a multi-topic walkthrough across a scrollable page."""
    if scroll_continuation:
        return True
    return bool(_WALKTHROUGH_RE.search(message or ""))


def is_full_page_walkthrough(message: str) -> bool:
    """Return True when the user explicitly asked to walk through an entire page or all topics."""
    return bool(_WALKTHROUGH_RE.search(message or ""))


def classify_visual_depth(
    message: str,
    highlighted_text: str = "",
    screen_map: str = "",
) -> str:
    """Classify visual teaching depth as 'focused', 'structured', or 'deep'."""
    msg = (message or "").strip()
    hl = (highlighted_text or "").strip()
    smap = (screen_map or "").strip()
    words = msg.split()
    has_deep_kw = bool(_DEEP_VISUAL_RE.search(msg))

    if len(hl) >= 260 or (has_deep_kw and (len(words) >= 4 or len(hl) >= 100 or len(smap) >= 700)):
        return "deep"
    if len(words) <= 6 and not has_deep_kw and not _STRUCTURED_CREATE_RE.search(msg) and len(hl) < 80:
        return "focused"
    return "structured"


def build_adaptive_visual_directive(
    depth: str,
    *,
    has_screen: bool = False,
    scroll_continuation: bool = False,
    is_walkthrough: bool = False,
    auto_scroll_approved: bool = False,
) -> str:
    """Build an adaptive visual-teaching directive calibrated to focused, structured, deep, or walkthrough mode."""
    if has_screen and (is_walkthrough or scroll_continuation):
        cont_rule = (
            "- TOPIC TRANSITION: Emit `<<<DRAW {\"op\":\"transition_topic\"} >>>` FIRST (NEVER emit `keep_notes_only`!) so previous topic diagrams and boards subtly fade out and disappear while the new topic draws in cleanly.\n"
            if scroll_continuation
            else "- FIRST SECTION: Emit `<<<DRAW {\"op\":\"clear\"} >>>` once at the start of the walkthrough.\n"
        )
        end_rule = (
            "- Auto-scroll is active: finish explaining the visible topic(s) cleanly and do NOT tell the user to scroll or emit `scroll_cue` — Sunday will scroll down automatically when you finish speaking."
            if auto_scroll_approved
            else "- Finish explaining the visible topic(s) cleanly and concisely so Sunday can ask the user for permission to scroll down and continue automatically (do NOT emit `scroll_cue`)."
        )
        return (
            "[LIVE SCROLL-FOLLOWING PAGE WALKTHROUGH MODE]\n"
            "- Explain ALL complete topic(s) currently visible in `[MAIN VIEWPORT CONTENT]` and the attached screenshot right now (skip any partial tail of an already-explained topic peeking at the top edge after scrolling; NEVER explain off-screen topics ahead of time).\n"
            + cont_rule
            + "- Place all diagrams and boards STRICTLY in free `calm_board_slots` outside `content_column_x` — NEVER cover the central reading column or left sidebar!\n"
            + "- DUAL-VISUAL RICHNESS FOR EVERY TOPIC:\n"
            + "  1) **Relevant Visual Diagram** (in one calm side-margin slot, e.g. `w: 390, h: 430` or floating `<<<FIGURE3D>>>` `w: 390, h: 390, framed: false`): for physical/3D/scientific/spatial subjects (Black Holes, Engines, Molecules, Solar System, Anatomy, Optics, Attractors) emit a rich transparent `<<<FIGURE3D>>>` with labeled parts & live motion (`f.beat`, `f.label`, `f.tick`); for abstract/systems/math/economics/game-theory/code topics emit a dedicated diagram `board` with connected `box`/`circle` nodes, labeled/curved/bidirectional `arrow`s, `table`/`matrix` grids, `tree`, `graph`, or `timeline`.\n"
            + "  2) **Detailed Explanation Board** (in the opposite calm side-margin slot `w: 395, h: 460`, or combined cleanly if only one calm margin is wide enough): MUST contain **5–8 well-spaced elements** built progressively across `line: 0..4` via `board` + `board_add` (`Core Principle / Formula` at top -> `Mechanism / Step-by-Step Flow` or `Key Variables` in middle -> `Concrete Example / Takeaway` at bottom) — NEVER emit a sparse 2-box stub!\n"
            + "  3) **Page-Anchored Ink**: `underline` heading with verbatim `\"target_text\"`, `highlight` 1–2 load-bearing phrases with verbatim `\"target_text\"`, and `ring` ellipses / shaded `frame` (`replace_group: \"diagram_focus\"`) inside `embedded_diagram_rects`.\n"
            + "- **1:1 VOICE-TO-BOARD LINE SYNC RULE (CRITICAL)**:\n"
            + "  * Every walkthrough turn MUST emit BOTH a visual diagram (`<<<FIGURE3D>>>` or diagram `board`) AND a detailed explanation `board` — NEVER emit only bare `highlight`/`underline` without a board!\n"
            + "  * Open the primary `board` and first `highlight`/`underline` on `\"line\": 0` (matching sentence 0), and add diagram/steps via `board_add` / `figure3d` `f.beat(1)` on `\"line\": 1`, `\"line\": 2`, etc.\n"
            + "  * NEVER assign a `\"line\"` number higher than `(number of spoken sentences - 1)` — if you speak 4 sentences (`0, 1, 2, 3`), every `<<<DRAW>>>` op MUST use `\"line\": 0, 1, 2, or 3`.\n"
            + "  * Emit each `<<<DRAW>>>` directive right before or alongside its matching spoken sentence — NEVER dump all boards after the last sentence.\n"
            + "- Speak 4–6 crisp, natural, unhurried sentences (`line: 0..5`), synced 1-to-1 with each drawing beat. NEVER say 'I see you scrolled' — jump straight into explaining the visible topic(s).\n"
            + end_rule
        )

    norm_depth = (depth or "structured").strip().lower()
    if norm_depth == "focused":
        screen_note = (
            " Include `\"target_text\": \"<exact phrase from screen>\"` with exact `x, y, w, h` on screen `highlight`/`underline`/`ring` ops."
            if has_screen
            else ""
        )
        return (
            "[Adaptive Visual Depth: FOCUSED]\n"
            "Emit 1 concise visual (1 compact `board`, a `highlight` + `label`, or 1 clean `figure3d`), "
            "synced across `line: 0..1` alongside 1–3 crisp spoken sentences." + screen_note
        )

    if norm_depth == "deep":
        screen_line = (
            "- Place boards in distinct non-overlapping `calm_board_slots` (never covering highlighted screen content), "
            "AND emit `highlight` ops containing BOTH `\"target_text\": \"<exact phrase from screen>\"` and `x, y, w, h` from `selected_line_rects` / `ocr_text` synced to the matching `line: N`.\n"
            if has_screen
            else "- Place boards at centered non-overlapping columns (`x=242`, `x=730`, `x=1218` at `y=260`) or alongside `<<<FIGURE3D>>>` (the canvas auto-tiles multiple boards and 3D figures without overlap).\n"
        )
        return (
            "[Adaptive Visual Depth: DEEP — MULTI-BOARD & MULTI-STEP VISUAL TEACHING]\n"
            "- Combine a multi-beat `<<<FIGURE3D>>>` (`f.beat(0..3)`) — or 2 side-by-side `<<<FIGURE3D>>>` comparisons — with **2 to 3 progressive explanation `board`s** (`id: \"b1\"`, `\"b2\"`, `\"b3\"`, or `graph`/`timeline`):\n"
            "  * `b1` (`line: 0..1`): Core Mental Model / High-Level Architecture (`board` + `board_add`).\n"
            "  * `b2` (`line: 2..3`): Step-by-Step Mechanism / Execution, Energy, Data, or Math Flow (`board` + `board_add`).\n"
            "  * `b3` or `graph`/`timeline` (`line: 4..5`): Dynamics, Tradeoffs, Edge Cases, or Quantitative Stages.\n"
            "- MANDATORY PROGRESSIVE PACING: Span at least 4 to 6 distinct `line` numbers (`0, 1, 2, 3, 4...`): open each board with `\"elements\": []` (`b1` on `\"line\": 0`, `b2` on `\"line\": 2`, `b3` on `\"line\": 4`) and sketch its boxes/arrows progressively via `board_add` on the next beat (`\"line\": 1`, `\"line\": 3`, `\"line\": 5`) — NEVER dump all diagrams onto `line: 0..2`.\n"
            + screen_line
            + "- Speak 5–7 unhurried sentences (1 spoken sentence per `line: N` beat) so visuals build progressively rather than all at once."
        )

    screen_note = (
        " When referencing `[ACTIVE SCREEN MAP]`, include `\"target_text\": \"<exact phrase from screen>\"` and `x, y, w, h` from `selected_line_rects`/`ocr_text` on `highlight`/`underline` ops."
        if has_screen
        else ""
    )
    return (
        "[Adaptive Visual Depth: STRUCTURED]\n"
        "Emit 2–3 coordinated multi-step visuals (e.g., `<<<FIGURE3D>>>` with `f.beat(0..2)` + 1–2 progressive `board`/`board_add` cards, or screen `highlight`s with `\"target_text\"` + non-overlapping `board`s in `calm_board_slots`), "
        "synced across `line: 0..3` alongside 3–5 spoken sentences." + screen_note
    )
