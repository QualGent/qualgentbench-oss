"""The exploration track (docs/exploration-track.md, QUA-3846): an outside explorer on one
app build for a fixed time, scored from its episode record. Nothing here changes hunt or
journey scoring.

Modules
    bug_quality        reported bugs against seeded truth (section 3, QUA-3851)
    testcase_quality   test-case quality by neutral replay (section 4, QUA-3852); reads
                       records through `bug_quality.load_episode`, so both scorers void
                       and exclude the same episodes
"""
