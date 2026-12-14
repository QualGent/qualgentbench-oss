"""Build QA Agent run folders the way the QA Agent's own writers lay them out (QUA-3848 fixture).

No saved QA Agent run folder exists on the machine this was written on, and the ticket
forbids running a real session, so the folders are written by qa-harness's own code:
`notebook.store.Notebook` (run.json, areas.json, tests.json, findings.json, events.jsonl,
summary.json, evidence/) with a `notebook.recorder.Recorder` feeding the recorded steps,
exactly as `notebook/server.py` wires them. Two things are NOT written by qa-harness today
and are this fixture's assumptions (listed in adapters/qa_agent.py, RUN FOLDER FORMAT):

* `calls.jsonl` (seeded only): the Recorder's in-memory calls, one `Recorder.add` record per
  line. qa-harness keeps them in memory only; QUA-3847 decides whether and how they are
  saved. The clean folder has none, as every run folder made today.
* `usage.json`: `hosted/session.py` `Session.save_usage` writes it beside the run in a
  container session; the shape is `usage()`'s, copied here by hand (hosted/ imports the
  container's OpenClaw tooling).

Built from qa-harness main b5b45e91f7cb (QualGent/qa-harness). Run from the bench repo:

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/path/to/qa-harness VIRTUAL_ENV= \\
        uv run python tests/fixtures/qa_agent_run/make_fixture.py

It rewrites tests/fixtures/qa_agent_run/clean and seeded.
"""
import json
import shutil
import tempfile
from pathlib import Path

from notebook import recorder as rec_mod
from notebook.recorder import Recorder
from notebook.store import Notebook

HERE = Path(__file__).parent
PKG = "org.fossify.contacts.debug"
T0 = 1_765_900_000.0  # the run's start, a fixed instant
JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9")


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> float:
        return self.now

    def at(self, s: float) -> None:
        self.now = T0 + s


def screen(*lines: str) -> dict:
    return {"screen": {"package": PKG, "texts": list(lines)}}


def build(out: Path, seeded: bool) -> None:
    clock = Clock()
    rec_mod.time.time = clock  # Recorder.add stamps calls with time.time()
    tmp = Path(tempfile.mkdtemp())
    book = Notebook(tmp, clock=clock)
    book.recorder = Recorder()
    r = book.recorder

    clock.at(4)
    run_id = book.run_open(app="Contacts", build="journey build", platform="android",
                           device="emulator-5556", udid="emulator-5556", minutes=30,
                           brief="Test the Android app Contacts.")["run_id"]
    clock.at(40)
    book.areas_set(run_id, [
        {"name": "Contacts", "goals": [{"goal": "Add a phone number to a contact", "tier": "purpose"}]},
        {"name": "Groups", "goals": [{"goal": "See the contacts in a group", "tier": "data"}]},
    ])

    # explore G1: a test from the recorded calls
    clock.at(60)
    book.task_start(run_id, "explore", goal_ids=["G1"])
    book.record_start(run_id)
    clock.at(62)
    r.add("mobile_launch_app", {"package_id": PKG}, {"text": f"Launched {PKG}"}, False)
    clock.at(65)
    r.add("mobile_observe_screen", {}, screen("Contacts", "Favorites", "Groups", "Alice Example"), False)
    clock.at(70)
    r.add("mobile_tap_and_observe", {"element_text": "Alice Example"},
          {"tapped_element": {"label": "Alice Example"}, **screen("Alice Example", "Phone", "+1 555 0100", "Edit")},
          False)
    clock.at(75)
    r.add("mobile_tap_and_observe", {"element_text": "Edit"},
          {"tapped_element": {"label": "Edit"}, **screen("Edit contact", "Phone", "Save")}, False)
    clock.at(78)
    r.add("mobile_tap_and_observe", {"element_text": "Phone"},
          {"tapped_element": {"label": "Phone"}, **screen("Edit contact", "Phone", "Save")}, False)
    clock.at(80)
    r.add("mobile_type_text", {"text": "555 0199"}, {"text": "Set focused field to: '555 0199'"}, False)
    clock.at(84)
    r.add("mobile_tap_and_observe", {"element_text": "Save"},
          {"tapped_element": {"label": "Save"},
           **screen("Alice Example", "Phone", "+1 555 0100", "555 0199", "Edit")}, False)
    clock.at(95)
    book.test_save(run_id, "G1", "Add a phone number to a contact", None,
                   'the contact shows "555 0199" under "Phone"', preconditions=["Alice Example is a contact"])

    # the replay runner passes it and keeps its screenshot (it talks to DevLoop directly: not recorded)
    clock.at(130)
    book.task_end(run_id)
    book.test_verdict(run_id, "T1", "passed", 'the screen shows "555 0199" under "Phone"', runner=True)
    clock.at(131)
    book.screenshot_add(run_id, "T1", JPEG, "last screen of the replay")

    # explore G2: a finding from the recorded calls
    clock.at(200)
    book.task_start(run_id, "explore", goal_ids=["G2"])
    book.record_start(run_id)
    clock.at(202)
    r.add("mobile_launch_app", {"package_id": PKG}, {"text": f"Launched {PKG}"}, False)
    clock.at(206)
    r.add("mobile_tap_and_observe", {"element_text": "Groups"},
          {"tapped_element": {"label": "Groups"},
           **screen("Groups", "No items found" if seeded else "Family (2)")}, False)
    clock.at(209)
    r.add("mobile_tap_and_observe", {"element_text": "Family"},
          {"text": "Element 'Family' not found. Visible: Groups, No items found"}, True)
    clock.at(212)
    r.add("mobile_app_logs", {"package_id": PKG},
          {"text": "E/AndroidRuntime: java.lang.ArithmeticException: divide by zero"}, False)
    clock.at(220)
    book.finding_save(run_id, "G2", "Groups list is empty", "The group Family is listed",
                      'The Groups tab shows "No items found"', kind="functional", severity="blocks_core")

    # a second finding, which its own check rejects
    clock.at(240)
    book.record_start(run_id)
    clock.at(242)
    r.add("mobile_launch_app", {"package_id": PKG}, {"text": f"Launched {PKG}"}, False)
    clock.at(245)
    r.add("mobile_tap_and_observe", {"element_text": "Favorites"},
          {"tapped_element": {"label": "Favorites"}, **screen("Favorites", "No favorites")}, False)
    clock.at(250)
    book.finding_save(run_id, "G1", "Favorites lost", "Alice Example is a favorite",
                      'Favorites shows "No favorites"', kind="functional", severity="wrong_result")

    if seeded:
        # a check task: F1 reproduces (and gets its bug test), F2 does not
        clock.at(300)
        book.task_start(run_id, "check", ids=["F1", "F2"])
        clock.at(330)
        book.finding_verdict(run_id, "F1", "reproduced", 'the Groups tab shows "No items found"')
        clock.at(360)
        book.finding_verdict(run_id, "F2", "not_reproduced", "Alice Example is under Favorites")
        clock.at(362)
        book.task_end(run_id)
        book.screenshot_add(run_id, "F1", JPEG, "the problem step")

        # after the 30-minute deadline: a test and a screenshot the bench does not count
        clock.at(1850)
        book.record_start(run_id)
        clock.at(1852)
        r.add("mobile_tap_and_observe", {"element_text": "Favorites"},
              {"tapped_element": {"label": "Favorites"}, **screen("Favorites", "No favorites")}, False)
        clock.at(1855)
        book.test_save(run_id, None, "Open Favorites", None, 'the screen shows "No favorites" at the top')
        clock.at(1860)
        book.screenshot_add(run_id, "F1", JPEG, "late")

    clock.at(1900 if seeded else 1500)
    book.run_close(run_id, "Two areas explored.")

    src = tmp / run_id
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    shutil.rmtree(tmp)
    for f in out.glob("*.json*"):  # the notebook writes its folder path into run_open's event
        f.write_text(f.read_text().replace(str(tmp.resolve()), "/work/runs"))
    if seeded:
        with open(out / "calls.jsonl", "w") as f:
            for c in r.calls:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        (out / "usage.json").write_text(json.dumps({
            "agent_sessions": 4,
            "models": {
                "fireworks/accounts/fireworks/models/deepseek-v4p1-flash": {
                    "sessions": 1, "input_tokens": 120000, "cache_read_tokens": 80000, "output_tokens": 9000},
                "fireworks/accounts/fireworks/models/glm-5p3-flash": {
                    "sessions": 3, "input_tokens": 300000, "cache_read_tokens": 200000, "output_tokens": 21000},
            },
            "minutes": 31.7,
        }, indent=1))


if __name__ == "__main__":
    build(HERE / "clean", seeded=False)
    build(HERE / "seeded", seeded=True)
    print("wrote", HERE / "clean", HERE / "seeded")
