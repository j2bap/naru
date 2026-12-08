#!/usr/bin/env python3
"""Append-only metrics for the live spill hook.

The Event Log already records every spill, so it answers "what did we store".
It structurally cannot answer the two questions worth revisiting:

  - outputs that did NOT spill      -> is the threshold set right?
  - whether recoveries get used     -> does the handle earn its place?

Neither leaves a row behind. So one compact JSONL line per hook invocation and
per recovery is appended, never read on the hot path. Agent context decisions
may opt in to the same redacted stream.

Recording must never break a tool call: every failure here is swallowed.
"""

import json
import os
import pathlib
import sys
from datetime import datetime

PATH = pathlib.Path(
    os.environ.get("NARU_METRICS", pathlib.Path.home() / ".naru" / "metrics.jsonl")
)


def env_int(name, default):
    """A whole-number setting from the environment.

    These are read when a hook starts. A bare int() turned a typo such as
    NARU_SPILL_THRESHOLD=4k into a crash on every tool call, and a hook must
    never break one. A bad value falls back to the default and says so.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        print(f"naru: {name}={raw!r} is not a whole number; using {default}",
              file=sys.stderr)
        return default


MAX_BYTES = env_int("NARU_METRICS_MAX", 2_000_000)  # ~20k events


def record(event, **fields):
    """Append one event. Silent on any failure — this is never load-bearing."""
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # No trimming here. The hook runs as one process per tool call and
        # Claude Code fires them in parallel, so a read-modify-write races and
        # drops whatever another process appended in between — NEW events, not
        # old ones. `naru prune` owns the trim; this path only appends.
        line = {"t": datetime.now().isoformat(timespec="seconds"), "e": event}
        line.update(fields)
        with PATH.open("a") as fh:
            fh.write(dumps([line]))
    except Exception:
        pass


def dumps(events):
    """Events as the file holds them: one compact JSON object per line."""
    return "".join(json.dumps(e, separators=(",", ":")) + "\n" for e in events)


def parse(text, cutoff=None):
    """The events in a metrics file's text, at or after `cutoff` if given.

    An event is a JSON object with a text `e` and a text `t`, as record()
    writes. Every reader indexes `e` and compares `t`. One line that is JSON
    but not an event, such as a bare `42`, crashed `naru stats` for the
    whole file, and a hand-edited number in `t` crashed `stats 7` and
    `prune`.
    """
    out = []
    for raw in text.splitlines():
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not (isinstance(d, dict) and isinstance(d.get("e"), str)
                and isinstance(d.get("t"), str)):
            continue
        if cutoff and d["t"] < cutoff:
            continue
        out.append(d)
    return out


def read(days=None):
    """Load events, optionally only those newer than `days` ago."""
    if not PATH.exists():
        return []
    cutoff = None
    if days is not None:
        from datetime import timedelta

        try:
            cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        except OverflowError:
            cutoff = None  # before year 1: every event is newer
    return parse(PATH.read_text(errors="replace"), cutoff)


def kept(events, cutoff, limit):
    """The events a trim keeps: the newest at or after `cutoff` that fit in
    `limit` bytes together.

    One pass from the newest end. Cutting a quarter from the oldest end
    until the rest fit cut nothing below four events, so one event over the
    limit looped forever.
    """
    keep, size = [], 0
    for e in reversed([e for e in events if e["t"] >= cutoff]):
        size += len(dumps([e]))
        if size > limit:
            break
        keep.append(e)
    return keep[::-1]


def trim(cutoff):
    """Rewrite the file with only the events kept() keeps.

    `naru prune` is the one caller: record() used to trim in-line, which
    raced across parallel hook processes and dropped new events. Returns the
    number kept, or None when the file cannot be written.
    """
    keep = kept(read(), cutoff, MAX_BYTES)
    try:
        PATH.write_text(dumps(keep))
    except OSError:
        return None
    return len(keep)


def record_show(store_id, run_id, lo, hi):
    """Record one printed span with the store and run that own it."""
    record("show", v=2, store=store_id, run=run_id, lo=lo, hi=hi)


def record_show_part(store_id, run_id, seq):
    """Record one printed slice of a row too large for a single show.

    Not a `show` receipt: a slice does not prove the whole row was read, so
    `opened()` must not see it (ADR 0010). It exists so a spill above the show
    limit, which can only ever be read in slices, can still count as reopened.
    """
    record("show_part", store=store_id, run=run_id, seq=seq)


def record_agent_context(run_id, turn, decision, model="custom"):
    """Record a redacted context decision for an optional trace exporter.

    This is not written to the Event Log.  Only block IDs, counts, and Jev
    usage are retained; prompts, state bodies, and tool results never cross
    this boundary.  An OpenTelemetry or dashboard adapter can consume the
    resulting JSONL without coupling the stdlib core to a vendor SDK.
    """
    allowed = (
        "policy",
        "checkpoint",
        "considered_tokens",
        "selected_tokens",
        "dropped_tokens",
        "over_budget_tokens",
        "selected_blocks",
        "omitted_blocks",
        "jev_invoked",
        "jev_applied",
        "jev_confident_choices",
        "jev_input_tokens",
        "jev_cache_read_tokens",
        "jev_cache_write_tokens",
        "jev_output_tokens",
        "jev_latency_ms",
        "jev_errors",
        "fallback_reason",
    )
    fields = {key: decision.get(key) for key in allowed if key in decision}
    fields["model"] = model if isinstance(model, str) else "custom"
    record("agent_context", harness="naru", run=run_id, turn=turn, **fields)


def opened(store_id, run_id, lo, hi, days=None):
    """True when one receipt in the file covers the whole cited span."""
    return covers(read(days), store_id, run_id, lo, hi)


def covers(events, store_id, run_id, lo, hi):
    """True when one show receipt in `events` covers seq lo..hi of the run."""
    return any(
        e.get("e") == "show"
        and e.get("v") == 2
        and e.get("store") == store_id
        and e.get("run") == run_id
        and type(e.get("lo")) is int
        and type(e.get("hi")) is int
        and e["lo"] <= lo <= hi <= e["hi"]
        for e in events
    )


def _pct(vals, p):
    if not vals:
        return 0
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * p / 100))]


def _reopened_spills(events):
    """Return distinct attributable spills that a show printed.

    A receipt records the span that was asked for, and `show --run B` prints
    only run B's rows inside it. So a receipt reopens a spill only when it
    names the spill's run, or no run at all, which prints every row in the
    span. A slice of one large row counts the same way.
    """
    shows = [
        e
        for e in events
        if e.get("e") == "show"
        and e.get("v") == 2
        and isinstance(e.get("store"), str)
        and type(e.get("lo")) is int
        and type(e.get("hi")) is int
    ]
    parts = {
        (e.get("store"), e.get("seq"), e.get("run"))
        for e in events
        if e.get("e") == "show_part"
    }
    spills = [e for e in events if e.get("e") == "hook" and e.get("spilled")]
    attributable = [
        e
        for e in spills
        if isinstance(e.get("store"), str) and type(e.get("seq")) is int
    ]
    reopened = {
        (spill["store"], spill["seq"])
        for spill in attributable
        if any(
            shown["store"] == spill["store"]
            and shown["lo"] <= spill["seq"] <= shown["hi"]
            and shown.get("run") in (None, spill.get("run"))
            for shown in shows
        )
        or parts
        & {
            (spill["store"], spill["seq"], spill.get("run")),
            (spill["store"], spill["seq"], None),
        }
    }
    return len(reopened), len(attributable), len(spills) - len(attributable)


def _recovery_line(reopened, attributable, legacy_spills):
    line = f"  spilled rows reopened {reopened:>5,}/{attributable:,} attributable"
    if legacy_spills:
        return line + f"  ({legacy_spills:,} legacy spill(s) cannot be linked)"
    if attributable and not reopened:
        return line + "   <- no recorded spill was reopened"
    return line


def _grouped_lines(calls, deliveries):
    by_harness = {}
    for event in calls:
        harness = event.get("harness", "legacy")
        by_harness.setdefault(harness, [0, 0])
        by_harness[harness][0] += 1
        by_harness[harness][1] += bool(event.get("spilled"))
    lines = []
    if by_harness:
        lines.append(
            "  spill hooks by harness: "
            + "  ".join(
                f"{h}={s}/{n}" for h, (n, s) in sorted(by_harness.items())
            )
        )
    if deliveries:
        counts = {}
        for event in deliveries:
            harness = event.get("harness", "legacy")
            counts[harness] = counts.get(harness, 0) + 1
        lines.append(
            "  context deliveries: "
            + "  ".join(f"{h}={n}" for h, n in sorted(counts.items()))
        )
    return lines


def report(days=None, threshold=None):
    """Human summary of the file. Returns the lines so callers can test it."""
    return summary(read(days), days, threshold, PATH)


def summary(ev, days=None, threshold=None, path=None):
    """Human summary of `ev`, the events of the last `days` days."""
    if not ev:
        return [f"no metrics yet ({path})"]

    calls = [e for e in ev if e["e"] == "hook"]
    spills = [e for e in calls if e.get("spilled")]
    skips = [e for e in calls if not e.get("spilled")]
    searches = [e for e in ev if e["e"] == "search"]
    shows = [e for e in ev if e["e"] == "show"]
    deliveries = [e for e in ev if e["e"] == "context_delivery"]
    agent_context = [e for e in ev if e["e"] == "agent_context"]
    fails = [e for e in ev if e["e"] == "error"]
    reopened, attributable, legacy_spills = _reopened_spills(ev)

    saved = sum(e.get("chars", 0) - e.get("kept", 0) for e in spills)
    L = []
    win = f"last {days}d" if days else "all time"
    L.append(f"naru observability ({win})   {path}")
    L.append("")
    L.append(f"  hook invocations   {len(calls):>7,}")
    L.append(
        f"    spilled          {len(spills):>7,}"
        f"  ({100 * len(spills) / max(len(calls), 1):.0f}% of calls)"
    )
    L.append(f"    under threshold  {len(skips):>7,}")
    L.append(f"  tokens kept out of context ~{saved // 4:>10,}")
    if spills:
        sizes = [e.get("chars", 0) for e in spills]
        L.append(
            f"    spilled size  p50 {_pct(sizes, 50):>8,}  "
            f"p90 {_pct(sizes, 90):>8,}  max {max(sizes):>8,} chars"
        )
    if skips:
        sizes = [e.get("chars", 0) for e in skips]
        L.append(
            f"    skipped size  p50 {_pct(sizes, 50):>8,}  "
            f"p90 {_pct(sizes, 90):>8,}  max {max(sizes):>8,} chars"
        )
        # Threshold advice: if many skipped outputs sit just under the line,
        # the threshold is leaving real savings on the table.
        if threshold:
            near = [s for s in sizes if s > threshold * 0.6]
            if near:
                L.append(
                    f"    {len(near)} skipped output(s) above "
                    f"{int(threshold * 0.6):,} chars — consider lowering "
                    f"NARU_SPILL_THRESHOLD"
                )
    L.append(f"  searches           {len(searches):>7,}")
    L.append(f"  show commands       {len(shows):>7,}")
    if agent_context:
        L.append(f"  agent context decisions {len(agent_context):>4,}")
    L.append(_recovery_line(reopened, attributable, legacy_spills))
    if fails:
        L.append(f"  ERRORS             {len(fails):>7,}")
        for e in fails[-3:]:
            L.append(f"    {e.get('t', '')} {str(e.get('msg'))[:80]}")

    by_tool = {}
    for e in calls:
        by_tool.setdefault(e.get("tool", "?"), [0, 0])
        by_tool[e.get("tool", "?")][0] += 1
        by_tool[e.get("tool", "?")][1] += 1 if e.get("spilled") else 0
    if by_tool:
        L.append("")
        L.append(
            "  by tool: "
            + "  ".join(f"{t}={s}/{n}" for t, (n, s) in sorted(by_tool.items()))
        )
    L.extend(_grouped_lines(calls, deliveries))
    return L


def demo():
    import tempfile

    global PATH
    tmp = tempfile.TemporaryDirectory()
    PATH = pathlib.Path(tmp.name) / "m.jsonl"

    assert report() == [f"no metrics yet ({PATH})"]

    import contextlib
    import io

    os.environ["NARU_DEMO_INT"] = "12"
    assert env_int("NARU_DEMO_INT", 5) == 12
    os.environ["NARU_DEMO_INT"] = "4k"
    with contextlib.redirect_stderr(io.StringIO()) as said:
        assert env_int("NARU_DEMO_INT", 5) == 5, "a bad setting was not replaced by the default"
    assert "NARU_DEMO_INT='4k'" in said.getvalue()
    del os.environ["NARU_DEMO_INT"]
    assert env_int("NARU_DEMO_INT", 5) == 5

    record("hook", harness="claude-code", tool="Bash", chars=500, spilled=False)
    record(
        "hook", harness="claude-code", tool="Bash", chars=30000, kept=1300,
        spilled=True, store="store-a", run="run-a", seq=1,
    )
    record("hook", harness="claude-code", tool="Bash", chars=7000, spilled=False)
    record("hook", tool="X", chars=20000, kept=1000, spilled=True, seq=50)
    record_show("store-a", "run-a", 1, 3)
    record_show("store-a", "run-a", 10, 10)
    record_show("store-a", "run-a", 12, 12)
    record("show", store="store-a", run="run-a", lo=20, hi=22)
    record("search", q="needle", hits=1)
    record("context_delivery", harness="codex", hook="SessionStart", doc_seq=4)
    record_agent_context(
        "run-agent", 1,
        {
            "policy": "shadow",
            "prompt": "SECRET-MUST-NOT-BE-RECORDED",
            "selected_blocks": ["current-state"],
            "selected_tokens": 12,
        },
    )
    record("error", msg="disk full")
    # Lines that are JSON but not events. Every reader gets them from read(),
    # so read() must drop them.
    with PATH.open("a") as fh:
        fh.write('42\n[1]\n{"t":"2026-01-01T00:00:00"}\n{"e":7}\n'
                 '{"e":"show","t":20261208}\n{"e":"show"}\n')

    ev = read()
    assert len(ev) == 12, ev
    assert len(read(days=36500)) == 12, "a number in t crashed a dated read"
    # A trim cuts from the oldest end, and one event over the limit goes too.
    old, new = {"e": "x", "t": "2026-01-01"}, {"e": "x", "t": "2026-02-01"}
    assert kept([old, new], "2026-01-15", 10**6) == [new]
    assert kept([old, new], "2026-01-01", len(dumps([new]))) == [new]
    assert kept([{"e": "x", "t": "2026-02-01", "big": "y" * 100}], "2026", 50) == []
    agent_events = [e for e in ev if e["e"] == "agent_context"]
    assert len(agent_events) == 1 and "prompt" not in agent_events[0]
    assert "SECRET-MUST-NOT-BE-RECORDED" not in json.dumps(agent_events[0])
    assert opened("store-a", "run-a", 1, 3)
    assert not opened("store-b", "run-a", 1, 3)
    assert not opened("store-a", "run-b", 1, 3)
    assert not opened("store-a", "run-a", 10, 12), "split receipts covered a span"
    assert not opened("store-a", "run-a", 20, 22), "legacy receipt authorized a span"
    out = "\n".join(report(threshold=10000))
    assert "hook invocations         4" in out, out
    assert "spilled                2  (50% of calls)" in out, out
    assert "tokens kept out of context" in out
    assert "11,925" in out, out
    assert "searches                 1" in out, out
    assert "show commands" in out and "             4" in out, out
    assert "agent context decisions" in out, out
    assert "spilled rows reopened     1/1 attributable" in out, out
    assert "1 legacy spill(s) cannot be linked" in out, out
    assert "context deliveries: codex=1" in out, out
    assert "ERRORS" in out and "disk full" in out
    # a 7,000-char skip is >60% of a 10,000 threshold -> should advise lowering
    assert "consider lowering" in out, out
    assert "Bash=1/3" in out and "X=1/1" in out, out
    assert "claude-code=1/3" in out and "legacy=1/1" in out, out

    # A receipt for another run spans the spill's seq without having printed
    # it. Only the spill's own run, or a show with no run, reopens it.
    def reopened(*events):
        spill = {"e": "hook", "spilled": True, "store": "s", "run": "a", "seq": 5}
        return _reopened_spills([spill, *events])[0]

    def receipt(run):
        return {"e": "show", "v": 2, "store": "s", "run": run, "lo": 1, "hi": 9}

    assert reopened(receipt("b")) == 0, "another run's receipt reopened a spill"
    assert reopened(receipt("a")) == 1 and reopened(receipt(None)) == 1
    # A spill above the show limit is read in slices, which write no receipt.
    # The slice event reopens it, and still authorizes no claim.
    PATH.write_text("")
    record_show_part("s", "a", 5)
    assert reopened(*read()) == 1, read()
    assert not opened("s", "a", 5, 5), "a slice authorized a claim"
    for other in (("t", "a", 5), ("s", "b", 5), ("s", "a", 6)):
        PATH.write_text("")
        record_show_part(*other)
        assert reopened(*read()) == 0, other

    # never raises, even with an unwritable path
    PATH = pathlib.Path("/nonexistent-dir-xyz/m.jsonl")
    record("hook", tool="Bash", chars=1)  # must be silent
    assert read() == []

    print("ok — metrics checks passed")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--selfcheck":
        demo()
    else:
        print("\n".join(report()))
