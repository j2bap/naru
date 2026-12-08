#!/usr/bin/env python3
"""Property tests for Naru. Each class of bug this repository has fixed is a
property here that would have caught it.

    python3 test_properties.py              # every property, fixed seed
    NARU_PROP_SEED=7 python3 test_properties.py
    python3 test_properties.py prune show   # only names that contain a word

Stdlib only. Inputs are random but seeded. When a property fails, its input is
shrunk to a small case that still fails, and the run exits 1.

Every store, metrics file, home folder, and temp file lives in one temporary
folder that is removed at the end. Nothing reads ambient stdin.

A name in EXPECTED_FAIL guards a defect that is still in the code. The runner
reports it as a known failure and does not fail the run. Remove the name when
the defect is fixed.
"""

import sys

sys.dont_write_bytecode = True  # never write __pycache__ into the repository

EXPECTED_FAIL = set()

import contextlib  # noqa: E402
import hashlib  # noqa: E402
import io  # noqa: E402
import itertools  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
import pathlib  # noqa: E402
import random  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import sqlite3  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402
from fractions import Fraction  # noqa: E402
from math import comb  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent
TMP = pathlib.Path(tempfile.mkdtemp(prefix="naru-prop-")).resolve()
# Blob folders, sandbox stderr files and helper temp files land here too.
tempfile.tempdir = str(TMP)
for _name in ("NARU_KERNEL", "NARU_KERNEL_JAIL", "NARU_KERNEL_PYTHON", "NARU_BACKEND",
              "NARU_CODEX_MODEL", "NARU_EMBED", "NARU_JEV", "NARU_METRICS_MAX",
              "NARU_PRICING_VERSION", "NARU_SPILL_THRESHOLD"):
    os.environ.pop(_name, None)
os.environ.update(
    HOME=str(TMP / "home"),
    CODEX_HOME=str(TMP / "codex"),
    TMPDIR=str(TMP),
    NARU_NOTES=str(TMP / "notes.db"),
    NARU_DB=str(TMP / "log.db"),
    NARU_METRICS=str(TMP / "metrics.jsonl"),
    # A small show limit, so rows of a few hundred characters cross it.
    NARU_SHOW_CHARS="400",
)
(TMP / "home").mkdir()
(TMP / "codex").mkdir()
sys.stdin = io.StringIO("")  # a stray read gets EOF, never a terminal
sys.path.insert(0, str(REPO))

import backend  # noqa: E402
import bench  # noqa: E402
import experiment  # noqa: E402
import kernel  # noqa: E402
import metrics  # noqa: E402
import ms as msmod  # noqa: E402
import naru  # noqa: E402
import noise  # noqa: E402


def _under_tmp(path):
    return str(pathlib.Path(path).resolve()).startswith(str(TMP) + os.sep)


assert _under_tmp(metrics.PATH), f"metrics would write to {metrics.PATH}"
assert _under_tmp(naru.DB) and _under_tmp(msmod.DEFAULT_DB), "a store is outside the temp folder"
SEED = int(os.environ.get("NARU_PROP_SEED", "20261208"))


# ----------------------------------------------------------------- helper
class Skip(Exception):
    """A shrunk input left the generator's domain. It counts as a pass."""


def shrink(x):
    """Yield simpler candidates for str, bytes, list, tuple, dict and int values."""
    if isinstance(x, (str, bytes)):
        n = len(x)
        if n:
            yield x[:0]
        for size in (n // 2, n // 4, 1):
            if size < 1:
                continue
            for i in range(0, n, size):
                yield x[:i] + x[i + size:]
    elif isinstance(x, (list, tuple)):
        n, t = len(x), type(x)
        # A tuple has fixed arity, so only its items shrink, never its length.
        for size in (n // 2, 1) if t is list else ():
            if size < 1:
                continue
            for i in range(0, n, size):
                yield t(x[:i]) + t(x[i + size:])
        for i, item in enumerate(x):
            for s in shrink(item):
                yield t(x[:i]) + t((s,)) + t(x[i + 1:])
    elif isinstance(x, dict):
        for k in list(x):
            yield {j: v for j, v in x.items() if j != k}
        for k, v in x.items():
            for s in shrink(v):
                yield {**x, k: s}
    elif isinstance(x, int) and not isinstance(x, bool):
        if x:
            yield 0
        if abs(x) > 1:
            yield x // 2


def _fails(prop, x):
    try:
        prop(x)
    except Skip:
        return None
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001 - any other exception is a failure
        return e
    return None


def forall(gen, prop, n, seed, budget=400, seconds=20, examples=()):
    """Run prop on the examples, then on n generated inputs.
    Return (ok, minimal input, error, cases)."""
    rng = random.Random(seed)
    inputs = itertools.chain(examples, (gen(rng) for _ in range(n)))
    for i, x in enumerate(inputs):
        err = _fails(prop, x)
        if err is None:
            continue
        steps, deadline, improved = 0, time.monotonic() + seconds, True
        while improved and steps < budget and time.monotonic() < deadline:
            improved = False
            for cand in shrink(x):
                steps += 1
                if steps >= budget or time.monotonic() >= deadline:
                    break
                e2 = _fails(prop, cand)
                if e2 is not None:
                    x, err, improved = cand, e2, True
                    break
        return False, x, err, i + 1
    return True, None, None, len(examples) + n


def exhaustive(inputs, prop):
    """Check every input of a small finite space. Return (ok, first failure, error, count)."""
    count = 0
    for x in inputs:
        count += 1
        err = _fails(prop, x)
        if err is not None:
            return False, x, err, count
    return True, None, None, count


def in_thread(fn, seconds=60):
    """Run fn in a worker thread, the way bench.py runs questions.

    The in-process kernel re-raises KeyboardInterrupt on the main thread by
    design, so a real Ctrl-C still stops the program. In a worker thread a
    cell's KeyboardInterrupt is that cell's own error.
    """
    box = {}

    def target():
        try:
            fn()
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(seconds)
    if t.is_alive():
        raise AssertionError(f"still running after {seconds} s")
    if "error" in box:
        e = box["error"]
        raise AssertionError(f"{type(e).__name__}: {e}") from None


def run_cli(argv):
    """naru.main with captured output. Returns (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = naru.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def reset_store():
    """Start the CLI's store and the metrics file from nothing."""
    for suffix in ("", "-wal", "-shm"):
        pathlib.Path(f"{naru.DB}{suffix}").unlink(missing_ok=True)
    metrics.PATH.unlink(missing_ok=True)


def mcnemar_oracle(a_only, b_only):
    """Two-sided exact binomial test at p=0.5: the probability of every
    outcome no more likely than the observed one. Independent of noise.py."""
    n = a_only + b_only
    if n == 0:
        return 1.0
    seen = comb(n, a_only)
    total = sum(comb(n, i) for i in range(n + 1) if comb(n, i) <= seen)
    return min(1.0, float(Fraction(total, 2 ** n)))


# --------------------------------------------------- 1. metrics never raise
class ReprRaises:
    def __repr__(self):
        raise RuntimeError("no repr")

    __str__ = __repr__


VALUE_KINDS = ("int", "big", "nan", "inf", "surrogate", "nul", "bytes", "set", "repr", "none",
               "str", "circular", "tuplekey", "deep", "bool", "float", "nested")
JSON_SAFE = {"int", "nan", "inf", "surrogate", "nul", "none", "str", "bool", "float", "nested"}
# Never "t" (another change owns a non-string "t") and never "e" or "event".
FIELD_NAMES = ("store", "run", "lo", "hi", "v", "n", "harness", "chars", "seq", "msg", "tool")
EVENTS = ("show", "", "a\ud800", None, 5, b"show")
RECORD_MODES = ("ok", "ok", "ok", "parent_is_file", "path_is_dir", "readonly_dir", "missing_parent")


def _value(kind, param):
    if kind == "int":
        return param
    if kind == "big":
        return 10 ** 5000  # more digits than int-to-str allows
    if kind == "nan":
        return float("nan")
    if kind == "inf":
        return float("-inf") if param % 2 else float("inf")
    if kind == "surrogate":
        return "a\ud800b"
    if kind == "nul":
        return "a\x00b"
    if kind == "bytes":
        return b"\xff\xfe"
    if kind == "set":
        return {1, 2}
    if kind == "repr":
        return ReprRaises()
    if kind == "none":
        return None
    if kind == "str":
        return "x" * min(param, 100_000)
    if kind == "circular":
        a = []
        a.append(a)
        return a
    if kind == "tuplekey":
        return {(1, 2): 3}
    if kind == "deep":
        v = []
        for _ in range(min(param, 100_000)):
            v = [v]
        return v
    if kind == "bool":
        return bool(param)
    if kind == "float":
        return param * 1.5
    if kind == "nested":
        return {"a": [1, {"b": "\ud800"}], "c": None}
    raise Skip


def _json_safe(kind, param):
    return kind in JSON_SAFE or (kind == "deep" and param < 500)


def gen_metrics_record(rng):
    fields = {}
    for _ in range(rng.randint(0, 4)):
        param = rng.choice([0, 1, 3, 50, 10 ** 30, 100_000])
        fields[rng.choice(FIELD_NAMES)] = (rng.choice(VALUE_KINDS), param)
    return (rng.choice(RECORD_MODES), rng.randrange(len(EVENTS)), fields)


def check_metrics_record(case):
    mode, event_i, fields = case
    if mode not in RECORD_MODES or not 0 <= event_i < len(EVENTS):
        raise Skip
    if not all(isinstance(s, tuple) and len(s) == 2 and isinstance(s[1], int) for s in fields.values()):
        raise Skip
    event = EVENTS[event_i]
    values = {name: _value(*spec) for name, spec in fields.items()}
    safe = not isinstance(event, bytes) and all(_json_safe(*s) for s in fields.values())
    root = pathlib.Path(tempfile.mkdtemp(dir=TMP))
    path = root / "sub" / "m.jsonl"
    if mode == "parent_is_file":
        (root / "sub").write_text("a file")
    elif mode == "path_is_dir":
        path.mkdir(parents=True)
    elif mode == "readonly_dir":
        (root / "sub").mkdir()
        (root / "sub").chmod(0o500)
    elif mode == "missing_parent":
        path = root / "a" / "b" / "m.jsonl"
    old, metrics.PATH = metrics.PATH, path
    try:
        assert metrics.record(event, **values) is None
        events = metrics.read() if mode in ("ok", "missing_parent") else []
    finally:
        metrics.PATH = old
        if mode == "readonly_dir":
            (root / "sub").chmod(0o700)
    if mode in ("ok", "missing_parent"):
        lines = path.read_bytes().splitlines() if path.exists() else []
        for line in lines:
            json.loads(line)  # a failed record never leaves a partial line
        assert len(lines) <= 1, lines
        if safe:
            assert len(lines) == 1, "a value JSON can hold was not recorded"
            assert len(events) == (1 if isinstance(event, str) else 0), events


LOHI = (0, 1, 2, 3, 5, 8, -1, 10 ** 20, "3", 3.5, True, None)
VS = (2, 2.0, 1, None, "2", True)
IDS = ("s1", "s2", "", None, 7, ["s1"])
RAW_JUNK = (
    b"42", b'"s"', b"null", b"[1]", b"{", b"", b"   ", b"\x00\xff", b'\xff\xfe{"e":"x"}',
    b'{"e": 5}', b'{"e": "show"}', b'{"t": "zzz", "e": "x"}', b'{"t": "", "e": "show", "v": 2}',
    b"NaN", b"Infinity", b"x" * 100_000, b'{"e":"hook","spilled":true}\r', b"\xef\xbb\xbf{}",
    b'{"e":"show","store":"s1","run":"s1","lo":1,"hi":2}',  # legacy: no version
    b'{"e":"x","t":"2026-01-01T00:00:00"}', b'{"e":"show","v":2,"lo":{"a":1},"hi":[2]}',
)


def gen_metrics_read(rng):
    lines = []
    for _ in range(rng.randint(0, 10)):
        if rng.random() < 0.5:
            lines.append(("receipt", rng.randrange(len(VS)), rng.randrange(len(IDS)),
                          rng.randrange(len(IDS)), rng.randrange(len(LOHI)), rng.randrange(len(LOHI))))
        else:
            lines.append(("raw", rng.randrange(len(RAW_JUNK))))
    receipts = [line for line in lines if line[0] == "receipt"]
    if receipts and rng.random() < 0.7:  # ask about a span one receipt names
        _, _, s, r, a, b = rng.choice(receipts)
        ends = [LOHI[x] for x in (a, b) if type(LOHI[x]) is int and abs(LOHI[x]) < 100] or [0]
        lo = rng.choice(ends) + rng.randint(0, 1)
        query = (s, r, lo, lo + rng.randint(-1, 2))
    else:
        query = (rng.randrange(len(IDS)), rng.randrange(len(IDS)), rng.randint(-2, 9), rng.randint(-2, 9))
    return (lines, query, rng.choice(["\n", "\r\n"]))


def check_metrics_read(case):
    lines, (store_i, run_i, lo, hi), sep = case
    if sep not in ("\n", "\r\n"):
        raise Skip
    rendered, receipts = [], []
    for spec in lines:
        if spec[0] == "receipt" and len(spec) == 6:
            _, v, s, r, a, b = spec
            d = {"t": "2026-01-01T00:00:00", "e": "show", "v": VS[v], "store": IDS[s],
                 "run": IDS[r], "lo": LOHI[a], "hi": LOHI[b]}
            rendered.append(json.dumps(d).encode())
            receipts.append(d)
        elif spec[0] == "raw" and len(spec) == 2:
            rendered.append(RAW_JUNK[spec[1]])
        else:
            raise Skip
    path = TMP / "junk.jsonl"
    path.write_bytes(sep.encode().join(rendered))
    old, metrics.PATH = metrics.PATH, path
    try:
        for days in (None, 0, 1, 30, 365):
            for e in metrics.read(days):
                assert isinstance(e, dict) and isinstance(e.get("e"), str), e
        got = metrics.opened(IDS[store_i], IDS[run_i], lo, hi)
    finally:
        metrics.PATH = old
    want = any(
        d["v"] == 2 and d["store"] == IDS[store_i] and d["run"] == IDS[run_i]
        and type(d["lo"]) is int and type(d["hi"]) is int and d["lo"] <= lo <= hi <= d["hi"]
        for d in receipts
    )
    assert got is want, f"opened() said {got}, the receipts say {want}"


ENV_PIECES = ("", " ", "\t", "12", "-3", "+4", "4k", "1_000", "_1", "٣", "½", "²", "0x10",
              "1e3", "\n7\n", "- 1", "١٢", "9" * 5000, "0", "007", "ⅷ")


def gen_env(rng):
    return "".join(rng.choice(ENV_PIECES) for _ in range(rng.randint(0, 3)))


def check_env_int(raw):
    os.environ["NARU_PROP_INT"] = raw
    said = io.StringIO()
    try:
        with contextlib.redirect_stderr(said):
            got = metrics.env_int("NARU_PROP_INT", 7)
    finally:
        del os.environ["NARU_PROP_INT"]
    try:
        want, fell_back = int(raw), False
    except ValueError:
        want, fell_back = 7, True
    assert type(got) is int and got == want, (got, want)
    assert ("NARU_PROP_INT" in said.getvalue()) == fell_back, said.getvalue()


def gen_days(rng):
    if rng.random() < 0.5:
        return rng.choice([0, 1, 7, 30, 365, 10 ** 4, 10 ** 5])
    return 10 ** rng.randint(5, 12) + rng.randint(0, 9)


def check_read_days(days):
    """`naru stats N` passes any whole number N to metrics.read."""
    if days < 0:
        raise Skip
    path = TMP / "days.jsonl"
    path.write_text('{"t":"2026-01-01T00:00:00","e":"x"}\n')
    old, metrics.PATH = metrics.PATH, path
    try:
        assert isinstance(metrics.read(days), list)
    finally:
        metrics.PATH = old


# ------------------------------------------- 2. show receipts and citations
LIMIT = naru.SHOW_CHARS
SHOW_SIZES = (0, 1, 30, 120, 250, 330, 380, 420, 900)
SHOW_RUNS = ("run-a", "run b", "notes")  # a space exercises the quoted --run flag
SHOW_KINDS = ("note", "tool", "agent_observation")
SHOW_RUN_ARGS = (None, "run-a", "run b", "nope")
HEADER = re.compile(r"--- \[(\d+)\] ")


def gen_show(rng):
    rows = [(rng.randrange(3), rng.randrange(3), rng.randrange(len(SHOW_SIZES)))
            for _ in range(rng.randint(1, 9))]
    shows = []
    for _ in range(rng.randint(1, 4)):
        lo = rng.randint(0, len(rows) + 1)
        hi = rng.choice([-1, lo + rng.randint(-1, len(rows))])  # -1: no HI argument
        run_i = rng.choices(range(len(SHOW_RUN_ARGS)), [1, 3, 3, 1])[0]
        shows.append((lo, hi, run_i, rng.choice([-1, 0, 7, 399, 5000])))
    # absolute=0: a and b index the cited run's own rows; absolute=1: raw seqs.
    claims = [(rng.randrange(2), rng.randint(0, len(rows)), rng.randint(0, len(rows)), int(rng.random() < 0.25))
              for _ in range(rng.randint(1, 5))]
    return (rows, shows, claims)


def _content(i, size):
    letters = "abcdefghij klmnopqrst\n"
    body = f"r{i}:" + "".join(letters[(i * 7 + j * 13) % len(letters)] for j in range(size))
    return body[:size]


def _parse_show(out):
    """Return the printed blocks [(seq, is_slice, body)] and the pointer line."""
    blocks, pointer, cur = [], None, None
    for line in out.split("\n"):
        m = HEADER.match(line)
        if m:
            cur = [int(m.group(1)), " | chars " in line, []]
            blocks.append(cur)
        elif line.startswith("[naru: not done"):
            pointer, cur = line, None
        elif cur is not None:
            cur[2].append(line)
    if blocks and pointer is None and blocks[-1][2][-1:] == [""]:
        blocks[-1][2].pop()  # the newline print() put after the last block
    return [(seq, sliced, "\n".join(body)) for seq, sliced, body in blocks], pointer


def run_show_case(case, check_claims):
    rows, shows, claims = case
    reset_store()
    s = msmod.MemorySurface(str(naru.DB))
    model = []
    for i, (run_i, kind_i, size_i) in enumerate(rows):
        content = _content(i, SHOW_SIZES[size_i])
        seq = s.append("tool", content, kind=SHOW_KINDS[kind_i], session_id=SHOW_RUNS[run_i],
                       created_at=f"2026-01-01T00:00:{i:02d}")
        model.append({"seq": seq, "run": SHOW_RUNS[run_i], "kind": SHOW_KINDS[kind_i], "content": content})
    store_id = s.store_id
    s.close()
    spans = []  # (run, first, last) of each print of whole rows, read from the output
    for lo, hi, run_i, at in shows:
        run = SHOW_RUN_ARGS[run_i]
        argv = ["show", str(lo)] + ([str(hi)] if hi >= 0 else [])
        argv += (["--run", run] if run else []) + (["--at", str(at)] if at >= 0 else [])
        before = len(metrics.read())
        code, out, _ = run_cli(argv)
        events = metrics.read()[before:]
        assert code == 0, (argv, code)
        last = hi if hi >= 0 else lo
        want = [r for r in model if lo <= r["seq"] <= last
                and (r["run"] == run if run else not r["kind"].startswith("agent_"))]
        blocks, pointer = _parse_show(out)
        receipts = [e for e in events if e["e"] == "show"]
        parts = [e for e in events if e["e"] == "show_part"]
        if not want:
            assert not blocks and not events, (argv, out, events)
            continue
        if blocks and blocks[0][1]:
            row, start = want[0], max(at, 0)
            assert len(blocks) == 1 and blocks[0][0] == row["seq"], (argv, out)
            assert not receipts, f"a slice wrote a receipt: {receipts}"
            assert [(e["seq"], e["store"], e["run"]) for e in parts] == [(row["seq"], store_id, run)], parts
            assert blocks[0][2] == row["content"][start:start + LIMIT], "the slice is not the asked part"
            assert len(row["content"]) > LIMIT - 100, "a row that fits was printed in slices"
            continue
        printed = [b[0] for b in blocks]
        assert printed and not any(b[1] for b in blocks), (argv, out)
        assert printed == [r["seq"] for r in want[:len(printed)]], f"printed {printed}, not a prefix of the span"
        for (_, _, body), r in zip(blocks, want):
            assert body == r["content"], f"seq {r['seq']} was cut"
        assert sum(len(r["content"]) for r in want[:len(printed)]) <= LIMIT, "printed past the limit"
        assert not parts, parts
        assert len(receipts) == 1, receipts
        e = receipts[0]
        got = (e.get("v"), e.get("store"), e.get("run"), e.get("lo"), e.get("hi"))
        assert got == (2, store_id, run, printed[0], printed[-1]), f"receipt {got} for printed {printed}"
        if len(printed) < len(want):
            nxt = f"naru show {want[len(printed)]['seq']} {want[-1]['seq']}"
            assert pointer and nxt in pointer, f"no pointer to the rest: {pointer!r}"
        else:
            assert pointer is None, pointer
        spans.append((run, printed[0], printed[-1]))
    if not check_claims:
        return
    for run_i, a, b, absolute in claims:
        run = SHOW_RUN_ARGS[1 + run_i % 2]
        in_run = {r["seq"] for r in model if r["run"] == run}
        if not absolute and in_run:
            own = sorted(in_run)
            a, b = own[a % len(own)], own[b % len(own)]
        code, _, err = run_cli(["claim", f"fact {a} {b}", "--run", run, "--source", f"{a}:{b}"])
        covered = any(r == run and lo <= a <= b <= hi for r, lo, hi in spans)
        want_ok = a <= b and covered and a in in_run and b in in_run
        assert (code == 0) == want_ok, (
            f"claim --run {run!r} --source {a}:{b} exit {code}; printed spans {spans}; {err.strip()}")


# ---------------------------------------------------------------- 3. prune
PRUNE_AGES = (None, 0, 3, 29, 31, 60, 400)  # days; never equal to a cutoff below
PRUNE_DAYS = (2, 30, 100)
PRUNE_KINDS = ("note", "tool", "agent_state", "claim", "claim", "skill")
PRUNE_RUNS = ("r1", "r2", None)
CURATED = ("claim", "skill")


def gen_prune(rng):
    rows = []
    for i in range(rng.randint(1, 14)):
        kind_i = rng.randrange(len(PRUNE_KINDS))
        curated = PRUNE_KINDS[kind_i] in CURATED
        cite = (rng.randrange(i), rng.randrange(i)) if i and curated and rng.random() < 0.6 else None
        verdict = rng.choice([0, 1, -1, -2]) if curated else 0
        rows.append((kind_i, rng.randrange(3), rng.randrange(len(PRUNE_AGES)), verdict, cite,
                     int(rng.random() < 0.1)))
    return (rng.choice(["ms", "ms", "cli"]), rng.randrange(len(PRUNE_DAYS)), rows)


def _build_prune_store(m, rows, now):
    model = []
    for idx, (kind_i, run_i, age_i, verdict, cite, big) in enumerate(rows):
        kind, run, age = PRUNE_KINDS[kind_i], PRUNE_RUNS[run_i], PRUNE_AGES[age_i]
        if verdict not in (0, 1, -1, -2) or (kind not in CURATED and verdict):
            raise Skip
        created = None if age is None else (now - timedelta(days=age)).isoformat(timespec="seconds")
        source = {}
        if kind in CURATED and isinstance(cite, tuple) and len(cite) == 2:
            i, j = sorted(cite)
            if j < idx and model[i]["run"] is not None and model[i]["run"] == model[j]["run"]:
                source = {"source_run_id": model[i]["run"], "source_seq_lo": model[i]["seq"],
                          "source_seq_hi": model[j]["seq"]}
        seq = m.append("agent", f"row {idx} {kind}", kind=kind, session_id=run, created_at=created,
                       payload=("P" * 4100) if big else None, **source)
        if verdict == 1:
            assert m.decide(seq, True) == 1
        elif verdict == -1:
            assert m.decide(seq, False) == 1
        elif verdict == -2:
            assert m.reject(seq) == 1
        model.append({"seq": seq, "kind": kind, "run": run, "created": created, "verdict": verdict,
                      "source": source})
    return model


def _snapshot(m):
    return {r["seq"]: r for r in m.sql_query(
        "SELECT seq, LENGTH(content) AS n, payload_path FROM conversation_history")}


def _prune_reference(model, cutoff):
    """ADR 0005: age prunes, except a decided claim and the trace a pending or
    promoted claim cites."""
    def cited(r):
        return any(c["kind"] in CURATED and c["verdict"] in (0, 1) and c["source"]
                   and c["source"]["source_run_id"] == r["run"]
                   and c["source"]["source_seq_lo"] <= r["seq"] <= c["source"]["source_seq_hi"]
                   for c in model)
    return {r["seq"] for r in model
            if r["created"] is not None and r["created"] < cutoff
            and not (r["kind"] in CURATED and r["verdict"] != 0) and not cited(r)}


def check_prune(case):
    mode, day_i, rows = case
    days, now = PRUNE_DAYS[day_i], datetime.now()
    cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")
    if mode == "ms":
        m = msmod.MemorySurface(":memory:")
        try:
            model = _build_prune_store(m, rows, now)
            before = _snapshot(m)
            n, chars, kept = m.prune_preview(cutoff)
            removed = m.prune(cutoff)
            after = _snapshot(m)
            blobs = {s: pathlib.Path(r["payload_path"]).exists() for s, r in before.items() if r["payload_path"]}
        finally:
            m.close()
    elif mode == "cli":
        reset_store()
        m = msmod.MemorySurface(str(naru.DB))
        try:
            model = _build_prune_store(m, rows, now)
            before = _snapshot(m)
        finally:
            m.close()
        code, out, _ = run_cli(["prune", str(days), "--dry-run"])
        assert code == 0, out
        would = re.search(r"would remove : (\d+) rows, ([\d,]+) chars", out)
        n, chars = int(would.group(1)), int(would.group(2).replace(",", ""))
        kept = int(re.search(r"would keep   : (\d+) rows", out).group(1))
        code, out, _ = run_cli(["prune", str(days)])
        assert code == 0, out
        did = re.search(r"removed (\d+) rows", out)
        removed = int(did.group(1)) if did else 0
        m = msmod.MemorySurface(str(naru.DB))
        try:
            after = _snapshot(m)
        finally:
            m.close()
        blobs = {s: pathlib.Path(r["payload_path"]).exists() for s, r in before.items() if r["payload_path"]}
    else:
        raise Skip
    doomed = _prune_reference(model, cutoff)
    gone = set(before) - set(after)
    for r in model:
        if r["kind"] in CURATED and r["verdict"] != 0:
            assert r["seq"] in after, f"pruned decided claim {r}"
    assert gone == doomed, f"prune removed {sorted(gone)}; the keep rule removes {sorted(doomed)}"
    assert n == removed == len(doomed), f"preview said {n}, prune removed {removed}, rule says {len(doomed)}"
    assert chars == sum(before[s]["n"] for s in doomed), "preview chars differ from what prune removed"
    assert kept == len(after), f"preview kept {kept}, {len(after)} rows remain"
    for s, exists in blobs.items():
        assert exists == (s in after), f"blob of seq {s}: exists={exists}, row kept={s in after}"


# ---------------------------------------------------- 4. archive and words
VOCAB = ("flag", "kernel", "budget", "sqlite", "spill", "harness", "token", "codex", "prune",
         "release.sh", "content-type", "snake_case")
NOISE = ("the", "a", "of", "with", "about", "should", "abc", "x9", "is", "ok")  # never significant
DECOS = ("", "", ".", ",", "-", "_", "..", "!", ".-_", "?")
WORD_PIECES = ("a", "B", "z", "0", "9", ".", "-", "_", " ", "\n", "é", "Ǆ", ",", "flag.",
               "release.sh", "content-type", "x.y.z.", "...", "---", "a-b-c-", "about", "ÀBCD",
               "abcd_", "1234.", "İstanbul")


def gen_words(rng):
    def text():
        return "".join(rng.choice(WORD_PIECES) for _ in range(rng.randint(0, 12)))
    return (text(), rng.randrange(len(VOCAB)), rng.randrange(len(DECOS)), text())


def check_words(case):
    left, word_i, deco_i, right = case
    text = f"{left} {VOCAB[word_i]}{DECOS[deco_i]} {right}"
    words = msmod._words(text)
    for w in words:
        assert not w.endswith((".", "-", "_")), f"{w!r} from {text!r}"
        assert len(w) >= 4 and w not in msmod._STOPWORDS, w
        assert re.fullmatch(r"[a-z0-9][a-z0-9_.-]*", w), w
    assert VOCAB[word_i] in words, f"{VOCAB[word_i]!r} lost from {text!r}: {sorted(words)}"


SCOPES = (None, "o/r", "o/x")
ARCHIVE_KINDS = ("claim", "claim", "claim", "skill", "note")


def _tokens(rng, lo, hi):
    return [(rng.randrange(len(VOCAB) + len(NOISE)), rng.randrange(len(DECOS)), rng.randrange(3))
            for _ in range(rng.randint(lo, hi))]


def gen_archive(rng):
    rows = [(rng.randrange(len(ARCHIVE_KINDS)), rng.choice([0, 1, -1, -2]), rng.randrange(3),
             _tokens(rng, 1, 6)) for _ in range(rng.randint(0, 20))]
    return (rows, _tokens(rng, 0, 6), rng.randrange(3), rng.choice([1, 2, 3, 5]))


def _render(tokens):
    words = VOCAB + NOISE
    out = []
    for word_i, deco_i, case in tokens:
        w = words[word_i] + DECOS[deco_i]
        out.append(w.upper() if case == 1 else w.capitalize() if case == 2 else w)
    return " ".join(out)


def _vocab_of(tokens):
    return {VOCAB[w] for w, _, _ in tokens if w < len(VOCAB)}


def check_archive(case):
    rows, query, scope_i, k = case
    if k < 1:
        raise Skip
    m = msmod.MemorySurface(":memory:")
    try:
        info = {}
        for kind_i, verdict, row_scope, tokens in rows:
            kind = ARCHIVE_KINDS[kind_i]
            if verdict not in (0, 1, -1, -2):
                raise Skip
            seq = m.append("agent", _render(tokens), kind=kind, scope=SCOPES[row_scope],
                           created_at="2026-01-01T00:00:00")
            if kind != "note" and verdict:
                assert (m.decide(seq, verdict == 1) if verdict in (1, -1) else m.reject(seq)) == 1
            info[seq] = (kind, verdict if kind != "note" else 0, SCOPES[row_scope], _vocab_of(tokens))
        hits = m.archive(_render(query), SCOPES[scope_i], k=k)
    finally:
        m.close()
    terms = _vocab_of(query)
    need = min(2, len(terms))
    qualifying = {s for s, (kind, v, sc, words) in info.items()
                  if terms and kind == "claim" and v in (0, -1)
                  and (sc is None or sc == SCOPES[scope_i]) and len(terms & words) >= need}
    seqs = [h.seq for h in hits]
    assert len(seqs) == len(set(seqs)) and len(seqs) <= k, seqs
    for s in seqs:
        assert s in qualifying, f"hit {s} {info[s]} does not qualify for {sorted(terms)}"
    assert len(seqs) == min(k, len(qualifying)), f"{len(seqs)} hits, {len(qualifying)} claims qualify"


# ----------------------------------------- 5. unmeasured values stay None
QUESTION = {
    "question_id": "q1", "question_type": "single-session-user",
    "question": "What colour is the door?", "answer": "red",
    "question_date": "2023/05/01 (Mon) 10:00",
    "haystack_dates": ["2023/04/10 (Mon) 17:50"], "haystack_session_ids": ["s1"],
    "haystack_sessions": [[{"role": "user", "content": "The door is red."}]],
}
FAKE_OUTCOMES = ("ok", "ok", "ok", "nocost", "error", "died", "empty")
COSTS = (0.0, 0.0012, 0.25)
VOTE_TEXTS = ("CORRECT", "WRONG", "CORRECT\nIt matches.", "maybe")


class FakeBackend(backend._Retrying):
    """A provider whose every attempt follows a script.

    ok: reports usage and cost, answers. nocost: reports usage, no cost.
    error: reports usage and cost, then fails (is_error). died: fails before
    reporting anything. empty: reports usage and cost, answers nothing.
    """

    label = "fake"

    def __init__(self, script, replies, retries):
        super().__init__(retries=retries)
        self.script, self.replies, self.spent = list(script), list(replies), []

    def _once(self, prompt, system=None):
        kind, cost = self.script.pop(0) if self.script else ("ok", 0.001)
        self.spent.append((kind, cost))
        if kind == "died":
            return None
        self.usage.add({"input_tokens": 120, "output_tokens": 4}, None if kind == "nocost" else cost)
        if kind == "error":
            return None
        if kind == "empty":
            return ""
        return self.replies.pop(0) if self.replies else "CORRECT"


def gen_bench_row(rng):
    def script():
        return [(rng.randrange(len(FAKE_OUTCOMES)), rng.randrange(len(COSTS))) for _ in range(rng.randint(0, 6))]
    votes = [rng.randrange(len(VOTE_TEXTS)) for _ in range(rng.randint(0, 3))]
    return (script(), script(), votes, rng.randint(1, 3), int(rng.random() < 0.15))


def _spent(b):
    known = all(kind not in ("died", "nocost") for kind, _ in b.spent)
    total = 0.0
    for kind, cost in b.spent:
        if kind not in ("died", "nocost"):
            total += cost
    return known, total


def check_bench_row(case):
    a_script, j_script, votes, retries, judge_breaks = case
    if retries < 1:
        raise Skip
    answerer = FakeBackend([(FAKE_OUTCOMES[k], COSTS[c]) for k, c in a_script], ["red"], retries)
    judge = FakeBackend([(FAKE_OUTCOMES[k], COSTS[c]) for k, c in j_script],
                        [VOTE_TEXTS[v] for v in votes], retries)
    made = []

    def fake_get_backend(*args, **kwargs):
        if not made:
            made.append(answerer)
            return answerer
        if judge_breaks:
            raise RuntimeError("the judge backend could not start")
        made.append(judge)
        return judge

    old, bench.get_backend = bench.get_backend, fake_get_backend
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            row = bench.one(QUESTION, "full", "model", "judge", 1, 1000, False,
                            backend="command", backend_command="fake")
    finally:
        bench.get_backend = old
    m_known, m_raw = _spent(answerer)
    j_known, j_raw = _spent(judge) if any(b is judge for b in made) else (True, 0.0)
    assert (row["cost"] is None) == (not m_known), f"model cost {row['cost']}, known={m_known}"
    if m_known:
        assert row["cost"] == round(m_raw, 4), (row["cost"], m_raw)
    assert (row["judge_cost"] is None) == (not j_known), f"judge cost {row['judge_cost']}, known={j_known}"
    if j_known:
        assert row["judge_cost"] == round(j_raw, 4), (row["judge_cost"], j_raw)
    both = m_known and j_known
    assert (row["task_cost_usd"] is None) == (not both), f"task cost {row['task_cost_usd']}, known={both}"
    if both:
        assert row["task_cost_usd"] == round(m_raw + j_raw, 4)
    assert isinstance(row["latency_ms"], (int, float)) and row["latency_ms"] >= 0


REPORT_KINDS = ("ok", "ok", "model_unknown", "judge_unknown", "crashed", "judge_never_ran")


def gen_report(rng):
    rows = [(rng.randrange(len(REPORT_KINDS)), int(rng.random() < 0.6), int(rng.random() < 0.2),
             int(rng.random() < 0.1), rng.randrange(3), rng.randrange(3)) for _ in range(rng.randint(1, 6))]
    return (rows, rng.randrange(2), rng.randrange(2))


def _report_row(i, kind, correct, errors, judge_errors, cost_i, judge_i):
    row = {
        "qid": f"q{i}", "type": "single-session-user", "correct": bool(correct), "errors": errors,
        "judge_errors": judge_errors, "billed_input": 1000, "turns": 1, "output": 10,
        "peak_view_tokens": 0, "cache_read": 0, "call_retries": 0, "empty_retries": 0,
        "cost": (0.0, 0.0123, 0.5)[cost_i], "judge_cost": (0.0, 0.001, 0.02)[judge_i], "latency_ms": 50.0,
    }
    if kind == "model_unknown":
        row["cost"] = None
    elif kind == "judge_unknown":
        row["judge_cost"] = None
    elif kind == "judge_never_ran":
        row["judge_cost"] = 0.0
    elif kind == "crashed":  # the row bench.main writes when a worker dies
        row.update(correct=False, errors=1, judge_errors=0, billed_input=None, output=None, cost=None,
                   judge_cost=None, latency_ms=None, turns=0, cache_read=None)
    row["task_success"] = bool(row["correct"] and not row["errors"] and not row["judge_errors"])
    row["task_cost_usd"] = (None if row["cost"] is None or row["judge_cost"] is None
                            else round(row["cost"] + row["judge_cost"], 4))
    return row


def check_report(case):
    specs, floor_i, measured = case
    rows = [_report_row(i, REPORT_KINDS[s[0]], *s[1:]) for i, s in enumerate(specs)]
    floor = (None, 1200)[floor_i]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        bench.report(rows, "full", floor, measured=bool(measured))
    out = out.getvalue()
    if not rows:
        assert out == "", out
        return
    unknown = not measured or any(r["cost"] is None or r["judge_cost"] is None for r in rows)
    if unknown:
        assert "cost not measurable" in out and "$" not in out, out
    else:
        total = sum(r["cost"] for r in rows) + sum(r["judge_cost"] for r in rows)
        assert f"${total:.2f} total" in out, out
        wins = sum(r["task_success"] for r in rows)
        if wins:
            per = sum(r["task_cost_usd"] for r in rows) / wins  # every row's cost over the successes
            assert f"task cost / successful task ${per:.4f}" in out, out
        else:
            assert "task cost / successful task not measurable" in out, out
    if floor is None or not measured:
        assert "net-of-harness not measurable" in out, out
    else:
        assert re.search(r"net-of-harness\s+[\d,]+/q", out), out


LATENCIES = (None, 80.0, 100.0, 250.0)
EXP_COSTS = (None, 0.0, 0.01, 0.2)
EXP_CONFIG = {
    "split": "oracle", "qtype": None, "model": "test-model", "judge_model": "test-judge",
    "resolved_backend": "test", "backend": "test", "backend_fingerprint": "answerer",
    "judge_resolved_backend": "test", "judge_backend": "test", "judge_backend_fingerprint": "judge",
    "budget": 100, "max_turns": 3, "harness_floor": 100, "workers": 1, "no_rubric": False,
    "no_index": False, "rag_k": 8, "rsm_k": 6, "rsm_tau": 0.85, "rsm_chunk_turns": 5,
    "rsm_budget": 4000, "pricing_version": None, "context_policy": "deterministic",
}


def gen_experiment(rng):
    n = rng.randint(1, 8)

    def run():
        return [(int(rng.random() < 0.6), int(rng.random() < 0.15), int(rng.random() < 0.1),
                 rng.randrange(len(LATENCIES)), rng.randrange(len(EXP_COSTS))) for _ in range(n)]
    return (run(), run(), int(rng.random() < 0.85))


def _write_run(name, rows, tokens_measured):
    path = TMP / f"{name}.json"
    path.write_text(json.dumps({
        "config": {**EXP_CONFIG, "tokens_measured": bool(tokens_measured)},
        "rows": [{"qid": f"q{i}", "arm": "naru", "correct": bool(ok), "errors": e, "judge_errors": j,
                  "task_success": bool(ok and not e and not j), "latency_ms": LATENCIES[li],
                  "task_cost_usd": EXP_COSTS[ci]} for i, (ok, e, j, li, ci) in enumerate(rows)],
    }))
    return path


def _experiment_case(case):
    base, cand, tokens_measured = case
    if len(base) != len(cand) or not base:
        raise Skip
    bpath, cpath = _write_run("baseline", base, tokens_measured), _write_run("candidate", cand, tokens_measured)
    return base, cand, tokens_measured, bpath, cpath


def check_experiment_unmeasured(case):
    base, cand, tokens_measured, bpath, cpath = _experiment_case(case)
    result = experiment.compare_runs(bpath, cpath)
    for side, rows in (("baseline", base), ("candidate", cand)):
        got = result[side]["metrics"]
        lats = [LATENCIES[r[3]] for r in rows if LATENCIES[r[3]] is not None]
        want = round(sum(lats) / len(lats), 6) if lats else None
        assert got["latency_ms_mean"] == want, f"{side} latency {got['latency_ms_mean']}, want {want}"
        costs = [EXP_COSTS[r[4]] for r in rows]
        wins = sum(bool(ok and not e and not j) for ok, e, j, _, _ in rows)
        measured = bool(tokens_measured) and all(c is not None for c in costs)
        want = round(sum(costs) / wins, 6) if measured and wins else None
        assert got["task_cost_usd_per_success"] == want, f"{side} cost/success {got['task_cost_usd_per_success']}, want {want}"
        assert got["cost_status"] == ("measured" if measured else "unknown"), got["cost_status"]
    missing = any(result[s]["metrics"][key] is None for s in ("baseline", "candidate")
                  for key in ("latency_ms_mean", "task_cost_usd_per_success"))
    if missing:
        assert result["adoption"]["decision"] != "go", "an unmeasured value let the decision go"


def check_experiment_pairing(case):
    base, cand, _, bpath, cpath = _experiment_case(case)
    paired = experiment.compare_runs(bpath, cpath)["paired"]
    usable = [i for i in range(len(base)) if not (base[i][1] or base[i][2]) and not (cand[i][1] or cand[i][2])]
    b_only = sum(1 for i in usable if base[i][0] and not cand[i][0])
    c_only = sum(1 for i in usable if cand[i][0] and not base[i][0])
    assert paired["usable_questions"] == len(usable), "an errored row reached the pairing"
    assert (paired["baseline_only_successes"], paired["candidate_only_successes"]) == (b_only, c_only), paired
    assert abs(paired["mcnemar_p_value"] - round(mcnemar_oracle(b_only, c_only), 6)) <= 1e-6, paired
    swapped = experiment.compare_runs(cpath, bpath)["paired"]
    assert (swapped["baseline_only_successes"], swapped["candidate_only_successes"]) == (c_only, b_only)
    assert swapped["mcnemar_p_value"] == paired["mcnemar_p_value"], "swapping the arms changed p"


class ScriptedClaude(backend.Backend):
    """The Claude adapter with its subprocess replaced by scripted stdout."""

    def _run(self, argv, prompt, *args, **kwargs):
        return self.replies.pop(0) if self.replies else None

    def _complain(self, msg):
        pass


FLOOR_KINDS = ("good", "good", "empty", "is_error_empty", "is_error_tokens", "died", "garbage")
NO_USAGE_KINDS = ("good", "no_usage_key", "usage_null", "usage_empty")


def _floor_reply(kind, tokens, cache):
    usage = {"input_tokens": tokens, "cache_read_input_tokens": cache}
    return {
        "good": {"result": "ok", "usage": usage, "total_cost_usd": 0.001},
        "empty": {"result": "", "usage": usage, "total_cost_usd": 0.001},
        "is_error_empty": {"is_error": True, "result": "rate limited", "usage": {}, "total_cost_usd": 0.0},
        "is_error_tokens": {"is_error": True, "result": "overloaded", "usage": usage, "total_cost_usd": 0.001},
        "no_usage_key": {"result": "ok", "total_cost_usd": 0.001},
        "usage_null": {"result": "ok", "usage": None},
        "usage_empty": {"result": "ok", "usage": {}, "total_cost_usd": 0.001},
        "died": None,
        "garbage": "not json",
    }[kind]


def _measure(kinds, retries, tokens, cache):
    replies = []
    for kind in kinds:
        reply = _floor_reply(kind, tokens, cache)
        replies.append(reply if reply is None or isinstance(reply, str) else json.dumps(reply))
    b = ScriptedClaude(retries=retries)
    b.replies = replies
    old, backend.get_backend = backend.get_backend, lambda *a, **k: b
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            return backend.measure_floor()
    finally:
        backend.get_backend = old


def gen_floor(rng):
    kinds = [rng.randrange(len(FLOOR_KINDS)) for _ in range(rng.randint(1, 4))]
    return (kinds, rng.randint(1, 3), rng.choice([1, 900, 15000]), rng.choice([0, 3000]))


def check_floor(case):
    kind_is, retries, tokens, cache = case
    if retries < 1 or tokens < 1:
        raise Skip
    kinds = [FLOOR_KINDS[i] for i in kind_is]
    got = _measure(kinds, retries, tokens, cache)
    failed, want = False, None
    for kind in (kinds + ["died"] * retries)[:retries]:  # a missing reply is a dead call
        if kind == "good":
            want = None if failed else tokens + cache
            break
        if kind != "empty":
            failed = True
    assert got != 0, "an unmeasured floor read as 0"
    assert got == want, f"floor {got}, want {want}"


def gen_floor_no_usage(rng):
    return ([rng.randrange(len(NO_USAGE_KINDS)) for _ in range(rng.randint(1, 2))], rng.randint(1, 2))


def check_floor_no_usage(case):
    kind_is, retries = case
    if retries < 1:
        raise Skip
    got = _measure([NO_USAGE_KINDS[i] for i in kind_is], retries, 900, 0)
    assert got is None or got > 0, f"measure_floor() returned {got!r} for a reply with no usage"


# --------------------------------------------------- 6. pairing and McNemar
def gen_mcnemar(rng):
    pa, pb = rng.random(), rng.random()
    return [(int(rng.random() < 0.9), int(rng.random() < pa), int(rng.random() < 0.9), int(rng.random() < pb))
            for _ in range(rng.randint(0, 40))]


def check_mcnemar(case):
    a = {f"q{i}": bool(x) for i, (in_a, x, _, _) in enumerate(case) if in_a}
    b = {f"q{i}": bool(y) for i, (_, _, in_b, y) in enumerate(case) if in_b}
    a_only, b_only, p = noise.mcnemar(a, b)
    shared = a.keys() & b.keys()
    assert a_only == sum(a[q] and not b[q] for q in shared), a_only
    assert b_only == sum(b[q] and not a[q] for q in shared), b_only
    assert 0.0 <= p <= 1.0, p
    assert abs(p - mcnemar_oracle(a_only, b_only)) <= 1e-9, (p, mcnemar_oracle(a_only, b_only))
    assert noise.mcnemar(b, a) == (b_only, a_only, p), "swapping the arms did not mirror"


SEP_ARMS = ("full", "rag", "naru")
PAIR_LINE = re.compile(r"^\s+(\S+)\s+vs\s+(\S+)\s+([\d.]+) pts to (\S+)\s+\S+ only (\d+), \S+ only (\d+)"
                       r"\s+p=([\d.]+)\s+(.+)$")
NO_SHARED = re.compile(r"^\s+(\S+)\s+vs\s+(\S+)\s+no shared questions")


def gen_separability(rng):
    arms = tuple(rng.sample(SEP_ARMS, rng.randint(2, 3)))
    n, rows = rng.randint(1, 16), []
    for arm_i in range(len(arms)):
        skill = rng.random()
        for q in range(n):
            if rng.random() < 0.9:
                rows.append((arm_i, q, int(rng.random() < skill), int(rng.random() < 0.15), int(rng.random() < 0.08)))
    return (arms, rows)


def _separability(rows, arms):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        bench.separability(rows, list(arms))
    pairs, dropped = {}, None
    for line in out.getvalue().splitlines():
        m = PAIR_LINE.match(line)
        if m:
            a, b, gap, ahead, ao, bo, p, mark = m.groups()
            pairs[(a, b)] = {"gap": gap, "ahead": ahead, "a_only": int(ao), "b_only": int(bo), "p": p,
                             "real": mark.startswith("REAL")}
        elif NO_SHARED.match(line):
            pairs[NO_SHARED.match(line).groups()] = None
        elif "dropped from the pairing" in line:
            dropped = line.split(": ", 1)[1]
    return out.getvalue(), pairs, dropped


def check_separability(case):
    arms, specs = case
    if len(set(arms)) != len(arms) or not set(arms) <= set(SEP_ARMS):
        raise Skip
    if any(not 0 <= s[0] < len(arms) for s in specs) or len({(s[0], s[1]) for s in specs}) != len(specs):
        raise Skip
    rows = [{"arm": arms[a], "qid": f"q{q}", "correct": bool(c), "errors": e, "judge_errors": j}
            for a, q, c, e, j in specs]
    out, pairs, dropped = _separability(rows, arms)
    clean = {arm: {} for arm in arms}
    errored = {arm: 0 for arm in arms}
    for r in rows:
        if r["errors"] or r["judge_errors"]:
            errored[r["arm"]] += 1
        else:
            clean[r["arm"]][r["qid"]] = r["correct"]
    with_rows = [a for a in arms if clean[a]]
    if len(with_rows) < 2:
        assert out == "", out
        return
    alpha = 0.05 / comb(len(arms), 2)
    assert set(pairs) == set(itertools.combinations(with_rows, 2)), (sorted(pairs), with_rows)
    for a, b in itertools.combinations(with_rows, 2):
        shared = clean[a].keys() & clean[b].keys()
        if not shared:
            assert pairs[(a, b)] is None, pairs[(a, b)]
            continue
        ao = sum(clean[a][q] and not clean[b][q] for q in shared)
        bo = sum(clean[b][q] and not clean[a][q] for q in shared)
        got = pairs[(a, b)]
        assert (got["a_only"], got["b_only"]) == (ao, bo), f"{a} vs {b}: {got}, clean rows give {ao}, {bo}"
        p = noise.mcnemar(clean[a], clean[b])[2]
        assert got["p"] == f"{p:.3f}" and got["real"] == (p < alpha), got
    want_dropped = ", ".join(f"{a} {d}" for a, d in errored.items() if d) or None
    assert dropped == want_dropped, (dropped, want_dropped)
    flipped = [{**r, "correct": not r["correct"]} if r["errors"] or r["judge_errors"] else r for r in rows]
    assert _separability(flipped, arms)[0] == out, "an errored row's verdict changed the output"
    _, mirror, _ = _separability(rows, arms[::-1])
    for (a, b), got in pairs.items():
        other = mirror[(b, a)]
        if got is None:
            assert other is None
            continue
        assert (other["a_only"], other["b_only"]) == (got["b_only"], got["a_only"]), (got, other)
        assert (other["p"], other["real"], other["gap"]) == (got["p"], got["real"], got["gap"]), (got, other)
        if float(got["gap"]) > 0:
            assert other["ahead"] == got["ahead"], (got, other)


LOST = None  # a vote whose retries ran out: the backend counts an error and returns ""
JUDGE_VOTES = ("CORRECT", "WRONG", "CORRECT\nIt matches the gold answer.", "wrong", "", "Maybe", LOST)


class VoteBackend:
    def __init__(self, votes):
        self.usage = backend.Usage()
        self.votes = list(votes)

    def __call__(self, prompt, system=None, nudge=None):
        vote = self.votes.pop(0)
        if vote is LOST:
            self.usage.errors += 1
            return ""
        return vote


def check_judge(case):
    votes = [JUDGE_VOTES[i] for i in case]
    b = VoteBackend(votes)
    verdict = bench.judge({"question": "What colour?", "answer": "red"}, "red", b, votes=3)
    yes = no = lost = 0
    for vote in votes:
        lines = (vote or "").strip().splitlines()
        word = lines[0].strip().upper() if lines else ""
        if word == "CORRECT":
            yes += 1
        elif word == "WRONG":
            no += 1
        else:
            lost += 1
        if yes == 2 or no == 2:
            break
    assert verdict is (yes == 2), (verdict, yes, no)
    if yes == 2 or no == 2:
        assert b.usage.errors == 0, f"a lost vote with a majority dropped the row ({b.usage.errors} errors)"
        assert b.usage.call_retries == lost, b.usage.call_retries
    else:
        assert b.usage.errors == lost, f"{b.usage.errors} judge errors for {lost} lost votes"


# ---------------------------------------------------------------- 7. kernel
KERNEL_SIZES = (0, 3, 9000, 200_000)
KERNEL_CELLS = (
    "print('ok')",
    "print('x' * {n})",
    "import sys; sys.stdout.write('é' * {n})",
    "raise ValueError('bad ' * {small})",
    "raise SystemExit({small})",
    "import sys; sys.exit('bye')",
    "raise KeyboardInterrupt",
    "raise GeneratorExit",
    "raise BaseException('base')",
    "1 / 0",
    "def (:",
    "def f():\n    return f()\nf()",
    "big = 10 ** 5000",
    "print(10 ** 5000)",
    "s = {{1, 2}}",
    "o = object()",
    "b = b'\\xff' * {small}",
    "nan = float('nan')",
    "f = lambda: 1",
    "rows = [{{'seq': i}} for i in range({n})]",
    "bad = type('Bad', (), {{'__len__': lambda s: 1 / 0, '__repr__': lambda s: 1 / 0}})()",
    "badlist = type('BadList', (list,), {{'__getitem__': lambda s, i: 1 / 0, "
    "'__len__': lambda s: 1 / 0}})([1])",
    "class E(Exception):\n    def __str__(self):\n        raise ValueError('no str')\nraise E()",
    "import json; print(json.dumps(object()))",
    "print(undefined_name)",
    "headline({small}, {small}, {small})",
    "headline('fine')",
    "headline(object())",
    "print('\\ud800')",
    "for i in range({small}): print('line', i)",
)
DEATH_CELLS = (
    "import os; os._exit({small})",
    "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
)
SANDBOX_CELLS = KERNEL_CELLS + DEATH_CELLS
OUT_BOUND = kernel.MAX_OUT + 64  # the cap plus its truncation note


def _headline(text):
    if not isinstance(text, str):
        raise TypeError("headline needs text")


HEAVY_CELLS = {1, 2, 25} | {len(KERNEL_CELLS) + i for i in range(len(DEATH_CELLS))}


def gen_cells(cells):
    weights = [3 if i in HEAVY_CELLS else 1 for i in range(len(cells))]

    def gen(rng):
        return [(rng.choices(range(len(cells)), weights)[0], rng.randrange(len(KERNEL_SIZES)), rng.randint(0, 5))
                for _ in range(rng.randint(1, 4))]
    return gen


def _code(cells, spec):
    i, n, small = spec
    return cells[i].format(n=KERNEL_SIZES[n], small=small)


def _bounded(result):
    out, err = result
    assert isinstance(out, str) and len(out) <= OUT_BOUND, f"output of {len(out)} chars"
    assert err is None or isinstance(err, str), err
    return err


def check_kernel_default(case):
    codes = [_code(KERNEL_CELLS, s) for s in case]
    k = kernel.Kernel(headline=_headline)

    def body():
        for code in codes:
            _bounded(k.run(code))
        assert isinstance(k.digest(), str)
    in_thread(body)


def check_kernel_sandbox(case):
    k = kernel.SandboxedKernel(callbacks={"headline": _headline}, timeout=20)
    try:
        for spec in case:
            err = _bounded(k.run(_code(SANDBOX_CELLS, spec)))
            if spec[0] >= len(KERNEL_CELLS):
                assert err and "lost" in err, f"a dead child read as {err!r}"
        assert isinstance(k.digest(), str)
    finally:
        k.close()


def _child_python():
    """NARU_KERNEL_PYTHON that adds -B, so the child writes no bytecode either.

    The child runs `python -I`, which ignores PYTHONDONTWRITEBYTECODE.
    """
    wrapper = TMP / "python-B"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "$@"\n')
    wrapper.chmod(0o700)
    return str(wrapper)


# ------------------------------------------------------------ 8. hook inputs
HOOK_NAMES = ("SessionStart", "UserPromptSubmit", "SubagentStart", "Stop", "", 5, None,
              ["SessionStart"], {"name": "SessionStart"})
UNHASHABLE = (7, 8)  # HOOK_NAMES indexes of a JSON list and a JSON object
SESSIONS = ("<fresh>", "", "x" * 512, "x" * 513, "a\x00b", 7, None, ["s"], {"s": 1})
CWDS = (str(TMP), str(TMP / "missing"), "", ".", "relative/dir", "/" + "/".join(["d" * 40] * 20),
        5, None, ["/"], {"cwd": "/"})
NUL_CWDS = ("\x00", "/tmp/\x00x", str(TMP) + "\x00")
PROMPTS = ("", "how do I prune the kernel budget flags", "release.sh content-type spill harness codex",
           "w" * 200_000, " ".join(f"word{i}" for i in range(3000)), 42, None, ["p"], {"p": 1})
JSON_VALUES = (None, True, 0, -1, 2 ** 70, 1.5, "", "SessionStart", "\x00", [], [1, "a"], {"a": None},
               [{"hook_event_name": "SessionStart"}])
RAW_TEXTS = ("", "{", "null", "[]", '{"hook_event_name": "SessionStart"', "\x00", "{}" * 1000, "NaN",
             '{"hook_event_name": "SessionStart", "session_id": "s", "cwd": "\\u0000"}', "\ud800", "  \n ")
HARNESSES = ("codex", "claude")
_fresh = itertools.count()


VALID_FIELDS = {"hook_event_name": (0, 1, 2), "session_id": (0, 2), "cwd": (0, 1, 2, 3, 4, 5),
                "prompt": (0, 1, 2, 3, 4)}


def gen_hook(cwds):
    tables = {"hook_event_name": HOOK_NAMES, "session_id": SESSIONS, "cwd": cwds, "prompt": PROMPTS}

    def gen(rng):
        event = {}
        if rng.random() < 0.7:  # one bad field in an otherwise valid event
            bad = rng.choice([*VALID_FIELDS, "extra"])
            for key, valid in VALID_FIELDS.items():
                odd = [i for i in range(len(tables[key])) if i not in valid]
                if key != bad:
                    event[key] = rng.choice(valid)
                elif rng.random() < 0.8:
                    event[key] = rng.choice(odd)
            if bad == "extra":
                event["extra"] = rng.randrange(len(JSON_VALUES))
        else:
            for key, chance in (("hook_event_name", 0.95), ("session_id", 0.9), ("cwd", 0.85),
                                ("prompt", 0.7)):
                if rng.random() < chance:
                    event[key] = rng.randrange(len(tables[key]))
        kind = rng.choices(["event", "value", "raw"], [8, 1, 1])[0]
        pick = rng.randrange(len(JSON_VALUES) if kind == "value" else len(RAW_TEXTS))
        return (kind, event, pick, rng.randrange(2))
    return gen


def _event(spec, cwds):
    tables = {"hook_event_name": HOOK_NAMES, "session_id": SESSIONS, "cwd": cwds, "prompt": PROMPTS,
              "extra": JSON_VALUES}
    event = {}
    for key, i in spec.items():
        value = tables[key][i]
        event[key] = f"s{next(_fresh)}" if value == "<fresh>" else value
    return event


def _check_output(result, event):
    if result is None:
        return
    out = result["hookSpecificOutput"]
    assert out["hookEventName"] == event.get("hook_event_name"), out
    assert isinstance(out["additionalContext"], str), out


def check_hook_main(case):
    kind, spec, pick, harness_i = case
    if kind == "event":
        event = _event(spec, CWDS + NUL_CWDS)
        raw = json.dumps(event)
    elif kind == "value":
        raw = json.dumps(JSON_VALUES[pick])
    elif kind == "raw":
        raw = RAW_TEXTS[pick]
    else:
        raise Skip
    if kind != "event":
        # The expected event is what hook_main parses: a raw text can be a
        # valid event.
        try:
            event = json.loads(raw)
        except ValueError:
            event = None
        event = event if isinstance(event, dict) else {}
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = naru.hook_main(raw, HARNESSES[harness_i])
    assert code == 0, code
    if out.getvalue():
        _check_output(json.loads(out.getvalue()), event)


def _hook_store():
    m = msmod.MemorySurface(":memory:")
    fact = m.append("agent", "PROMOTED-FACT kernels keep budget flags", kind="claim",
                    created_at="2026-01-01T00:00:00")
    m.decide(fact, True)
    lead = m.append("agent", "archived claim about prune kernel budget flags", kind="claim",
                    created_at="2026-01-01T00:00:00")
    m.decide(lead, False)
    return m


def _direct_hook(cwds, unhashable_names=True):
    def check(case):
        kind, spec, _, harness_i = case
        if kind != "event" or (not unhashable_names and spec.get("hook_event_name") in UNHASHABLE):
            raise Skip
        event = _event(spec, cwds)
        try:
            result = naru._hook(event, HOOK_MS[0], HARNESSES[harness_i])
        except Exception as e:  # noqa: BLE001
            raise AssertionError(f"_hook raised {type(e).__name__}: {e} for {event!r}"[:400]) from None
        _check_output(result, event)
        sid = event.get("session_id")
        if (event.get("hook_event_name") in ("SessionStart", "SubagentStart") and isinstance(sid, str)
                and 0 < len(sid) <= naru.CODEX_SESSION_LIMIT and "\0" not in sid):
            assert result and "PROMOTED-FACT" in result["hookSpecificOutput"]["additionalContext"], \
                f"no doc delivered for {event!r}"[:400]
    return check


HOOK_MS = [None]


def gen_nul_hook(rng):
    spec = {"hook_event_name": rng.randrange(3), "session_id": 0, "cwd": rng.randrange(len(NUL_CWDS))}
    return ("event", spec, 0, rng.randrange(2))


def gen_unhashable_hook(rng):
    spec = {"hook_event_name": rng.choice(UNHASHABLE), "session_id": 0, "cwd": rng.randrange(3)}
    return ("event", spec, 0, rng.randrange(2))


# -------------------------------------------------------------- 9. migration
LEGACY_BASE = ("seq", "session_id", "role", "kind", "created_at", "content", "payload_path")


_LATER = []


def _later_columns():
    """Every column CREATE TABLE has today beyond the first release's seven."""
    if not _LATER:
        m = msmod.MemorySurface(":memory:")
        try:
            cols = m.db.execute("PRAGMA table_info(conversation_history)").fetchall()
        finally:
            m.close()
        _LATER.extend((c[1], c[2], c[3], c[4]) for c in cols if c[1] not in LEGACY_BASE)
    return _LATER


def migration_cases():
    later = [c[0] for c in _later_columns()]
    omits = [(name,) for name in later] + [tuple(later)]
    return list(itertools.product(omits, ("contentless", "external"), ("absent", "key_value"), ("absent", "old")))


def _legacy_store(path, omit, fts, meta, inject):
    cols = ["seq INTEGER PRIMARY KEY AUTOINCREMENT", "session_id TEXT", "role TEXT", "kind TEXT",
            "created_at TEXT", "content TEXT", "payload_path TEXT"]
    for name, type_, notnull, default in _later_columns():
        if name not in omit:
            cols.append(f"{name} {type_}" + (" NOT NULL" if notnull else "")
                        + (f" DEFAULT {default}" if default is not None else ""))
    db = sqlite3.connect(path)
    db.execute(f"CREATE TABLE conversation_history({', '.join(cols)})")
    db.execute("CREATE VIRTUAL TABLE fts USING fts5(content, content='')" if fts == "contentless" else
               "CREATE VIRTUAL TABLE fts USING fts5(content, content='conversation_history', content_rowid='seq')")
    if meta == "key_value":
        db.execute("CREATE TABLE naru_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT INTO naru_meta VALUES('store_uuid', 'legacy-uuid')")
    if inject == "old":
        db.execute("CREATE TABLE inject_target(path TEXT PRIMARY KEY)")
        db.execute("INSERT INTO inject_target VALUES('/old/AGENTS.md')")
    for i in range(2):
        text = f"legacy row {i} about flags"
        cur = db.execute("INSERT INTO conversation_history(session_id, role, kind, created_at, content)"
                         " VALUES('old-run', 'user', 'context_msg', '2024-01-01T00:00:00', ?)", (text,))
        db.execute("INSERT INTO fts(rowid, content) VALUES(?, ?)", (cur.lastrowid, text))
    db.commit()
    db.close()


_migration_n = itertools.count()


def check_migration(case):
    omit, fts, meta, inject = case
    path = TMP / "migrate" / f"{next(_migration_n)}.db"
    path.parent.mkdir(exist_ok=True)
    _legacy_store(path, omit, fts, meta, inject)
    now = "2026-12-01T00:00:00"
    m = msmod.MemorySurface(str(path))
    try:
        m.append("user", "new note about flags", kind="note", session_id="new-run", created_at=now)
        claim = m.append("agent", "legacy flags stay readable", kind="claim", agent_id="prop",
                         topic_key="flags", base_seq=m.doc_version(), created_at=now,
                         source_run_id="old-run", source_seq_lo=1, source_seq_hi=2, check_cmd="true")
        repo = m.append("agent", "repo flags claim", kind="claim", scope="o/r", created_at=now)
        big = m.append("tool", "big", kind="tool", session_id="new-run", payload="p" * 5000, created_at=now)
        assert m.decide(claim, True) == 1 and m.set_check(claim, "true", "ok") == 1
        assert m.checked() and "legacy flags stay readable" in m.doc()
        assert m.decide(repo, True) == 1 and "repo flags claim" in m.repo_doc("o/r")
        assert m.decide(repo, False) == 1 and m.reject(repo) == 1 and m.decide(repo, False) == 1
        m.archive("repo flags claim", "o/r")
        m.record_use("legacy flags stay readable", "2026-12-01")
        m.uses(30)
        m.pending()
        m.conflicts()
        m.outline()
        assert m.expand(big)[0]["content"] == "p" * 5000
        m.prune_preview("2025-01-01")
        m.prune("2025-01-01")
        assert m.expand(1)[0]["content"] == "legacy row 0 about flags", "prune took cited evidence"
        m.remember_target(str(TMP / "target.md"))
        assert str(TMP / "target.md") in m.inject_targets()
        msmod.remember_context_delivery(m, "codex", "s", {"schema": "x", "doc_seq": 1, "doc_hash": "h",
                                                          "delivered_at": now})
        assert msmod.context_delivery(m, "codex", "s")["doc_hash"] == "h"
        m.gc_blobs()
        store_id = m.store_id
    finally:
        m.close()
    again = msmod.MemorySurface(str(path))  # a second open migrates nothing and still writes
    try:
        again.append("agent", "after reopen", kind="claim", scope="o/r", created_at=now)
        assert again.store_id == store_id, "reopening changed the store identity"
    finally:
        again.close()
    if meta == "key_value":
        want = hashlib.sha256(f"{path.resolve()}\0legacy-uuid".encode()).hexdigest()
        assert store_id == want, "migration changed the legacy store identity"


# ---------------------------------------------------------------- runner
def _seed(name):
    return f"{SEED}:{name}"


def _p(name, gen, check, n):
    return lambda: forall(gen, check, n, _seed(name))


def _hooks_direct(cwds, n, name, gen, unhashable_names=True):
    def run():
        HOOK_MS[0] = _hook_store()
        try:
            return forall(gen, _direct_hook(cwds, unhashable_names), n, _seed(name), budget=150)
        finally:
            HOOK_MS[0].close()
    return run


def _sandbox():
    os.environ["NARU_KERNEL_PYTHON"] = _child_python()
    try:
        # A rejected callback (a live TypeError once escaped run()), and a
        # dead child followed by a cell.
        examples = ([(25, 0, 0)], [(len(KERNEL_CELLS), 0, 3), (1, 3, 0)])
        return forall(gen_cells(SANDBOX_CELLS), check_kernel_sandbox, 30, _seed("kernel-sandbox"),
                      budget=60, examples=examples)
    finally:
        os.environ.pop("NARU_KERNEL_PYTHON", None)


PROPERTIES = [
    ("metrics-record", "metrics.record never raises and writes only whole lines",
     _p("metrics-record", gen_metrics_record, check_metrics_record, 200)),
    ("metrics-read-junk", "metrics.read and opened survive junk lines",
     _p("metrics-read-junk", gen_metrics_read, check_metrics_read, 200)),
    ("metrics-env-int", "metrics.env_int returns a whole number for any text",
     _p("metrics-env-int", gen_env, check_env_int, 300)),
    ("metrics-read-days", "metrics.read takes any day count naru stats passes",
     _p("metrics-read-days", gen_days, check_read_days, 50)),
    ("show-receipt", "a show receipt covers exactly the rows printed whole",
     _p("show-receipt", gen_show, lambda c: run_show_case(c, False), 150)),
    ("claim-citation", "a cited claim needs one receipt over both ends",
     _p("claim-citation", gen_show, lambda c: run_show_case(c, True), 200)),
    ("prune-keep", "prune removes what its preview counts and keeps decisions",
     _p("prune-keep", gen_prune, check_prune, 150)),
    ("words-trailing", "_words keeps sentence-final words without the stop",
     _p("words-trailing", gen_words, check_words, 400)),
    ("archive-filter", "archive returns exactly the qualifying leads, at most k",
     _p("archive-filter", gen_archive, check_archive, 200)),
    ("bench-row-cost", "a bench row's unknown cost is None, never 0",
     _p("bench-row-cost", gen_bench_row, check_bench_row, 150)),
    ("bench-report-cost", "bench.report never prices an unknown cost",
     _p("bench-report-cost", gen_report, check_report, 300)),
    ("experiment-unmeasured", "experiment keeps unknown latency and cost out",
     _p("experiment-unmeasured", gen_experiment, check_experiment_unmeasured, 150)),
    ("floor-measured", "measure_floor is the floor or None, never 0",
     _p("floor-measured", gen_floor, check_floor, 300)),
    ("floor-no-usage", "measure_floor is None when a reply has no usage",
     _p("floor-no-usage", gen_floor_no_usage, check_floor_no_usage, 50)),
    ("mcnemar-exact", "mcnemar p is exact, in [0, 1], and mirrors",
     _p("mcnemar-exact", gen_mcnemar, check_mcnemar, 400)),
    ("separability-pairing", "separability pairs only clean rows and mirrors",
     _p("separability-pairing", gen_separability, check_separability, 300)),
    ("experiment-pairing", "experiment pairs only clean rows and mirrors",
     _p("experiment-pairing", gen_experiment, check_experiment_pairing, 150)),
    ("judge-lost-vote", "a lost judge vote with a majority keeps the row",
     lambda: exhaustive(itertools.product(range(len(JUDGE_VOTES)), repeat=3), check_judge)),
    ("kernel-default", "the in-process kernel bounds any cell and never raises",
     _p("kernel-default", gen_cells(KERNEL_CELLS), check_kernel_default, 150)),
    ("kernel-sandbox", "the sandboxed kernel bounds any cell and never raises", _sandbox),
    ("hook-main", "hook_main exits 0 for any input",
     lambda: forall(gen_hook(CWDS + NUL_CWDS), check_hook_main, 120, _seed("hook-main"), budget=150)),
    ("hook-direct", "_hook never raises for any JSON event",
     _hooks_direct(CWDS, 200, "hook-direct", gen_hook(CWDS), unhashable_names=False)),
    ("hook-nul-cwd", "_hook never raises when cwd holds a NUL",
     _hooks_direct(NUL_CWDS, 10, "hook-nul-cwd", gen_nul_hook)),
    ("hook-unhashable-name", "_hook never raises when hook_event_name is a list or object",
     _hooks_direct(CWDS, 10, "hook-unhashable-name", gen_unhashable_hook)),
    ("migrate-one-column", "a store missing any later column migrates and writes",
     lambda: exhaustive(migration_cases(), check_migration)),
]


def _short(x, limit=600):
    try:
        text = repr(x)
    except Exception as e:  # noqa: BLE001
        text = f"<unprintable: {type(e).__name__}>"
    return text if len(text) <= limit else text[:limit] + f"... ({len(text)} chars)"


def main(argv):
    words = argv[1:]
    chosen = [p for p in PROPERTIES if not words or any(w in p[0] for w in words)]
    passed, known, failed = 0, 0, []
    try:
        for name, desc, run in chosen:
            start = time.monotonic()
            ok, x, err, count = run()
            secs = time.monotonic() - start
            if ok:
                passed += 1
                note = ("  (listed in EXPECTED_FAIL but passes now; remove it from the set)"
                        if name in EXPECTED_FAIL else "")
                print(f"{name}: {count} cases ok ({secs:.1f} s) - {desc}{note}", flush=True)
                continue
            why = f"{type(err).__name__}: {str(err)[:600]}"
            if name in EXPECTED_FAIL:
                known += 1
                print(f"{name}: known failure after {count} cases ({secs:.1f} s); "
                      f"minimal input = {_short(x)}; {why}", flush=True)
            else:
                failed.append(name)
                print(f"{name}: FAIL after {count} cases (NARU_PROP_SEED={SEED}); "
                      f"minimal input = {_short(x)}", flush=True)
                print(f"    {why}", flush=True)
    finally:
        for p in TMP.rglob("*"):
            with contextlib.suppress(OSError):
                if p.is_dir():
                    p.chmod(0o700)
        shutil.rmtree(TMP, ignore_errors=True)
    if failed:
        print(f"FAIL - {len(failed)} of {len(chosen)} properties failed: {', '.join(failed)}")
        return 1
    if known:
        print(f"{known} known failure(s) listed in EXPECTED_FAIL")
    print(f"ok — {passed} properties passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
