"""Build the codex model catalog the bench supplies for GPT-6.3 Astra on Bedrock (QUA-3897).

Writes `src/qualgentbench/data/codex-model-catalogs/gpt-6.3-astra.json`, which
`CodexCliAdapter` hands to codex as `model_catalog_json` for `us.openai.gpt-6.3-astra` and
`global.openai.gpt-6.3-astra` only.

Why: the lab kind pins codex-cli 0.156.1, whose built-in Bedrock catalog has GPT-6 Astra but
not GPT-6.3 Astra (added upstream in openai/codex 219674a394, released in rust-v0.177.4).
Without an entry codex runs the model on fallback metadata: no apply_patch tool, no
reasoning settings, the generic prompt.

Input: openai/codex (Apache-2.0) `codex-rs/models-manager/models.json` at tag rust-v0.177.4,
for example
    gh api 'repos/openai/codex/contents/codex-rs/models-manager/models.json?ref=rust-v0.177.4' \
        -H 'Accept: application/vnd.github.raw' > models-0.177.4.json
    python3 scripts/build_codex_model_catalog.py models-0.177.4.json \
        src/qualgentbench/data/codex-model-catalogs/gpt-6.3-astra.json

Where every value comes from:
1. The upstream `gpt-6.3-astra` entry, as is, for every field codex 0.156.1 parses.
2. Dropped, because codex 0.156.1's `ModelInfo` / `ModelMessages` has no such field (it
   would ignore them): see MODELINFO_156 / MESSAGES_156 below. Two experimental tool names
   0.156.1 does not act on are dropped from `experimental_supported_tools`.
3. Upstream 0.177.4's own Bedrock-runtime rules for this model
   (`codex-rs/model-provider/src/amazon_bedrock/catalog.rs`, `runtime_catalog.rs`):
   visibility, no availability notice or upgrade, no speed or service tiers, no
   `persistent` effort, no audio input, text-only web search, the routed slug and name,
   and the priority formula.
4. codex 0.156.1's Bedrock rules, as it applies them to its own GPT-6 Astra entry
   (same files at rust-v0.156.1): `use_responses_lite` false, `tool_mode` unset, no
   `ultra` effort, multi-agent v1, no search tool. Upstream's 6.3 and 6.0 entries carry
   the same source values for these fields, so 6.3 gets the treatment 0.156.1 gives 6.0.
"""

import copy
import json
import sys

with open(sys.argv[1]) as fh:
    src = json.load(fh)
raw = next(m for m in src["models"] if m["slug"] == "gpt-6.3-astra")

# Fields of ModelInfo / ModelMessages in codex 0.156.1 (codex-rs/protocol/src/openai_models.rs).
MODELINFO_156 = {
    "guardian", "slug", "display_name", "description", "default_reasoning_level",
    "supported_reasoning_levels", "shell_type", "visibility", "supported_in_api", "priority",
    "additional_speed_tiers", "service_tiers", "default_service_tier",
    "available_access_programs", "availability_nux", "upgrade", "model_messages",
    "include_skills_usage_instructions", "include_plugin_usage_instructions",
    "include_apps_usage_instructions", "supports_reasoning_summary_parameter",
    "default_reasoning_summary", "support_verbosity", "default_verbosity",
    "apply_patch_tool_type", "web_search_tool_type", "truncation_policy",
    "supports_image_detail_original", "context_window", "max_context_window",
    "auto_compact_token_limit", "comp_hash", "effective_context_window_percent",
    "experimental_supported_tools", "input_modalities", "supports_search_tool",
    "supports_experimental_context", "use_responses_lite", "supports_reasoning_effort_updates",
    "node_repl_auto_review_required", "node_repl_disabled", "auto_review_model_override",
    "model_specialty", "tool_mode", "multi_agent_version", "multi_agent_reasoning_effort",
}
MESSAGES_156 = {
    "persistent_instructions", "tools", "instructions_template", "instructions_variables",
    "approvals", "collaboration_modes", "auto_review", "permissions", "multi_agent",
    "token_budget", "guardian_v2", "confirmation_policies",
}
# Experimental tool names codex 0.156.1 acts on (core/src/tools/spec_plan.rs).
TOOLS_156 = {"request_user_input_async", "send_user_message_async",
             "send_message_to_user_async", "clock", "test_sync_tool"}

dropped = {}
base = {}
for k, v in raw.items():
    if k in MODELINFO_156:
        base[k] = copy.deepcopy(v)
    else:
        dropped[k] = v
mm = base["model_messages"]
for k in list(mm):
    if k not in MESSAGES_156:
        dropped["model_messages." + k] = mm.pop(k)
tools = [t for t in base["experimental_supported_tools"] if t in TOOLS_156]
dropped["experimental_supported_tools(values)"] = [
    t for t in base["experimental_supported_tools"] if t not in TOOLS_156]
base["experimental_supported_tools"] = tools

# Upstream 0.177.4 Bedrock rules (catalog.rs bedrock_model, normalize_bundled_bedrock_catalog,
# normalize_bedrock_catalog incl. remove_persistent_effort and the 6.3 audio rule).
base["visibility"] = "list"
base["availability_nux"] = None
base["upgrade"] = None
base["additional_speed_tiers"] = []
base["service_tiers"] = []
base["default_service_tier"] = None
base["supported_reasoning_levels"] = [
    l for l in base["supported_reasoning_levels"] if l["effort"] != "persistent"]
if base.get("default_reasoning_level") == "persistent":
    base["default_reasoning_level"] = None
base["input_modalities"] = [m for m in base["input_modalities"] if m != "audio"]
base["web_search_tool_type"] = "text"
# codex 0.156.1 Bedrock rules, as it applies them to its own GPT-6 Astra (catalog.rs
# bedrock_model, normalize_bedrock_catalog; runtime_catalog.rs): upstream's 6.3 and 6.0
# entries carry the same source values for these fields.
base["use_responses_lite"] = False
base["tool_mode"] = None
base["supported_reasoning_levels"] = [
    l for l in base["supported_reasoning_levels"] if l["effort"] != "ultra"]
base["multi_agent_version"] = "v1"
base["supports_search_tool"] = False

N_RUNTIME_BASE_MODELS_0177 = 11  # runtime_catalog.rs base models at rust-v0.177.4
models = []
for prefix, label, rp in (("global.", "Global", 0), ("us.", "US cross-region", 1)):
    m = copy.deepcopy(base)
    m["slug"] = f"{prefix}openai.gpt-6.3-astra"
    m["display_name"] = f"GPT-6.3 Astra ({label})"
    m["priority"] = rp * N_RUNTIME_BASE_MODELS_0177 + 0
    models.append(m)

with open(sys.argv[2], "w") as fh:
    json.dump({"models": models}, fh, indent=2, sort_keys=True)
    fh.write("\n")
short = {k: v if not isinstance(v, (str, dict)) or len(json.dumps(v)) < 120
         else f"<{len(json.dumps(v))} chars>" for k, v in dropped.items()}
print("dropped (not parsed by codex 0.156.1):", json.dumps(short, indent=1))
