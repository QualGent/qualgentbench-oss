"""The proof of a defect that only the picture shows (QUA-3959).

Such a defect changes no text of the view hierarchy, so `derive_journey.py` cannot find a
marker for it. The `bugs:` entry of the case declares where to look instead:

    bugs:
      - id: visual-save-has-trash-icon
        visual: {step: 12, region: [0.0, 0.5, 1.0, 0.62]}

`step` is the 1-based step of `check.steps` after which the picture is taken, and `region`
is [left, top, right, bottom] as fractions of the screen. The defect holds when, in every
trial, the seeded version wrote the defect's `fired` marker, the screens of that step have
the same texts on both versions, at least `MIN_CHANGED` of the pixels in the region differ
between the versions, and at most `MAX_NOISE` differ between two clean trials.

The region is in fractions, but fonts and line breaks are not, so the numbers are measured
on one display only: `DISPLAY`, the size and density of the emulator that derives the corpus
(the lab's derive kind sets the same). Pure functions over PNG bytes: no device here.
No scorer reads any of this. Design: docs/custom-app-cratewise.md.
"""

from __future__ import annotations

import io

from PIL import Image, ImageChops

#: A pixel counts as changed when one of its channels moved by more than this (of 255).
CHANGED_LEVEL = 40
#: The least share of changed pixels in the region, clean against seeded.
MIN_CHANGED = 0.02
#: The largest share of changed pixels in the region between two clean trials.
MAX_NOISE = 0.001
#: Width, height and density of the display on which a proof counts.
DISPLAY = (1280, 2856, 480)

KEY = "visual"


def specs(case: dict) -> dict[str, dict]:
    """{defect id: {step, region}} of the case's `bugs:` entries that declare `visual:`."""
    return {str(b["id"]): b[KEY] for b in case.get("bugs") or []
            if isinstance(b, dict) and KEY in b}


def spec_problems(spec: object, route_steps: int) -> list[str]:
    """Why one `visual:` value is not usable, or []."""
    if not isinstance(spec, dict) or set(spec) != {"step", "region"}:
        return [f"`{KEY}:` must be {{step, region}}, got {spec!r}"]
    found = []
    step, region = spec["step"], spec["region"]
    if not isinstance(step, int) or isinstance(step, bool) or not 1 <= step <= route_steps:
        found.append(f"`{KEY}.step` {step!r} is not a step of the route (1 to {route_steps})")
    if (not isinstance(region, list) or len(region) != 4
            or not all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in region)
            or not (region[0] < region[2] and region[1] < region[3])):
        found.append(f"`{KEY}.region` must be [left, top, right, bottom] as fractions, got {region!r}")
    return found


def _overlap(a: list, b: list) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def size(png: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png)) as im:
        return im.size


def changed_share(a: bytes, b: bytes, region: list) -> float:
    """The share of the region's pixels that differ between two screenshots."""
    crops = []
    for png in (a, b):
        with Image.open(io.BytesIO(png)) as im:
            w, h = im.size
            box = (round(region[0] * w), round(region[1] * h), round(region[2] * w), round(region[3] * h))
            crops.append(im.convert("RGB").crop(box))
    if crops[0].size != crops[1].size:
        raise ValueError(f"screenshots of different sizes: {crops[0].size} and {crops[1].size}")
    bands = ImageChops.difference(*crops).split()
    top = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    changed = sum(top.histogram()[CHANGED_LEVEL + 1:])
    return changed / (top.size[0] * top.size[1])


def judge(wanted: dict[str, dict], clean: list[dict[int, bytes]], seeded: list[dict[int, bytes]],
          diffs: list[list[dict]], fired: list[list[str]], density: int | None) -> tuple[dict, list[str]]:
    """({defect id: what was measured}, problems). One entry per trial in `clean` and
    `seeded` (step -> PNG), in `diffs` (the text difference of the pair, as the derive
    records it) and in `fired` (the markers of the seeded trial)."""
    out: dict[str, dict] = {}
    problems: list[str] = []
    ids = list(wanted)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if wanted[a]["step"] == wanted[b]["step"] and _overlap(wanted[a]["region"], wanted[b]["region"]):
                problems.append(f"visual defects {a} and {b} declare regions that overlap at one step")
    for bug, spec in wanted.items():
        step, region = spec["step"], spec["region"]
        rec = out[bug] = {"step": step, "region": list(region), "changed": [], "noise": [],
                          "display": None, "thresholds": {"level": CHANGED_LEVEL,
                                                          "min_changed": MIN_CHANGED,
                                                          "max_noise": MAX_NOISE}}
        shots = [t.get(step) or b"" for t in [*clean, *seeded]]
        if not all(shots):
            problems.append(f"visual defect {bug}: no screenshot of step {step} in every trial")
            continue
        if len(clean) < 2:
            problems.append(f"visual defect {bug}: one clean trial cannot show that the region is "
                            f"stable; derive with --repeat 3")
        rec["display"] = [*size(shots[0]), density]
        if any((*size(s), density) != DISPLAY for s in shots):
            problems.append(f"visual defect {bug}: measured on a display of {rec['display']}, the "
                            f"corpus display is {list(DISPLAY)}")
            continue
        rec["changed"] = [round(changed_share(c[step], s[step], region), 5) for c, s in zip(clean, seeded)]
        rec["noise"] = [round(changed_share(clean[0][step], c[step], region), 5) for c in clean[1:]]
        for n, markers in enumerate(fired, 1):
            if bug not in markers:
                problems.append(f"visual defect {bug}: no fired marker in seeded trial {n}")
        for n, diff in enumerate(diffs, 1):
            if any(d["step"] == step for d in diff):
                problems.append(f"visual defect {bug}: the texts of step {step} differ in trial {n}; "
                                f"take the picture at a step where only the picture differs")
        if min(rec["changed"]) < MIN_CHANGED:
            problems.append(f"visual defect {bug}: changed share {rec['changed']} in the region, "
                            f"needs {MIN_CHANGED} in every trial")
        if rec["noise"] and max(rec["noise"]) > MAX_NOISE:
            problems.append(f"visual defect {bug}: the clean trials differ by {rec['noise']} in the "
                            f"region, at most {MAX_NOISE} is allowed")
    return out, problems


def apply(row: dict, wanted: dict[str, dict], measured: dict, problems: list[str]) -> None:
    """Put the proof into a judged truth row. `judge_case` reports a display defect without a
    marker; for a visual defect that is by design, and the proof replaces it."""
    no_marker = {f"display bug {bug} has no marker" for bug in wanted}
    row["problems"] = [p for p in row["problems"] if p not in no_marker] + problems
    row["agrees"] = not row["problems"]
    for side in row["side"]:
        if side["bug"] in wanted:
            side["visible_steps"] = [wanted[side["bug"]]["step"]]
    row[KEY] = measured
