"""Build a Crawler run folder the way Qualock's own writers lay it out (QUA-3849 fixture).

Run with Qualock's environment: graph.json from sweep.graph.Graph.save, cases_out.json
through sweep.filing.RunFolderFiling.case, hunt/bugs.json from hunt.Finding asdict, and
bugs.json in record.bugs / behaviours.bugs shapes."""
import json
import sys
from dataclasses import asdict
from pathlib import Path

from qualock.sweep import graph as gr
from qualock.sweep.filing import RunFolderFiling
from qualock.sweep.hunt import Finding

PKG = "org.fossify.contacts.debug"
JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082")


def node(nid, title, texts, step, t, shot=True):
    return gr.Node(id=nid, kind="screen", title=title, texts=texts, variants=[texts],
                   exacts=[f"x{nid}"], simhashes=[1], visits=2, found_s=t, found_step=step,
                   shot=f"shots/{nid}.jpg" if shot else "")


def build(out: Path, seeded: bool):
    out.mkdir(parents=True, exist_ok=True)
    (out / "shots").mkdir(exist_ok=True)
    g = gr.Graph(PKG)
    g.start = "s000"
    g.size = (1080, 2400)
    g.nodes = {
        "s000": node("s000", "Contacts", ["Contacts", "Favorites", "Groups", "Alice Example", "Bob Builder"], 0, 2.1),
        "s001": node("s001", "Alice Example", ["Alice Example", "Phone", "+1 555 0100", "Edit"], 1, 6.4),
        "s002": node("s002", "Edit contact", ["Edit contact", "First name", "Phone", "Save"], 2, 11.0),
        "s003": node("s003", "Groups", ["Groups", "No items found"] if seeded else ["Groups", "Family (2)"], 3, 15.2, shot=False),
    }
    g.edges = {
        ("s000", "k1"): gr.Edge("s000", "k1", "tap", "Alice Example", gr.NAVIGATE, {"s001": 1}, step=1),
        ("s001", "k2"): gr.Edge("s001", "k2", "tap", "Edit", gr.NAVIGATE, {"s002": 1}, step=2),
        ("s002", "k3"): gr.Edge("s002", "k3", "input", "Phone", gr.SAME_SCREEN, {"s002": 1}, step=3, value="555"),
        ("s000", "k4"): gr.Edge("s000", "k4", "tap", "Groups", gr.NAVIGATE, {"s003": 1}, step=3),
    }
    g.issues = ([{"kind": "crash", "node": "s003", "detail": "Contacts closed after tapping Groups",
                  "step": 3, "via": ["s000", "k4"], "t": 15.0}] if seeded else [])
    g.save(out / "graph.json", {"elapsed_s": 300.0, "steps": 4, "screens": 4, "edges": 4,
                                "jev": True, "budget_s": 1200.0, "platform": "android"})
    for n in g.nodes.values():
        if n.shot:
            (out / n.shot).write_bytes(JPEG)
    (out / "cases.json").write_text(json.dumps({"cases": []}))
    (out / "report.html").write_text("<html></html>")
    (out / "behaviours.json").write_text("[]")

    filing = RunFolderFiling(out, "Contacts")
    filing.case({
        "key": "behaviour:add a phone number to a contact", "title": "Add a phone number to a contact",
        "description": "Verifies that a person can add a phone number to a contact.",
        "provenance": "Carried out twice on the device from a cold launch",
        "priority": "High",
        "steps": ["[setup] Start from the app's main view.", "[act] Tap Alice Example",
                  "[act] Tap Edit", "[act] Type 555 0199 into Phone", "[act] Tap Save",
                  "[verify] Verify that 555 0199 is listed under Phone"],
        "step_actions": [], "expected": "555 0199 is listed under Phone", "area": "Contacts",
        "covers": [], "needs": [], "worded": False, "run": out.name, "video": None,
        "keep_video": False, "step_times": []}, None)
    filing.case({
        "key": "behaviour:open the groups tab", "title": "Open the Groups tab",
        "description": "Verifies that a person can open the groups tab.", "provenance": "x",
        "priority": "Medium", "steps": ["[act] Tap Groups", "[verify] Verify that Family (2) is shown"],
        "step_actions": [], "expected": "Family (2) is shown", "area": "Groups", "covers": [],
        "needs": [], "worded": False, "run": out.name, "video": None, "keep_video": False,
        "step_times": []}, None)
    (out / "published.json").write_text(json.dumps({"behaviour:add a phone number to a contact": "x"}))

    recorded = []
    if seeded:
        recorded.append({"id": "bug-1", "title": "Contacts closed after tapping Groups", "kind": "crash",
                         "screen": "Groups", "seen_at_s": 15.0,
                         "script": [{"do": "Launch the app", "action": "launch", "then": "Contacts", "shows": []},
                                    {"do": "Tap Groups", "action": "tap", "target": "Groups", "value": None,
                                     "at": [540, 200], "then": "Groups", "shows": []}],
                         "shot": "shots/s003.jpg", "live": None, "reproduced": True,
                         "repro_saw": "crash", "repro": "bugs/bug-1-repro.mp4"})
        recorded.append({"title": "Add a phone number does not work: 555 0199 was not listed under Phone",
                         "kind": "behaviour", "screen": "Contacts",
                         "script": [{"do": "Tap Alice Example"}, {"do": "Tap Edit"}],
                         "reproduced": "failed in 2 of 2 independent runs",
                         "evidence": ["Phone shows +1 555 0100 only", "Phone shows +1 555 0100 only"]})
    (out / "bugs.json").write_text(json.dumps(recorded, indent=1))

    hunt = out / "hunt"
    (hunt / "shots").mkdir(parents=True, exist_ok=True)
    (hunt / "evidence").mkdir(exist_ok=True)
    found = []
    f = Finding(persona="careful reader", probe="read the counts", screen="s003", screen_title="Groups",
                kind="error_shown", severity="medium", detail="'No items found' shown on Groups after a group was made",
                steps=["Launch the app", "Tap Groups", "Look at the list"], seen=3, tries=3, confirmed=True,
                shot="shots/01-error_shown.png", device_log="evidence/01.log",
                title="Groups list says No items found", expected="The group Family is listed",
                actual="No items found", judged={"real_bug": True})
    if seeded:
        found.append(f)
        (hunt / "shots" / "01-error_shown.png").write_bytes(PNG)
        (hunt / "evidence" / "01.log").write_text(
            "12-16 10:00:01.000 E AndroidRuntime: FATAL EXCEPTION: main\n"
            "12-16 10:00:01.001 E AndroidRuntime: java.lang.ArithmeticException: divide by zero\n")
    u = Finding(persona="rushed commuter", probe="double tap Save", screen="s002", screen_title="Edit contact",
                kind="input_lost", severity="low", detail="the typed phone was gone after a double tap on Save",
                steps=["Launch the app", "Tap Alice Example", "Tap Edit", "Double tap Save"], unverified=True)
    found.append(u)
    doc = {"app": PKG, "platform": "Android", "run": str(out), "verify": {"runs": 3, "must_repeat": 2},
           "foldable": False, "review_themes": [],
           "bugs": [asdict(x) | {"key": x.key} for x in found],
           "not_confirmed": [asdict(Finding(persona="p", probe="q", screen="s000", screen_title="Contacts",
                                            kind="typo", severity="low", detail="x", steps=[]))],
           "rejected_by_judge": []}
    (hunt / "bugs.json").write_text(json.dumps(doc, indent=1))


# usage, from a Qualock checkout:
#   uv run python <this file> <bench>/tests/fixtures/crawler_run
# then set "run" in each hunt/bugs.json to "crawler" (the writer records an absolute path).
# With a Qualock older than QUA-3850 (no Finding.screen_text) also add "screen_text": null to
# every finding, and ["Groups", "No items found", "Contacts", "Favorites"] to the seeded H1.
root = Path(sys.argv[1])
build(root / "clean", seeded=False)
build(root / "seeded", seeded=True)
