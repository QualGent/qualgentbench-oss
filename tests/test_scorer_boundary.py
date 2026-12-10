"""The scorer reads the episode record and the corpus, nothing a harness wrote in its own
format (QUA-3826; docs/episode-record.md, "What the scorer may depend on").

`journey.score_record` decides a journey verdict. Everything it can reach is computed with
the same closure the scorer pin uses (`scorer_closure.Closure`), followed through EVERY
package module. The build fails when that closure

* reaches a transcript parser, an adapter, the MCP tool table or another harness reader
  (`FORBIDDEN_MODULES`), or imports one inside a reached body;
* sits in a module whose own top-level imports name one (a scoring module imports
  nothing that reads a harness's format); or
* holds a string constant naming a tool, a CLI, an MCP server or a harness-written line
  (`forbidden_strings`).

Each check is shown to fail when a forbidden import or name is added.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from scorer_closure import SRC, Closure, _module_path, _record_imports, _strip_docstrings

#: The scorer's entry point.
SCORER_ENTRY = (("journey", "score_record"),)

#: Package modules (and module packages) the scorer may never reach: they read a
#: harness's own output format or name its tools.
FORBIDDEN_MODULES = (
    "transcript",            # the transcript parser
    "adapters",              # every adapter and the translators
    "interactions",          # the MCP tool table and the adb command classifier
    "bugs",                  # transcript stream readers (`_ordered_stream`, ...)
    "contamination",         # a gate on the raw transcript (QUA-3827), not scoring
    "submission",            # the agent-facing findings contract writer side
    "episode_runner",
    "session",
    "mcp_meter",
    "adb_meter",
)
#: ... except these names, which are corpus vocabulary, not a harness format.
ALLOWED_SYMBOLS = {
    ("submission", "FILENAME"),          # the findings file name in the brief
    ("submission", "LIVENESS_MODES"),    # the corpus's liveness oracle modes
}

#: Every package module.
_ALL_MODULES = tuple(sorted(
    ".".join(p.relative_to(SRC).with_suffix("").parts).removesuffix(".__init__")
    for p in SRC.rglob("*.py")))


def _forbidden(module: str) -> bool:
    return any(module == f or module.startswith(f + ".") for f in FORBIDDEN_MODULES)


def scorer_closure(sources: dict[str, str] | None = None) -> Closure:
    return Closure(sources=sources, scoring=_ALL_MODULES, entry_points=SCORER_ENTRY)


def reached_violations(closure: Closure) -> list[str]:
    """Closure items that live in a forbidden module, and forbidden imports inside a
    reached body."""
    out = []
    items = closure.items()
    for (mod, name), nodes in sorted(items.items()):
        if _forbidden(mod) and (mod, name) not in ALLOWED_SYMBOLS:
            out.append(f"reaches {mod}.{name}")
        m = closure.module(mod)
        for node in nodes:
            for n in ast.walk(node):
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    table: dict = {}
                    _record_imports([n], table, mod, m.is_pkg, SRC)
                    for imp in table.values():
                        if _forbidden(imp[1]) and (imp[1], imp[2] if len(imp) > 2 else "") \
                                not in ALLOWED_SYMBOLS:
                            out.append(f"{mod}.{name} imports {imp[1]}")
    return out


def module_import_violations(closure: Closure) -> list[str]:
    """Top-level imports of forbidden modules in a module that holds scorer code."""
    out = []
    holders = {mod for (mod, _n), nodes in closure.items().items()
               if any(isinstance(x, (ast.FunctionDef, ast.ClassDef)) for x in nodes)}
    for mod in sorted(holders):
        m = closure.module(mod)
        for alias, imp in sorted(m.imports.items()):
            target = (imp[1], imp[2]) if imp[0] == "attr" else (imp[1], "")
            if _forbidden(imp[1]) and target not in ALLOWED_SYMBOLS:
                out.append(f"{mod} imports {imp[1]} ({alias})")
    return out


def forbidden_strings() -> list[str]:
    """Names the scorer must never spell: every DevLoop MCP tool, every adapter and CLI,
    the MCP server prefix, and the lines a CLI writes into a tool result."""
    from qualgentbench.adapters import REGISTRY
    from qualgentbench.interactions import MCP_TOOL_RULES
    tools = json.loads((Path(__file__).parent / "fixtures" / "devloop_tools.json").read_text())
    names = {t["name"] for t in tools.get("tools", [])} | set(MCP_TOOL_RULES)
    return sorted(names | set(REGISTRY) | {"claude", "codex", "antigravity", "mcp__",
                                            "mobile_", "uiautomator", "[image: source",
                                            "shell cwd was reset", "pretooluse"})


def string_violations(closure: Closure, words: list[str]) -> list[str]:
    out = []
    for (mod, name), nodes in sorted(closure.items().items()):
        for node in nodes:
            stripped = _strip_docstrings(ast.parse(ast.unparse(node)))
            for n in ast.walk(stripped):
                if isinstance(n, ast.Constant) and isinstance(n.value, str):
                    low = n.value.lower()
                    hit = [w for w in words if w.lower() in low]
                    if hit:
                        out.append(f"{mod}.{name}: {n.value[:60]!r} names {hit[0]}")
    return out


def _source(module: str) -> str:
    return _module_path(module, SRC).read_text(encoding="utf-8")


def _with_score_record_line(line: str) -> dict[str, str]:
    """journey.py with one line added at the top of `score_record`'s body."""
    src = _source("journey")
    anchor = "    case = _case_spec(task.bug_spec or {})\n"
    assert src.count(anchor) == 1
    return {"journey": src.replace(anchor, f"    {line}\n" + anchor)}


# ── the boundary holds ──────────────────────────────────────────────────────────────

def test_the_scorer_reaches_no_harness_reader():
    assert reached_violations(scorer_closure()) == []


def test_no_module_holding_scorer_code_imports_a_harness_reader():
    assert module_import_violations(scorer_closure()) == []


def test_the_scorer_names_no_tool_cli_or_harness_line():
    assert string_violations(scorer_closure(), forbidden_strings()) == []


def test_the_closure_covers_the_rules():
    """A sanity check that the walk really follows the scorer."""
    items = set(scorer_closure().items())
    for want in ("score_record", "match_report", "mark_neutral", "_witness",
                 "_oracle_verdict", "record_texts", "record_final_reads_truncated"):
        assert ("journey", want) in items


# ── and it fails when broken ────────────────────────────────────────────────────────

@pytest.mark.parametrize("line", [
    "from .transcript import TranscriptParser; TranscriptParser('')",
    "from .adapters.translate import refused_reply; refused_reply('')",
    "from .interactions import mcp_reads; mcp_reads('x')",
    "from . import bugs; bugs._ordered_stream('', 'mcp')",
    "from .contamination import scan",
])
def test_a_forbidden_import_fails_the_build(line):
    assert reached_violations(scorer_closure(_with_score_record_line(line)))


def test_a_top_level_import_of_a_harness_reader_fails_the_build():
    src = _source("journey")
    anchor = "from . import brief as _brief\n"
    assert src.count(anchor) == 1
    edited = src.replace(anchor, anchor + "from .transcript import TranscriptParser\n")
    assert module_import_violations(scorer_closure({"journey": edited}))


@pytest.mark.parametrize("line", [
    "_tool = 'mobile_tap_and_observe'",
    "_cli = 'codex'",
    "_line = '[Image: source: /x]'",
])
def test_a_tool_or_harness_name_fails_the_build(line):
    closure = scorer_closure(_with_score_record_line(line))
    assert string_violations(closure, forbidden_strings())
