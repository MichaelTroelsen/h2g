"""Which pass asks for room in each format-limited table, what it gets, and
what it is refused -- per song, over the corpus, with the shipped presets.

    python table_ledger.py <sid_dir> [-o ledger.md] [--json ledger.json]
                           [--songs A.sid B.sid] [--jobs N]
    python table_ledger.py --sites        # every decline site found, and its rule
    python table_ledger.py --audit        # sites the registry no longer matches

Goattracker's limits: 255 rows each of wave, pulse and speed table, 64 filter
rows, 208 patterns, 63 instruments, 254 entries an orderlist, and 256 packed
bytes a pattern. When one is reached a pass drops what it was asked to write,
and about a third of the places that do so log nothing.

**The converter is not edited and its output does not change.** This tool
imports its own copy of `h2g` through a loader (`_Loader`) that rewrites the
syntax tree on the way in:

- *Declines.* Every comparison, `min(...)` and `[:room]` slice whose one side
  is a capacity is wrapped so it reports itself. A capacity is found by
  following the limit constants (`LIMITS`) through assignments, arithmetic and
  call arguments, so a function handed `budget` or `room` is seen although it
  names no limit, and a new pass is seen without being registered. The answer
  the converter gets back is the one it would have computed. `NOT_DECLINES`
  names the matches that are not a refusal, each with its reason; `BLIND` the
  refusals this cannot see.
- *Grants.* The functions that run the passes (`ORCHESTRATORS`) report the
  sizes of their tables after every statement. A change is credited to the
  function the statement called, or, where it calls none
  (`wave_entries + sky.entries`), to the one its operand came from.

A conversion builds a song several times (reserves, retries, trial presets,
second players). Only what lies on the path of the bytes that ship is counted:
the path is followed back from the finished file by content (`_Resolver`), and
refusals inside a build that was thrown away are reported apart.

**Reading the figures.** `granted` is the net number of rows on that path, so
the grants of a table add up to its size in the finished song. Each step is a
difference between two sizes that were read, and where the last one read is not
the finished file's, or `songview.parse_sng` reads another size than the
converter's own parser, the song is reported as a mismatch. `refused` is the
largest single request refused, in rows, and `short` the fewest further rows
that would have let one of the refused requests through. `asked` is granted
plus the largest refusal, a lower bound: a pass that gives up at its first
refusal never says what the rest would have cost.
"""

from __future__ import annotations

import argparse
import ast
import functools
import hashlib
import importlib.abc
import importlib.machinery
import json
import re
import sys
import types
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

HERE = Path(__file__).resolve().parent
PACKAGE = "h2g"

TABLES = ("wave", "pulse", "filter", "speed", "patterns", "instr", "order")
SIZES = {"wave": 255, "pulse": 255, "filter": 64, "speed": 255,
         "patterns": 208, "instr": 63, "order": 255}

# The converter's names for the format's limits, and the table each is about.
# "table" is any of the three 255-row ones; `_table_of` says which.
LIMITS = {
    "GT_MAX_TABLELEN": "table", "GT_MAX_FILT": "filter",
    "MAX_PATTERNS": "patterns", "_SONG_MAX_PATTERNS": "patterns",
    "_MAX_PATT": "patterns",
    "GT_MAX_INSTR": "instr", "GT_MAX_INSTRUMENTS": "instr",
    "GT_TEMPO_INSTRUMENT": "instr", "_MAX_RECORDS": "instr",
    "TEMPO_DUTY_MAX_CLONE": "instr", "_MAX_SONG_INSTRUMENTS": "instr",
    "MAX_INSTRUMENTS": "instr",
    "MAX_TRACK_LEN": "order", "GT_MAX_SONG_LEN": "order",
    "_MAX_ORDERLIST": "order",
    "PACKED_PATTERN_LIMIT": "packed",
    "GT_MAX_ROWS": "rows", "GT_MAX_PATTERN_ROWS": "rows",
}
# Functions whose value is a limit.
LIMIT_CALLS = {"clone_number_ceiling": "instr", "command_floor": "patterns"}
# A bare number compared with a len(): the table is the number's.
LITERALS = {208: "patterns", 254: "order", 255: "table"}

# An orderlist byte below the first command byte is a pattern number: the
# comparison asks what the byte is, not whether there is room.
_BYTE_NAMES = {"b", "entry", "t", "p"}

# (file, function, regex on the expression): why the match is not a refusal.
NOT_DECLINES: Dict[Tuple[str, str, str], str] = {
    ("goatwriter/arpeggio.py", "fill", ".*"): "walks frames up to a tick",
    ("goatwriter/build.py", "_build_sng", r"ceiling < GT_MAX_INSTRUMENTS"):
        "chooses a log line",
    ("goatwriter/build.py", "_build_sng", r"len\(filter_entries\) <= GT_MAX_FILT"):
        "assertion",
    ("goatwriter/counter_fall.py", "alternation_asks",
     r"cost (<=|>) cap|min\(room, ALTERNATION_ROWS\)"):
        "the pass's own share, ALTERNATION_ROWS; `cost > room` is the refusal",
    ("goatwriter/filters.py", "_filter_entries_once", r"min\(room, .*"):
        "sizes a fair share; the length test after it refuses",
    ("goatwriter/instruments.py", "_instruments_used", r"available > .*"):
        "the log line of the min() above it",
    ("goatwriter/note_passes.py", "_past_table_drum_block", ".*"): "reads a block",
    ("goatwriter/pulse_carry.py", "_choose", r"used - rows .*"):
        "one candidate of the search `used > room` opens",
    ("goatwriter/pulse_dwell.py", "lay_dwelling_loops", r"len\(tracks\) .*"):
        "bounds the walk, not a table",
    ("goatwriter/pulse_dwell.py", "fits", ".*"): "tries every cut of a lap",
    ("goatwriter/pulse_dwell.py", "_cut_lap", ".*"): "tries every cut of a lap",
    ("goatwriter/pulse_dwell_cover.py", "cover_table", r"(?!len\(best\) <= room$).*"):
        "improves a cover until it fits; the last test refuses",
    ("goatwriter/lo_run.py", "_loops", r"loop.size.*"): "tries every loop",
    ("goatwriter/lo_run.py", "_write_run", r"_packs.*"):
        "cuts a pattern until it packs",
    ("goatwriter/pulse_dwell_ticks.py", "offer", ".*"): "tries every join",
    ("goatwriter/pulse_dwell_ticks.py", "packs", ".*"): "tries every join",
    ("goatwriter/pulse_dwell_ticks.py", "_dwell_song", r"_packs.*"):
        "cuts a pattern until it packs",
    ("goatwriter/pulse_recut.py", "fit", ".*"): "tries every cut of a lap",
    ("goatwriter/vibrato_resync.py", "_vr_join", ".*"): "tries every join",
    ("goatwriter/wavetable.py", "_sweep_with_rise", r"(?!len\(left\)|min\(n, budget).*"):
        "walks play calls",
    ("goatwriter/wavetable.py", "_drum_entries", r"min\(steps, held\)"):
        "the note's own length",
    ("goatwriter/wavetable.py", "_entered_record_block", ".*"): "reads a block",
    ("patterns.py", "compact_orderlist", ".*"):
        "merges patterns until the orderlist fits",
    ("patterns.py", "split_subtune", r"len\(group\[v\]\).*"):
        "finds the voices to split; the test on the parts refuses",
    ("patterns.py", "fits", r"len\(out\) < MAX_TRACK_LEN"): "tries every cut",
    ("patterns.py", "reindex_tracks", r"len\(.*"):
        "tries a shorter spelling; `longest <` refuses",
    ("patterns.py", "_schedule_period", ".*"): "looks for a period",
    ("prev_class_firstwave.py", "prev_class_firstwave", r"len\(.*"):
        "reuses emptied numbers after the slice above has refused",
    ("patterns.py", "_walk_triangle_group", ".*"): "bounds a pattern number",
    ("goatwriter/row_schedule.py", "_fits", ".*"):
        "halves the pattern where it does not pack",
    ("goatwriter/pulse_dwell_laps.py", "priced", ".*"):
        "prices one candidate of the search",
}

# Tests that refuse for room without naming a capacity: (file, function,
# expression) -> (table, True where a true test refuses).
EXTRA_SITES: Dict[Tuple[str, str, str], Tuple[str, bool]] = {
    ("goatwriter/pulse_lap.py", "lay_spare_laps", "not free"): ("patterns", True),
}

# Where the constant is one of the 255-row tables and neither the file nor
# the expression says which.
TABLE_OVERRIDES: Dict[Tuple[str, str, str], str] = {
    ("goatwriter/lo_run.py", "_share_room", r"n <= room"): "pulse",
    ("goatwriter/note_rise.py", "fitting", r"min\(kmax, room\)"): "speed",
    ("goatwriter/tri_loop.py", "_loop_pass", r"len\(stbl\).*"): "speed",
    ("goatwriter/triangle_swing.py", "speed", ".*"): "speed",
    ("goatwriter/skydive.py", "row_of", ".*"): "speed",
    ("goatwriter/vibrato_speed.py", "exact_speed_pass", r"len\(grown\).*"): "speed",
    ("goatwriter/lfo_wave.py", "lfo_phase_pointers", ".*"): "wave",
    ("patterns.py", "_build_raw_pattern_cmdtable", ".*"): "wave",
}

# Requests counted in something other than rows, patterns, instruments or
# orderlist entries: (file, function) -> the unit.
UNITS = {("regrid_passes.py", "_loop_passes"): "laps"}

# Refusals for lack of room that no comparison in the source shows.
BLIND: List[Tuple[str, str]] = [
    ("goatwriter/row_gatetimer.py _rg_split_plays",
     "`zip(wanting, free)` stops at the shorter list: plays left without a "
     "pattern number are not compared with anything"),
    ("goatwriter/pulse_dwell.py lay_dwelling_loops",
     "the search returns no plan at all where every candidate passes the "
     "pattern limit; the candidates are seen, the plan's size is not"),
    ("goatwriter/*: passes that place all their blocks or none",
     "a refusal says what the whole asked for, not which note lost"),
    ("caps chosen in the code: ALTERNATION_ROWS, TWO_STAGE_CHAIN_MAX, "
     "FINE_LOOP_MAX_ROWS, LO_FOLD_MAX_ROWS, MAX_CLOCK_CLASSES, "
     "MAX_SUBTUNE_PARTS, EARLY_MAX_CLONES",
     "a pass that limits itself below the table's room asks for less; what it "
     "left out is not a refusal here"),
    ("presets.json",
     "a key kept off a song because it did not fit is never asked for: the "
     "pass does not run"),
    ("goatwriter/primitives.py _speed_index and its three copies",
     "a refused speed row is reported by the helper, and the caller's "
     "program falls back to another shape that is not reported as smaller"),
    ("alternatives",
     "a pass that tries a long program, then a short one, is refused the "
     "first and granted the second; both are listed and nothing says they "
     "were the same request"),
]

# The functions that run the passes, by file.
ORCHESTRATORS = {
    "convert.py": {"convert", "_convert_with_carry_room", "_append_players",
                   "best_level", "_append_level", "_assemble", "_build",
                   "_build_sng"},
    "goatwriter/build.py": {"build_sng", "_build_sng_split", "_build_sng"},
}
# The wavetable's own layout, watched to split its rows by what they are for.
LAYOUT = ("goatwriter/wavetable.py", "_wavetable_layout_once")
LAYOUT_PARTS = {"range(lead)": "spare lead records", "range(n)": "record programs",
                "arps or []": "chord and phase pointers", "clones or []":
                "tempo-duty clones", "jobs": "phase clones and tie blocks",
                "attack_holds or []": "attack holds", "cut_records or []":
                "cut-note programs"}
# Frames in which a request is only tried: `_wavetable_layout`'s search for a
# reserve, the comparisons of two blocks, and the passes `convert` runs early to
# learn what they will need.
PROBE_FRAMES = {("goatwriter/wavetable.py", "trial"),
                ("goatwriter/build.py", "distinct"),
                ("goatwriter/build.py", "block"),
                ("goatwriter/build.py", "many"),
                ("convert.py", "_rows"),
                ("past_table_wave.py", "wave_rows_short"),
                ("goatwriter/tri_loop.py", "loop_reserve"),
                ("regrid_passes.py", "pass_tracks")}

# The name each table's list goes by in an orchestrator.
WATCHED = {"wave_entries": "wave", "pulse_entries": "pulse",
           "filter_entries": "filter", "table": "speed",
           "speed_table": "speed", "patterns": "patterns",
           "new_patterns": "patterns", "tracks": "order",
           "written_instr": "instr"}


# --- finding the sites ----------------------------------------------------

class Site(NamedTuple):
    file: str
    func: str
    line: int
    expr: str
    table: str
    shape: str              # compare, min, slice or extra
    skip: Optional[str]     # why it is not a refusal, or None

    @property
    def key(self) -> str:
        return f"{self.file}:{self.func}: {self.expr}"


def _name(node: ast.AST) -> Optional[str]:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def _own_nodes(scope: ast.AST) -> Iterable[ast.AST]:
    """The nodes of `scope` outside the functions defined in it."""
    todo = list(ast.iter_child_nodes(scope))[::-1]
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, ast.FunctionDef):
            todo += list(ast.iter_child_nodes(node))[::-1]


class _Source:
    """Every module of the package, with each function's capacity names."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.trees: Dict[str, ast.Module] = {}
        self.defs: Dict[str, List[Tuple[str, ast.FunctionDef]]] = defaultdict(list)
        self.params: Dict[int, Dict[str, str]] = defaultdict(dict)
        self.assigns: Dict[int, List[Tuple[ast.expr, ast.expr]]] = {}
        self.calls: Dict[int, List[ast.Call]] = {}
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            self.trees[rel] = tree
            for node in ast.walk(tree):
                for child in ast.iter_child_nodes(node):
                    child._up = node            # type: ignore[attr-defined]
                if isinstance(node, ast.FunctionDef):
                    self.defs[node.name].append((rel, node))
                    self._read(node)
        self._spread()

    def _read(self, func: ast.FunctionDef) -> None:
        pairs: List[Tuple[ast.expr, ast.expr]] = []
        calls: List[ast.Call] = []
        for node in _own_nodes(func):
            if isinstance(node, ast.Call):
                calls.append(node)
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if (isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple)
                        and len(target.elts) == len(node.value.elts)):
                    pairs += zip(target.elts, node.value.elts)
                else:
                    pairs.append((target, node.value))
        self.assigns[id(func)] = pairs
        self.calls[id(func)] = calls

    @staticmethod
    def _within(node: ast.AST) -> List[ast.FunctionDef]:
        out = []
        at: Optional[ast.AST] = node
        while at is not None:
            if isinstance(at, ast.FunctionDef):
                out.append(at)
            at = getattr(at, "_up", None)
        return out

    def capacity(self, node: ast.AST, env: Dict[str, str]) -> Optional[str]:
        """The table `node`'s value is a capacity of, or None."""
        name = _name(node)
        if name in LIMITS:
            return LIMITS[name]
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.BinOp):
            return self.capacity(node.left, env) or self.capacity(node.right, env)
        if isinstance(node, ast.IfExp):
            return self.capacity(node.body, env) or self.capacity(node.orelse, env)
        if isinstance(node, ast.Call):
            called = _name(node.func)
            if called in LIMIT_CALLS:
                return LIMIT_CALLS[called]
            if called in ("min", "max"):
                for arg in node.args:
                    got = self.capacity(arg, env)
                    if got:
                        return got
        return None

    def env(self, scope: ast.AST) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for func in reversed(self._within(scope)):
            out.update(self.params.get(id(func), {}))
            for _ in range(2):
                for at, value in self.assigns[id(func)]:
                    got = self.capacity(value, out)
                    if got and isinstance(at, ast.Name):
                        out[at.id] = got
        return out

    def scopes(self, tree: ast.Module) -> Iterable[ast.FunctionDef]:
        return (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef))

    def _spread(self) -> None:
        """Mark the parameters a capacity is passed to, until none is new."""
        changed = True
        while changed:
            changed = False
            for tree in self.trees.values():
                for func in self.scopes(tree):
                    env = self.env(func)
                    args = func.args.args
                    defaults = func.args.defaults
                    told = list(zip(args[len(args) - len(defaults):], defaults))
                    told += [(a, d) for a, d in zip(func.args.kwonlyargs,
                                                    func.args.kw_defaults) if d]
                    for arg, value in told:
                        changed |= self._mark(func, arg.arg,
                                              self.capacity(value, {}))
                    for node in self.calls[id(func)]:
                        changed |= self._pass_on(node, env)

    def _mark(self, func: ast.FunctionDef, name: str, got: Optional[str]) -> bool:
        if not got or name in self.params[id(func)]:
            return False
        self.params[id(func)][name] = got
        return True

    def _pass_on(self, call: ast.Call, env: Dict[str, str]) -> bool:
        changed = False
        for _file, func in self.defs.get(_name(call.func) or "", ()):
            names = [a.arg for a in func.args.posonlyargs + func.args.args]
            if names[:1] == ["self"]:
                names = names[1:]
            given = list(zip(names, call.args))
            given += [(k.arg, k.value) for k in call.keywords if k.arg]
            for name, value in given:
                changed |= self._mark(func, name, self.capacity(value, env))
        return changed

    # The sites of one function.
    def sites(self, rel: str, func: ast.FunctionDef
              ) -> Iterable[Tuple[ast.AST, Site]]:
        env = self.env(func)
        for node in _own_nodes(func):
            shape, kind = self._match(node, env)
            text = ast.unparse(node) if shape else ""
            if not shape and isinstance(node, (ast.UnaryOp, ast.Compare, ast.Name)):
                got = EXTRA_SITES.get((rel, func.name, ast.unparse(node)))
                if got:
                    shape, kind, text = "extra", got[0], ast.unparse(node)
            if shape:
                assert kind is not None
                yield node, Site(rel, func.name, node.lineno, text,
                                 _table_of(rel, func.name, text, kind), shape,
                                 self._reason(rel, func.name, node, text))

    def _match(self, node: ast.AST, env: Dict[str, str]
               ) -> Tuple[Optional[str], Optional[str]]:
        if (isinstance(node, ast.Compare) and len(node.ops) == 1
                and isinstance(node.ops[0], (ast.Lt, ast.LtE, ast.Gt, ast.GtE))):
            left, right = node.left, node.comparators[0]
            got = self.capacity(left, env) or self.capacity(right, env)
            if not got and "len(" in ast.unparse(left) and isinstance(
                    right, ast.Constant) and right.value in LITERALS:
                got = LITERALS[right.value]
            return ("compare", got) if got else (None, None)
        if (isinstance(node, ast.Call) and _name(node.func) == "min"
                and len(node.args) == 2 and not node.keywords
                and not any(isinstance(a, ast.Starred) for a in node.args)):
            caps = [self.capacity(a, env) for a in node.args]
            if sum(c is not None for c in caps) == 1:
                return "min", caps[0] or caps[1]
        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                and isinstance(node.slice, ast.Slice) and node.slice.lower is None
                and node.slice.step is None and node.slice.upper is not None):
            got = self.capacity(node.slice.upper, env)
            if got:
                return "slice", got
        return None, None

    def _reason(self, rel: str, func: str, node: ast.AST, text: str
                ) -> Optional[str]:
        for (file, name, pattern), why in NOT_DECLINES.items():
            if file == rel and name == func and re.fullmatch(pattern, text):
                return why
        if isinstance(node, ast.Compare):
            for side in (node.left, node.comparators[0]):
                if (isinstance(side, ast.Name) and side.id in _BYTE_NAMES
                        or isinstance(side, ast.Subscript)
                        and _name(side.value) in ("track", "new_track")):
                    return "asks what an orderlist byte is"
        return None


def _table_of(rel: str, func: str, text: str, kind: str) -> str:
    for (file, name, pattern), table in TABLE_OVERRIDES.items():
        if file == rel and name == func and re.fullmatch(pattern, text):
            return table
    if kind != "table":
        return kind
    if re.search(r"speed|stbl|tables\[3\]", text) or func.endswith("speed_index"):
        return "speed"
    stem = rel.rsplit("/", 1)[-1]
    if stem.startswith(("pulse", "lo_fold", "lo_phase", "tri_clock")) \
            or "tables[1]" in text:
        return "pulse"
    return "wave"


def all_sites(root: Path = HERE / PACKAGE) -> List[Site]:
    source = _Source(root)
    return [site for rel, tree in source.trees.items()
            for func in source.scopes(tree)
            for _node, site in source.sites(rel, func)]


def audit(root: Path = HERE / PACKAGE) -> List[str]:
    """Registry entries that match nothing in the source any more."""
    source = _Source(root)
    seen = [s for rel, tree in source.trees.items()
            for func in source.scopes(tree)
            for _n, s in source.sites(rel, func)]
    lost = []
    for label, table in (("NOT_DECLINES", NOT_DECLINES),
                         ("TABLE_OVERRIDES", TABLE_OVERRIDES)):
        for file, func, pattern in table:
            if not any(s.file == file and s.func == func
                       and re.fullmatch(pattern, s.expr) for s in seen):
                lost.append(f"{label}: {file} {func} {pattern}")
    for file, func, text in EXTRA_SITES:
        if not any((s.file, s.func, s.expr) == (file, func, text) for s in seen):
            lost.append(f"EXTRA_SITES: {file} {func} {text}")
    for file, names in ORCHESTRATORS.items():
        have = {f.name for f in source.scopes(source.trees[file])}
        lost += [f"ORCHESTRATORS: {file} {n}" for n in sorted(names - have)]
    return lost


# --- rewriting the package on import --------------------------------------

_HOOK = "__table_ledger__"


def _call(method: str, *args: ast.expr) -> ast.Call:
    return ast.Call(ast.Attribute(ast.Name(_HOOK, ast.Load()), method, ast.Load()),
                    list(args), [])


def _thunk(node: ast.expr) -> ast.Lambda:
    return ast.Lambda(ast.arguments([], [], None, [], [], None, []), node)


def _terms(node: ast.expr) -> Tuple[ast.expr, int]:
    """The leftmost term of a sum -- what the table already holds -- and the
    constants taken off the sum (`at + len(rows) - 1` counts from `at - 1`)."""
    off = 0
    while isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub)):
        right = node.right
        if isinstance(node.op, ast.Sub) and isinstance(right, ast.Constant) \
                and isinstance(right.value, int):
            off += right.value
        node = node.left
    return node, off


class _Rewrite(ast.NodeTransformer):
    def __init__(self, recorder: "Recorder", source: _Source, rel: str) -> None:
        self.rec = recorder
        self.marks: Dict[int, int] = {}
        self.source = source
        self.rel = rel
        for func in source.scopes(source.trees[rel]):
            for node, site in source.sites(rel, func):
                if site.skip is None:
                    self.marks[id(node)] = recorder.add_site(site)
        self.limited = {k: source.env(f)
                        for f in source.scopes(source.trees[rel])
                        for k in [id(f)]}
        self.env: Dict[str, str] = {}

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        outer, self.env = self.env, self.limited[id(node)]
        watched = node.name in ORCHESTRATORS.get(self.rel, ())
        layout = (self.rel, node.name) == LAYOUT
        if watched or layout:
            node.body = self._watched(node.body, layout, [])
        node.body = [self.visit(s) for s in node.body]
        if watched or layout:
            node.decorator_list.append(
                _call("frame", ast.Constant(self.rel), ast.Constant(node.name)))
        self.env = outer
        return node

    def _watched(self, body: List[ast.stmt], layout: bool,
                 around: List[ast.expr]) -> List[ast.stmt]:
        out: List[ast.stmt] = []
        for stmt in body:
            inside = around
            if isinstance(stmt, (ast.For, ast.If, ast.While)):
                head = stmt.iter if isinstance(stmt, ast.For) else stmt.test
                inside = [head] + around
            for part in ("body", "orelse", "finalbody"):
                if (isinstance(stmt, (ast.For, ast.If, ast.While, ast.With, ast.Try))
                        and getattr(stmt, part, None)):
                    setattr(stmt, part,
                            self._watched(getattr(stmt, part), layout, inside))
            for handler in getattr(stmt, "handlers", ()):
                handler.body = self._watched(handler.body, layout, inside)
            out.append(stmt)
            if isinstance(stmt, (ast.Assign, ast.AugAssign, ast.AnnAssign,
                                 ast.Expr, ast.Import, ast.ImportFrom)):
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                    continue
                at = self.rec.add_statement(stmt, inside, layout)
                out.append(ast.Expr(_call("watch", ast.Constant(at),
                                          ast.Call(ast.Name("locals", ast.Load()),
                                                   [], []))))
        return out

    def generic_visit(self, node: ast.AST) -> ast.AST:
        site = self.marks.get(id(node))
        super().generic_visit(node)
        if site is None:
            return node
        num = ast.Constant(site)
        if isinstance(node, ast.Compare) and self.rec.sites[site].shape == "compare":
            left, right = node.left, node.comparators[0]
            capacity_left = (self.source.capacity(left, self.env) is not None
                             and self.source.capacity(right, self.env) is None)
            demand = right if capacity_left else left
            base, off = _terms(demand)
            plain = (isinstance(base, (ast.Name, ast.Attribute))
                     or isinstance(base, ast.Call) and _name(base.func) == "len")
            limit = left if capacity_left else right
            # Against the limit itself the sum counts what the table already
            # holds; against what is left of it (`room`, `budget`) it does not.
            left_over = re.search(r"room\b|\b(budget|left|slots)\b|len\(|_used\b",
                                  ast.unparse(limit))
            used = _thunk(base) if plain and not left_over else ast.Constant(None)
            return _call("compare", num, left,
                         ast.Constant(type(node.ops[0]).__name__), right,
                         ast.Constant(capacity_left), used, ast.Constant(off))
        if self.rec.sites[site].shape == "min":
            assert isinstance(node, ast.Call)
            which = 0 if self.source.capacity(node.args[0], self.env) else 1
            return _call("smaller", num, node.args[0], node.args[1],
                         ast.Constant(which))
        if self.rec.sites[site].shape == "slice":
            assert isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice)
            assert node.slice.upper is not None
            return _call("head", num, node.value, node.slice.upper)
        return _call("extra", num, node)            # type: ignore[arg-type]


# --- recording ------------------------------------------------------------

class _Statement(NamedTuple):
    line: int
    targets: Tuple[str, ...]
    loads: Tuple[str, ...]          # names read, the statement's own first
    around: Tuple[str, ...]         # names read by the ifs and loops around it
    calls: Tuple[Tuple[str, ...], ...]   # dotted callees, outermost first
    loops: Tuple[str, ...]
    layout: bool


class _Event(NamedTuple):
    seq: int
    statement: int
    label: Optional[str]
    sizes: Dict[str, Tuple[int, int]]       # table -> (before, after)
    blobs: Dict[str, Tuple[str, ...]]       # name -> hashes it now holds
    before: Dict[str, Tuple[str, ...]]      # name -> hashes read


class _Frame:
    def __init__(self, seq: int, where: Tuple[str, str],
                 up: Optional["_Frame"]) -> None:
        self.start = seq
        self.end = -1
        self.where = where
        self.up = up
        self.children: List[_Frame] = []
        self.events: List[_Event] = []
        self.result: Tuple[str, ...] = ()
        self.sizes: Dict[str, int] = {}
        self.blobs: Dict[str, Tuple[str, ...]] = {}
        self.origin: Dict[str, str] = {}
        self.first: Optional[Dict[str, int]] = None
        self.refusals: Dict[Tuple[int, str, bool], dict] = {}
        self.parts: Dict[str, int] = defaultdict(int)


def _names(nodes: Iterable[ast.AST]) -> Tuple[str, ...]:
    seen: Dict[str, None] = {}
    for node in nodes:
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                seen.setdefault(n.id)
    return tuple(seen)


def _dotted(node: ast.expr) -> Optional[Tuple[str, ...]]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return (node.value.id, node.attr)
    return None


class Recorder:
    """What the rewritten package calls back into."""

    def __init__(self) -> None:
        self.sites: List[Site] = []
        self.statements: List[_Statement] = []
        self.root = _Frame(0, ("", "<root>"), None)
        self.top = self.root
        self.seq = 0
        self.kept_bytes: Dict[int, Tuple[Any, str]] = {}
        self.by_hash: Dict[str, bytes] = {}
        self.layout_lines: List[Tuple[int, int, str]] = []

    def reset(self) -> None:
        self.root = self.top = _Frame(0, ("", "<root>"), None)
        self.seq = 0
        self.kept_bytes.clear()
        self.by_hash.clear()

    # Called while rewriting.
    def add_site(self, site: Site) -> int:
        self.sites.append(site)
        return len(self.sites) - 1

    def add_statement(self, stmt: ast.stmt, around: List[ast.expr],
                      layout: bool) -> int:
        targets: List[str] = []
        spots = (stmt.targets if isinstance(stmt, ast.Assign) else
                 [stmt.target] if isinstance(stmt, (ast.AugAssign, ast.AnnAssign))
                 else [])
        for spot in spots:
            for n in ast.walk(spot):
                if isinstance(n, ast.Name):
                    targets.append(n.id)
        calls = [d for n in ast.walk(stmt) if isinstance(n, ast.Call)
                 for d in [_dotted(n.func)] if d]
        value = getattr(stmt, "value", None)
        self.statements.append(_Statement(
            stmt.lineno, tuple(targets),
            _names([value] if value is not None else []), _names(around),
            tuple(calls), tuple(ast.unparse(a) for a in around), layout))
        return len(self.statements) - 1

    # Called by the rewritten code.
    def frame(self, rel: str, name: str):
        def wrap(func):
            @functools.wraps(func)
            def run(*args, **kw):
                self.seq += 1
                here = _Frame(self.seq, (rel, name), self.top)
                self.top.children.append(here)
                self.top = here
                try:
                    out = func(*args, **kw)
                    here.result = self._hashes(out)
                    return out
                finally:
                    self.seq += 1
                    here.end = self.seq
                    assert here.up is not None
                    self.top = here.up
            return run
        return wrap

    def _hash(self, blob: Any) -> str:
        got = self.kept_bytes.get(id(blob))
        if got is None:
            digest = hashlib.sha1(blob).hexdigest()
            self.kept_bytes[id(blob)] = (blob, digest)
            self.by_hash[digest] = bytes(blob)
            return digest
        return got[1]

    def _hashes(self, value: Any) -> Tuple[str, ...]:
        """The songs in `value`: itself, or members of a tuple."""
        if isinstance(value, bytes):
            return (self._hash(value),) if value[:3] == b"GTS" else ()
        if isinstance(value, tuple):
            return tuple(h for v in value for h in self._hashes(v))
        return ()

    @staticmethod
    def _callee(path: Tuple[str, ...], local: dict, globs: dict) -> Optional[str]:
        got = local.get(path[0], globs.get(path[0]))
        if len(path) == 2:
            if not isinstance(got, types.ModuleType):
                return None
            got = getattr(got, path[1], None)
        if not isinstance(got, types.FunctionType):
            return None
        func = getattr(got, "__wrapped__", got)
        if "<locals>" in func.__qualname__:
            return f"local {func.__name__}"
        return _label(func.__module__, func.__name__)

    def _credit(self, stmt: _Statement, local: dict, globs: dict,
                here: _Frame) -> Optional[str]:
        for path in stmt.calls:
            got = self._callee(path, local, globs)
            if got and got not in _HELPERS:
                if got.startswith("local "):
                    got = LOCAL_PASSES.get(got[6:])
                    if got is None:
                        continue
                return got
        # `table` is the speed table in the builder and a trial's pulse table
        # in `convert`.
        tables = set(WATCHED) - ({"table"} if here.where[0] == "convert.py" else set())
        for names in (stmt.loads, stmt.around):
            for name in names:
                if name in STATE_OF:
                    return STATE_OF[name]
                if name in here.origin and name not in tables:
                    return here.origin[name]
        return None

    def watch(self, number: int, local: dict) -> None:
        here = self.top
        stmt = self.statements[number]
        self.seq += 1
        if stmt.layout:
            now = len(local.get("entries", ()))
            part = next((LAYOUT_PARTS[t] for t in stmt.loops if t in LAYOUT_PARTS),
                        "waveform-toggle library")
            here.parts[part] += now - here.sizes.get("wave", 0)
            here.sizes["wave"] = now
            return
        globs = sys._getframe(1).f_globals
        label = self._credit(stmt, local, globs, here)
        for name in stmt.targets:
            if label:
                here.origin[name] = label
            else:
                here.origin.pop(name, None)
        sizes: Dict[str, Tuple[int, int]] = {}
        for name, table in WATCHED.items():
            value = local.get(name)
            if value is None or name == "table" and here.where[0] == "convert.py":
                continue        # there `table` is a trial's pulse table
            if table == "speed" and name == "speed_table" \
                    and here.where[0] != "convert.py":
                continue
            size = (value if isinstance(value, int) else
                    max((len(t) for t in value), default=0) if table == "order"
                    else len(value))
            if size != here.sizes.get(table, 0):
                sizes[table] = (here.sizes.get(table, 0), size)
                here.sizes[table] = size
        if here.first is None:
            here.first = {t: n for t, (_o, n) in sizes.items()}
            sizes = {}
        blobs: Dict[str, Tuple[str, ...]] = {}
        before: Dict[str, Tuple[str, ...]] = {}
        for name in stmt.targets:
            got = self._hashes(local.get(name))
            if got and got != here.blobs.get(name):
                blobs[name] = got
        if blobs:
            before = {n: here.blobs[n] for n in stmt.loads if n in here.blobs}
            here.blobs.update(blobs)
        if sizes or blobs:
            here.events.append(_Event(self.seq, number, label, sizes, blobs, before))

    def _refuse(self, number: int, asked: int, room: int, short: int) -> None:
        here = self.top
        while here.up is not None and (here.where == LAYOUT):
            here = here.up
        at = sys._getframe(2)
        label: Optional[str] = None
        part = ""
        probe = False
        while at is not None:
            code = at.f_code
            rel = _relative(code.co_filename)
            if rel is not None:
                probe |= (rel, code.co_name) in PROBE_FRAMES
                if (rel, code.co_name) == LAYOUT:
                    part = _layout_part(self, at.f_lineno)
                if code.co_name in ORCHESTRATORS.get(rel, ()):
                    if label is None:
                        label = "convert" if rel == "convert.py" else "build"
                    break
                if "<locals>" not in code.co_qualname:
                    label = _label(at.f_globals["__name__"], code.co_name)
            at = at.f_back
        if part and label is not None and label.startswith("wavetable."):
            label = f"{label} [{part}]"
        key = (number, label or "?", probe)
        got = here.refusals.setdefault(key, {
            "times": 0, "asked": 0, "short": short, "requests": set()})
        got["times"] += 1
        got["requests"].add((asked, room))
        got["asked"] = max(got["asked"], asked)
        got["short"] = min(got["short"], short)

    def compare(self, number: int, left, op: str, right, capacity_left: bool,
                used, off: int) -> bool:
        value = (left < right if op == "Lt" else left <= right if op == "LtE"
                 else left > right if op == "Gt" else left >= right)
        demand, room = (right, left) if capacity_left else (left, right)
        # Told as demand against room: the test is about more than the room
        # (>, <=) or about reaching it (>=, <), and refuses on "yes".
        towards = {"Lt": "GtE", "LtE": "Gt", "Gt": "LtE", "GtE": "Lt"}
        told = op
        if capacity_left:
            told = {"Lt": "Gt", "LtE": "GtE", "Gt": "Lt", "GtE": "LtE"}[op]
        refused = value if told in ("Gt", "GtE") else not value
        if refused:
            reaches = (told if told in ("Gt", "GtE") else towards[told]) == "GtE"
            need = demand + (1 if reaches else 0)
            asked = need
            if used is not None:
                held = used()
                if isinstance(held, int):
                    asked = need - held + off
                    room = max(0, room - held + off)
            short = need - (left if capacity_left else right)
            self._refuse(number, max(asked, short), room, short)
        return value

    def smaller(self, number: int, a, b, which: int):
        out = min(a, b)
        room, want = (a, b) if which == 0 else (b, a)
        if room < want:
            self._refuse(number, want, max(0, room), want - room)
        return out

    def head(self, number: int, seq, upto):
        out = seq[:upto]
        if len(out) < len(seq):
            self._refuse(number, len(seq), len(out), len(seq) - len(out))
        return out

    def extra(self, number: int, value):
        site = self.sites[number]
        if bool(value) is EXTRA_SITES[(site.file, site.func, site.expr)][1]:
            self._refuse(number, 1, 0, 1)
        return value


# Local functions of an orchestrator, and the pass each one runs.
LOCAL_PASSES = {"_rise_stair_pass": "rise_stair.rise_stair_plan",
                "_long_plan": "drum_long.drum_long_plan",
                "walk": "patterns.collect_pulse_phases"}
# A saved state, and the pass whose work putting it back undoes.
STATE_OF = {"snapshot": "patterns.collect_pulse_phases"}
# Called in the statements that write a pass's result, not passes themselves.
_HELPERS = {"build._record_numbers", "build._rewrite_orderlists",
            "patterns.note_bit7_rows"}


def _label(module: str, name: str) -> str:
    return f"{module.rsplit('.', 1)[-1]}.{name}"


@functools.lru_cache(maxsize=None)
def _relative(filename: str) -> Optional[str]:
    path = Path(filename)
    parts = path.parts
    if PACKAGE not in parts:
        return None
    at = len(parts) - 1 - parts[::-1].index(PACKAGE)
    return "/".join(parts[at + 1:])


def _layout_part(rec: Recorder, line: int) -> str:
    for first, last, part in rec.layout_lines:
        if first <= line <= last:
            return part
    return ""


class _Loader(importlib.abc.MetaPathFinder, importlib.abc.SourceLoader):
    """Imports `h2g` with the recorder's calls written into it."""

    def __init__(self, recorder: Recorder, root: Path) -> None:
        self.recorder = recorder
        self.root = root
        self.source = _Source(root)
        self.files: Dict[str, Path] = {}
        layout = next(f for f in self.source.scopes(self.source.trees[LAYOUT[0]])
                      if f.name == LAYOUT[1])
        for node in _own_nodes(layout):
            if isinstance(node, ast.For) and ast.unparse(node.iter) in LAYOUT_PARTS:
                recorder.layout_lines.append(
                    (node.lineno, node.end_lineno or node.lineno,
                     LAYOUT_PARTS[ast.unparse(node.iter)]))

    def find_spec(self, fullname, path=None, target=None):
        if fullname != PACKAGE and not fullname.startswith(PACKAGE + "."):
            return None
        at = self.root.joinpath(*fullname.split(".")[1:])
        package = at.is_dir()
        file = at / "__init__.py" if package else at.with_suffix(".py")
        if not file.exists():
            return None
        self.files[fullname] = file
        spec = importlib.machinery.ModuleSpec(fullname, self, origin=str(file),
                                              is_package=package)
        spec.has_location = True
        if package:
            spec.submodule_search_locations = [str(at)]
        return spec

    def get_filename(self, fullname: str) -> str:
        return str(self.files[fullname])

    def get_data(self, path) -> bytes:
        return Path(path).read_bytes()

    def exec_module(self, module) -> None:
        file = self.files[module.__name__]
        rel = file.relative_to(self.root).as_posix()
        tree = _Rewrite(self.recorder, self.source, rel).visit(self.source.trees[rel])
        ast.fix_missing_locations(tree)
        module.__dict__[_HOOK] = self.recorder
        exec(compile(tree, str(file), "exec"), module.__dict__)


def install(root: Path = HERE / PACKAGE) -> Recorder:
    """Make this process import the rewritten package from now on."""
    if PACKAGE in sys.modules:
        raise RuntimeError(f"{PACKAGE} is already imported")
    recorder = Recorder()
    sys.meta_path.insert(0, _Loader(recorder, root))
    return recorder


# --- following the finished song back -------------------------------------

def sizes_of(blob: bytes) -> Dict[str, int]:
    from h2g.goatwriter.appending import _parse_song
    song = _parse_song(blob)
    out = {"wave": len(song.tables[0]), "pulse": len(song.tables[1]),
           "filter": len(song.tables[2]),
           "speed": len(song.tables[3]) if len(song.tables) > 3 else 0,
           "patterns": len(song.patterns), "instr": len(song.instruments),
           "order": max((len(t) for t in song.tracks), default=0)}
    return out


class _Resolver:
    """The frames and events the finished song passed through."""

    def __init__(self, rec: Recorder) -> None:
        self.rec = rec
        self.granted: Dict[Tuple[str, str], int] = defaultdict(int)
        self.frames: List[_Frame] = []
        self.notes: List[str] = []
        self.sizes: Dict[str, Dict[str, int]] = {}

    def _sizes(self, digest: str) -> Dict[str, int]:
        if digest not in self.sizes:
            self.sizes[digest] = sizes_of(self.rec.by_hash[digest])
        return self.sizes[digest]

    def _grant(self, label: Optional[str], deltas: Dict[str, int]) -> None:
        for table, n in deltas.items():
            if n:
                self.granted[(label or "(inline)", table)] += n

    def follow(self, frame: _Frame, digest: str, count: bool = True,
               before: Optional[int] = None) -> None:
        """Credit what turned the frame's inputs into `digest`, from the first
        statement or call that produced it: a later one only handed it on."""
        if frame not in self.frames:
            self.frames.append(frame)
        if before is None:
            before = frame.end + 1
        while True:
            event = next((e for e in frame.events if e.seq < before
                          and any(digest in h for h in e.blobs.values())), None)
            child = next((c for c in frame.children if c.end < before
                          and digest in c.result), None)
            if child is not None and (event is None or child.end < event.seq):
                return self.follow(child, digest, count)
            if event is not None:
                read = [h for hashes in event.before.values() for h in hashes]
                if digest in read or not read:
                    # A name for a song the caller passed in.
                    assert frame.up is not None
                    return self.follow(frame.up, digest, count, frame.start)
                new, old = self._sizes(digest), self._sizes(read[0])
                if count:
                    self._grant(event.label, {t: new[t] - old[t] for t in TABLES})
                for other in read[1:]:
                    self.follow(frame, other, False)
                digest, before = read[0], event.seq
                continue
            if frame.where == ("goatwriter/build.py", "_build_sng"):
                if count:
                    self._built(frame, digest)
                return None
            if frame.up is not None and frame.up.up is not None:
                return self.follow(frame.up, digest, count, frame.start)
            self.notes.append(f"{frame.where[1]}: the song's source was not found")
            return None

    def _built(self, frame: _Frame, digest: str) -> None:
        """One `_build_sng`: what `convert` handed it, then its own passes."""
        up: Optional[_Frame] = frame
        while up is not None and up.where != ("convert.py", "convert"):
            up = up.up
        assert up is not None
        built = next(c.start for c in up.children if c.where[1] == "_assemble")
        have: Dict[str, int] = defaultdict(int)
        for table, n in (up.first or {}).items():
            have[table] += n
            self._grant("convert", {table: n})
        for event in up.events:
            if event.seq < built:
                for table, (old, new) in event.sizes.items():
                    self._grant(event.label, {table: new - old})
                    have[table] += new - old
        given = {t: (frame.first or {}).get(t, 0)
                 for t in ("patterns", "order")}
        for table, n in given.items():
            if n != have[table]:
                self.notes.append(f"{table}: {have[table]} left convert, {n} "
                                  "reached the build")
                self._grant("(unseen before the build)", {table: n - have[table]})
        speed = have["speed"]
        plan = up.origin.get("pulse_plan")
        sizes = {**{t: 0 for t in TABLES}, **given, "speed": 0}
        for event in frame.events:
            for table, (old, new) in event.sizes.items():
                delta = new - old
                if table == "speed" and old == 0:
                    delta -= speed      # the list convert built, copied
                label = event.label
                if table == "pulse" and old == 0 and label is None:
                    label = plan
                self._grant(label, {table: delta})
                sizes[table] = new
        for part in self._layout(frame):
            self._grant(*part)
        real = self._sizes(digest)
        for table in TABLES:
            if real[table] != sizes[table]:
                self.notes.append(f"{table}: the build held {sizes[table]}, "
                                  f"its file has {real[table]}")
                self._grant("(writer)", {table: real[table] - sizes[table]})

    def _layout(self, frame: _Frame) -> List[Tuple[str, Dict[str, int]]]:
        """The wavetable layout's own grant, split by what the rows are for."""
        out: List[Tuple[str, Dict[str, int]]] = []
        for event in frame.events:
            if "wave" not in event.sizes or not (event.label or "").startswith(
                    "wavetable."):
                continue
            size = event.sizes["wave"][1] - event.sizes["wave"][0]
            laid = next((c for c in reversed(frame.children) if c.where == LAYOUT
                         and c.end < event.seq and c.sizes.get("wave") == size), None)
            if laid is None:
                continue
            assert event.label is not None
            out.append((event.label, {"wave": -size}))
            out += [(f"{event.label} [{part}]", {"wave": n})
                    for part, n in laid.parts.items() if n]
        return out


def ledger_of(rec: Recorder, name: str, blob: bytes) -> dict:
    """One song's ledger from what `rec` saw during its conversion."""
    import songview
    digest = hashlib.sha1(blob).hexdigest()
    walk = _Resolver(rec)
    top = rec.root.children[-1]
    walk.follow(top, digest)
    kept = {id(f) for f in walk.frames}

    passes: Dict[Tuple[str, str], dict] = {}

    def row(label: str, table: str) -> dict:
        return passes.setdefault((label, table), {
            "pass": label, "table": table, "granted": 0, "refused": 0,
            "short": None, "unit": "", "requests": 0, "sites": {}})

    for (label, table), n in walk.granted.items():
        row(label, table)["granted"] += n
    dropped = probes = 0
    todo = [rec.root]
    while todo:
        frame = todo.pop()
        todo += frame.children
        for (number, label, probe), got in frame.refusals.items():
            site = rec.sites[number]
            if id(frame) not in kept:
                dropped += got["times"]
                continue
            if probe:
                probes += got["times"]
                continue
            at = row(label, site.table)
            at["requests"] += len(got["requests"])
            at["unit"] = UNITS.get((site.file, site.func), at["unit"])
            at["refused"] = max(at["refused"], got["asked"])
            at["short"] = (got["short"] if at["short"] is None
                           else min(at["short"], got["short"]))
            spot = at["sites"].setdefault(site.key, {
                "line": site.line, "times": 0, "asked": 0, "short": got["short"]})
            spot["times"] += got["times"]
            spot["asked"] = max(spot["asked"], got["asked"])
            spot["short"] = min(spot["short"], got["short"])

    real = sizes_of(blob)
    seen = songview.parse_sng(blob)
    second = {**{t: len(seen.tables.get(n, ())) for t, n in
                 zip(TABLES, ("WTBL", "PTBL", "FTBL", "STBL"))},
              "patterns": len(seen.patterns), "instr": len(seen.instruments),
              "order": max((len(t) for t in seen.tracks), default=0)}
    granted = {t: sum(n for (_l, tb), n in walk.granted.items() if tb == t)
               for t in TABLES}
    mismatch = [f"{t}: granted {granted[t]}, the song has {real[t]}"
                for t in TABLES if granted[t] != real[t]]
    mismatch += [f"{t}: songview reads {n}, the ledger {real[t]}"
                 for t, n in second.items() if n != real[t]]
    # What `_built` had to put down to "(writer)" or "(unseen ...)" makes the
    # sums meet, so it is a mismatch itself, but for the one known default.
    mismatch += [m for m in walk.notes if m != EMPTY_FILTER]
    return {"file": name, "sha1": digest, "used": real, "granted": granted,
            "mismatch": mismatch,
            "empty_filter_default": EMPTY_FILTER in walk.notes,
            "refusals_in_dropped_builds": dropped, "refusals_in_probes": probes,
            "passes": sorted((p for p in passes.values()
                              if p["granted"] or p["requests"]),
                             key=lambda p: (TABLES.index(p["table"])
                                            if p["table"] in TABLES else 9,
                                            -p["granted"], p["pass"]))}


# `_write_filtertable` gives a song with no filter program a 2-row default.
EMPTY_FILTER = "filter: the build held 0, its file has 2"


# --- the corpus -----------------------------------------------------------

_RECORDER: Optional[Recorder] = None


def _start() -> Recorder:
    global _RECORDER
    if _RECORDER is None:
        _RECORDER = install()
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
    return _RECORDER


def convert_song(path: str, presets: Optional[dict]) -> dict:
    rec = _start()
    import inspect
    import fidelity
    from h2g.convert import convert
    keys = set(inspect.signature(convert).parameters)
    name = Path(path).name
    opts = fidelity._preset_opts(presets, name) if presets else {}
    rec.reset()
    try:
        blob = convert(path, log=lambda _m: None,
                       **{k: v for k, v in opts.items() if k in keys})
    except Exception as exc:                # a refused file is a row, not a stop
        if type(exc).__name__ not in ("UnsupportedSidError", "ConversionAbort",
                                      "ValueError"):
            raise
        return {"file": name, "error": f"{type(exc).__name__}: {exc}"}
    return ledger_of(rec, name, blob)


# aud the rows REFUSED HERE were measured to be worth, on this song: (pass,
# table, song) -> (gain, .claude/tasks/runs.jsonl id, what was measured). Every
# one is a replay with the original's registers put in, so a ceiling. A gain
# measured over part of a 600 s render is scaled to the whole of it.
WORTH: Dict[Tuple[str, str, str], Tuple[float, str, str]] = {
    ("pulse_dwell.lay_dwelling_loops", "patterns", "Mozart.sid"):
        (.0088, "mozart-later-passes-after-pulse-dwell",
         "+.0125 over minutes 3-10 (.0145 owed, .0020 recovered); exact laps "
         "need 435 patterns of 208"),
    ("vibrato_phase.phase_classic_vibrato", "wave", "Knucklebusters.sid"):
        (.0074, "aud-gap-knucklebusters-3",
         "voice 0 in the original's phase, subtune 3 (56 s); +.0028 on the "
         "start subtune (aud-gap-knucklebusters)"),
    ("pulse_dwell_ticks.dwell_song", "patterns", "Thing_on_a_Spring.sid"):
        (.0045, "thing-on-a-spring-late-loss-r2",
         "+.015 over minutes 7-10 (.020 offered, .005 taken; its finding.md)"),
    ("vibrato_phase.phase_classic_vibrato", "wave", "ACE_II.sid"):
        (.0009, "aud-gap-ace-ii", "the 41 notes whose classes found no row"),
}
# aud a pass gave where it was granted its rows, on the song that gained most:
# a scale for the pass, not a promise for a song that was refused.
GAVE: Dict[str, Tuple[float, str, str]] = {
    "pulse_dwell.lay_dwelling_loops":
        (.0249, "mozart-pulse-carry-dwell", "Mozart .9341 -> .9590"),
    "pulse_resync.resync_pulse":
        (.0187, "knucklebusters-1-vibrato-phase-and-table-room",
         "Knucklebusters_1 .9147 -> .9334"),
    "vibrato_resync.resync_vibrato":
        (.0159, "knucklebusters-1-vibrato-held-through-ties",
         "Knucklebusters_1 .9334 -> .9493"),
    "pulse_recut.lay_recut_laps":
        (.0111, "human-race-second-pass-pulse-without-free-patterns",
         "Human_Race, 600 s, .9348 -> .9459"),
    "regrid_passes.write_regrid_passes":
        (.0092, "pandora-late-loss", "Pandora, 600 s, .9360 -> .9452"),
    "row_schedule.schedule_rows":
        (.0060, "kings-of-the-beach-ingame-3-3-2-row-gate",
         "Kings_of_the_Beach_ingame .9435 -> .9495"),
    "pulse_dwell_ticks.dwell_song":
        (.0058, "pulse-dwell-on-slower-steppers",
         "Monty_on_the_Run .9471 -> .9529"),
    "pulse.build_pulse_phase_table":
        (.0051, "aud-gap-commando-2",
         "Geoff_Capes_Strongman_Challenge .9294 -> .9345, with pulse_lo_phase"),
    "vibrato_phase.phase_classic_vibrato":
        (.0040, "nemesis-vibrato-phase-m1",
         "Nemesis_the_Warlock .9615 -> .9655"),
    "triangle_swing.triangle_swing_pass":
        (.0028, "master-of-magic-vibrato-centre-bend",
         "Master_of_Magic .9543 -> .9571"),
    "tri_loop.triangle_loop":
        (.0027, "battle-of-britain-slide-count-excess",
         "Battle_of_Britain .9520 -> .9547, with two other fixes"),
    "drum_long.drum_long_plan":
        (.0008, "listen-r2-thrust", "Thrust .9177 -> .9185"),
    "drum_pre_onset.write_drum_pre_onset":
        (.0002, "aud-gap-proteus", "Proteus .9370 -> .9372"),
}
# Priced on a song whose build never asks: no key is shipped, or no option
# exists, because the table could not hold it. Not in the ledger's rows.
NOT_ASKED: List[Tuple[str, str, float, str, str]] = [
    ("Sun_Never_Shines.sid", "vibrato phase, voice 1", .0094,
     "aud-gap-sun-never-shines", "834 onsets over 20 counter states"),
    ("Sun_Never_Shines.sid", "pulse held at a fetch", .0056,
     "aud-gap-sun-never-shines", "pulse table at 254 rows then"),
    ("Monty_on_the_Run.sid", "doubled-rate pulse loops", .0037,
     "monty-chimera-lockstep-doubled-pulse",
     "26-30 pulse rows; priced before pulse_dwell took the same record"),
    ("W_A_R.sid", "vibrato phase", .0032,
     "tarzan-duration-gated-vibrato-from-zero-page-counters",
     "42 of 256 notes fit (w-a-r-duration-gated-vibrato-at-four-calls-a-frame)"),
    ("Bump_Set_Spike.sid", "vibrato phase, voice 0", .0022,
     "aud-gap-bump-set-spike", "wavetable at 255 rows"),
]


def _base(label: str) -> str:
    return label.split(" [")[0]


def worth_of(label: str, table: str, song: str
             ) -> Optional[Tuple[float, str, str]]:
    return WORTH.get((_base(label), table, song))


def ranked(songs: List[dict]) -> List[dict]:
    """Every refused request: first those priced on their own song, then those
    whose pass has a measured gain elsewhere, then the unknown."""
    out = []
    for song in songs:
        for p in song.get("passes", ()):
            if p["requests"] and p["table"] in TABLES + ("packed",):
                out.append({"file": song["file"], **p,
                            "worth": worth_of(p["pass"], p["table"], song["file"]),
                            "gave": GAVE.get(_base(p["pass"]))})
    out.sort(key=lambda r: (-(r["worth"] or (0,))[0], -(r["gave"] or (0,))[0],
                            r["pass"], r["table"], r["short"], r["file"]))
    return out


def _of(n: Optional[int], unit: str) -> str:
    return f"{n or '-'}" + (f" {unit}" if n and unit else "")


def report(songs: List[dict], stamp: str = "") -> str:
    good = [s for s in songs if "passes" in s]
    lines = ["# Table space: what each pass asks for, gets and is refused", "",
             f"Generated by `python/table_ledger.py`{stamp}. {len(good)} songs "
             f"converted, {len(songs) - len(good)} refused.", "",
             "`granted` is net rows on the path of the bytes that ship, "
             "`refused` the largest single request refused, `short` the fewest "
             "further rows that would have let one through, `asked` granted "
             "plus refused (a lower bound). See the module's docstring.", ""]
    bad = [(s["file"], m) for s in good for m in s["mismatch"]]
    empty = sum(s["empty_filter_default"] for s in good)
    lines += ["## Check against the finished songs", "",
              f"{len(good) * len(TABLES)} table totals compared, "
              f"{len(bad)} mismatch(es). {empty} song(s) hold no filter program: "
              "their build ends with 0 filter rows and the file has the 2-row "
              "default `_write_filtertable` writes, credited to `(writer)`.", ""]
    lines += [f"- {f}: {m}" for f, m in bad] + [""]

    lines += ["## Use, and tables at their limit", "",
              "63 instruments is often padding: `add_startup_tempo` puts its "
              "record at number 63 whatever is free below it.", "",
              "| Song | " + " | ".join(TABLES) + " | refused in |",
              "|---|" + "---|" * (len(TABLES) + 1)]
    for s in good:
        tables = sorted({p["table"] for p in s["passes"] if p["requests"]
                         and p["table"] in TABLES}, key=TABLES.index)
        cells = [f"**{s['used'][t]}**" if s["used"][t] >= SIZES[t]
                 else str(s["used"][t]) for t in TABLES]
        lines.append(f"| {s['file']} | " + " | ".join(cells) + " | "
                     + (", ".join(tables) or "-") + " |")

    lines += ["", "## Refused requests by pass", "",
              "| Pass | Table | Songs | Largest | Smallest shortfall | aud where "
              "granted | Source |", "|---|---|---|---|---|---|---|"]
    groups: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
    for r in ranked(good):
        groups[(r["pass"], r["table"])].append(r)
    for (label, table), rows in sorted(groups.items(),
                                       key=lambda kv: (-len(kv[1]), kv[0])):
        got = rows[0]["gave"]
        lines.append(
            f"| {label} | {table} | {len(rows)} | "
            f"{_of(max(r['refused'] for r in rows), rows[0]['unit'])}"
            f" | {_of(min(r['short'] for r in rows), rows[0]['unit'])} | "
            + (f"{got[0]:+.4f}, {got[2]} | {got[1]}" if got
               else "unknown | -") + " |")

    lines += ["", "## Refused requests by measured worth", "",
              "`aud here` is a ceiling measured on this song for the rows it was "
              "refused; `aud where granted` is the most the pass gave any song. "
              "`unknown` was not measured.", "",
              "| Song | Pass | Table | Granted | Refused | Short | aud here | "
              "aud where granted | Source (runs.jsonl id) |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in ranked(good):
        w, g = r["worth"], r["gave"]
        lines.append(f"| {r['file']} | {r['pass']} | {r['table']} | "
                     f"{'-' if r['table'] == 'packed' else r['granted']}"
                     f" | {_of(r['refused'], r['unit'])}"
                     f" | {_of(r['short'], r['unit'])} | "
                     + (f"{w[0]:+.4f}" if w else "unknown") + " | "
                     + (f"{g[0]:+.4f}" if g else "unknown") + " | "
                     + (f"{w[1]}: {w[2]}" if w else g[1] if g else "-") + " |")

    lines += ["", "## Priced, and never asked for", "",
              "| Song | What | aud ceiling | Source | Note |", "|---|---|---|---|---|"]
    lines += [f"| {f} | {what} | {v:+.4f} | {src} | {why} |"
              for f, what, v, src, why in NOT_ASKED]

    lines += ["", "## Per song", ""]
    for s in good:
        lines += [f"### {s['file']}", "",
                  "| Table | Pass | Asked | Granted | Refused | Short | Requests |",
                  "|---|---|---|---|---|---|---|"]
        for p in s["passes"]:
            asked = ("-" if p["unit"] or p["table"] == "packed"
                     else max(0, p["granted"]) + p["refused"])
            lines.append(f"| {p['table']} | {p['pass']} | {asked} | {p['granted']}"
                         f" | {_of(p['refused'], p['unit'])} | "
                         f"{_of(p['short'], p['unit'])} | "
                         f"{p['requests'] or '-'} |")
        lines.append("")
    for s in songs:
        if "error" in s:
            lines.append(f"- {s['file']}: not converted, {s['error']}")
    lines += ["", "## What this cannot see", ""]
    lines += [f"- **{where}**: {why}." for where, why in BLIND]
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("sid_dir", nargs="?")
    ap.add_argument("-o", "--output", help="write the report here (markdown)")
    ap.add_argument("--json", help="write every row here")
    ap.add_argument("--presets", default=str(HERE.parent / "presets.json"))
    ap.add_argument("--songs", nargs="*", help="only these files of sid_dir")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--sites", action="store_true",
                    help="list every place that tests a capacity, and stop")
    ap.add_argument("--audit", action="store_true",
                    help="list registry entries the source no longer has, and stop")
    args = ap.parse_args(argv)
    if args.sites:
        for site in all_sites():
            print(f"{site.key}  [{site.table}]"
                  + (f"  -- not a refusal: {site.skip}" if site.skip else ""))
        return 0
    if args.audit:
        lost = audit()
        print("\n".join(lost) or "every registry entry matches the source")
        return 1 if lost else 0
    if not args.sid_dir:
        ap.error("sid_dir is required")
    presets = json.loads(Path(args.presets).read_text(encoding="utf-8"))
    paths = sorted(Path(args.sid_dir).glob("*.sid"))
    if args.songs:
        wanted = {n if n.endswith(".sid") else n + ".sid" for n in args.songs}
        missing = wanted - {p.name for p in paths}
        if missing:
            ap.error(f"not in {args.sid_dir}: {', '.join(sorted(missing))}")
        paths = [p for p in paths if p.name in wanted]
    if args.jobs > 1:
        with ProcessPoolExecutor(args.jobs) as pool:
            songs = list(pool.map(convert_song, [str(p) for p in paths],
                                  [presets] * len(paths)))
    else:
        songs = [convert_song(str(p), presets) for p in paths]
    if args.json:
        Path(args.json).write_text(json.dumps(songs, indent=1), encoding="utf-8")
    if args.output:
        from h2g import __version__
        Path(args.output).write_text(report(songs, f" at v{__version__}"),
                                     encoding="utf-8")
    good = [s for s in songs if "passes" in s]
    print(f"{len(good)} converted, {len(songs) - len(good)} refused; "
          f"{sum(len(s['mismatch']) for s in good)} mismatch(es), "
          f"{sum(s['empty_filter_default'] for s in good)} song(s) with the "
          "default filter rows; "
          f"{sum(1 for s in good for p in s['passes'] if p['requests'])} "
          "pass/table row(s) refused something")
    return 0


if __name__ == "__main__":
    sys.exit(main())
