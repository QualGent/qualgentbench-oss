"""The adjudicator check by the lab of the reporting model (QUA-3835): the model-to-lab
table, the exact test and intervals, the own-lab comparison with the label held fixed,
and the `check --by-lab` output end to end with the word-overlap stand-in (no model call)."""

from __future__ import annotations

import json

import pytest
from test_adjudicator_check import _labels, tasks  # noqa: F401  (fixture)

from qualgentbench import adjudicator_check as chk


@pytest.mark.parametrize(("model", "lab"), [
    ("us.anthropic.claude-opus-5-5", "Anthropic"),
    ("claude-fable-5-2", "Anthropic"),
    ("gpt-6-astra", "OpenAI"),
    ("us.openai.gpt-6-astra", "OpenAI"),
    ("openai.gpt-oss-120b-1:0", "OpenAI"),
    ("us.moonshotai.kimi-k3.1", "Moonshot AI"),
    ("accounts/fireworks/models/glm-5p3-flash", "Zhipu AI"),
    ("accounts/fireworks/models/deepseek-v4p1-flash", "DeepSeek"),
    ("gemini-4-hydrogen-medium", "Google"),
    ("qwen.qwen3-235b-a22b-2507-v1:0", "Alibaba"),
    ("accounts/fireworks/models/qwen3p8-2p4t-a95b", "Alibaba"),
    ("some-new-model", chk.UNKNOWN_LAB),
    (None, chk.UNKNOWN_LAB),
])
def test_model_lab(model, lab):
    assert chk.model_lab(model) == lab


def test_fisher_exact_matches_known_values():
    # The tea-tasting table: 3/4 against 1/4, two-sided p = 0.4857.
    assert chk.fisher_exact(3, 4, 1, 4) == pytest.approx(0.48571, abs=1e-4)
    assert chk.fisher_exact(0, 12, 0, 89) == 1.0
    assert chk.fisher_exact(10, 10, 0, 10) == pytest.approx(1.0825e-5, rel=1e-3)


def test_newcombe_interval_contains_the_difference():
    lo, hi = chk.newcombe(39, 43, 147, 176)
    assert lo < 39 / 43 - 147 / 176 < hi and -0.2 < lo < 0 < hi < 0.2


def test_the_detectable_difference_shrinks_with_the_sample():
    small = chk.detectable_difference(30, 30, 0.5)
    large = chk.detectable_difference(150, 150, 0.5)
    assert small is not None and large is not None and large < small


def _o(label_id, want, got, correct_id=None):
    o = chk.Outcome(label_id, "seeded", want, "defect" if want != chk.NONE else chk.NONE,
                    got=got, got_kind="defect" if got not in (None, chk.NONE) else chk.NONE)
    o.decided = True
    return o


def test_by_lab_compares_own_lab_with_others_with_the_label_fixed():
    outs = [_o("a#0", "d", "d"), _o("a#1", "d", chk.NONE), _o("a#2", chk.NONE, chk.NONE),
            _o("b#0", "d", "d"), _o("b#1", "d", "d"), _o("b#2", chk.NONE, chk.NONE)]
    models = {"a#0": "gpt-6-astra", "a#1": "gpt-6-astra", "a#2": "gpt-6-astra",
              "b#0": "claude-opus-5-5", "b#1": "claude-opus-5-5", "b#2": "claude-opus-5-5"}
    b = chk.by_lab(outs, models, "openai.gpt-oss-120b-1:0")
    assert b["judge_lab"] == "OpenAI" and b["own_lab_measurable"]
    own = b["labs"]["OpenAI"]
    assert own["questions"] == 3 and own["missed"] == 1
    assert own["credit_given_candidate"]["k"] == 1 and own["credit_given_candidate"]["n"] == 2
    assert own["credit_given_none"]["n"] == 1 and own["credit_given_none"]["k"] == 0
    c = b["own_vs_other"]["credit_given_candidate"]
    assert c["difference"] == pytest.approx(-0.5) and 0 < c["fisher_p"] <= 1
    text = chk.render_by_lab(b)
    assert "OpenAI | 3 |" in text and "own vs other, credit_given_candidate" in text


def test_a_judge_whose_lab_wrote_nothing_is_reported_unmeasurable():
    b = chk.by_lab([_o("a#0", "d", "d")], {"a#0": "claude-opus-5-5"},
                   "qwen.qwen3-235b-a22b-2507-v1:0")
    assert b["judge_lab"] == "Alibaba" and not b["own_lab_measurable"]
    assert "own_vs_other" not in b
    assert "cannot be measured" in chk.render_by_lab(b)


def test_check_by_lab_end_to_end_with_the_fake_client(tasks, tmp_path):  # noqa: F811
    labels = _labels()
    manifest = tmp_path / "manifest.jsonl"
    models = {"ep-a": "gpt-6-astra", "ep-b": "us.anthropic.claude-opus-5-5"}
    manifest.write_text("".join(json.dumps({"episode_id": e, "model": m}) + "\n"
                                for e, m in models.items()))
    labels[-1]["model"] = "us.moonshotai.kimi-k3"          # a label line's own model wins
    path = tmp_path / "labels.jsonl"
    path.write_text("".join(json.dumps(x) + "\n" for x in labels))
    out = tmp_path / "s.json"
    chk.main(["check", str(path), "--cache", str(tmp_path / "c.json"), "--ask", "--fake",
              "--by-lab", "--manifest", str(manifest), "--json", str(out)])
    b = json.loads(out.read_text())["by_lab"]
    assert set(b["labs"]) == {"OpenAI", "Anthropic"}         # the aegis clean label is not asked
    assert b["labs"]["OpenAI"]["questions"] == 2 and b["labs"]["Anthropic"]["questions"] == 2
    assert b["judge_lab"] == chk.UNKNOWN_LAB                  # the stand-in has no lab
