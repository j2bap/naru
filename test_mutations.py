#!/usr/bin/env python3
"""Do the self-checks actually catch anything?

Every module here ships a `demo()` that prints "ok". That proves the code runs.
It does not prove the assertions have teeth, and four of this repo's did not:
the two separability scenarios shared one output buffer so neither assertion
was bound to the case that had to produce it, the p-value assertion compared a
tuple slot to itself, and two guards were asserted against re-typed copies of
themselves rather than against the functions main() calls. Each of those stayed
green while the bug it named was live.

So: break the code on purpose, one edit at a time, and require the self-check
to fail. A mutation that survives is a check that is decorative.

    python3 test_mutations.py

Anchors are exact source strings and a refactor will break them. That is
intended — a missing anchor fails loudly and asks you to confirm the check
still catches the bug, rather than silently testing nothing.
"""

import ast
import pathlib
import shutil
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent
SELF_CHECK_TIMEOUT = 30
COPY = (
    "ms.py",
    "kernel.py",
    "eviction.py",
    "agent.py",
    "backend.py",
    "noise.py",
    "metrics.py",
    "naru.py",
    "hook_spill.py",
    "curation_probe.py",
    "triage_probe.py",
    "regrade.py",
    "beam.py",
    "context_policy.py",
    "jev.py",
    "experiment.py",
)

ISOLATION_MUTATIONS = [
    (
        "Claude backend loads ambient project context",
        "backend.py",
        '    "--safe-mode",',
        '    "--verbose",',
    ),
    (
        "Claude backend leaves repository tools enabled",
        "backend.py",
        '    "--tools",',
        '    "--allowed-tools",',
    ),
    (
        "Codex backend loads the user's AGENTS.md",
        "backend.py",
        '        env["CODEX_HOME"] = self._home.name\n',
        "",
    ),
]

# (name, file, find, replace) or (name, file, find, replace, only_if)
# only_if is a Python expression: when it is false the mutation cannot
# change behaviour here and is reported n/a rather than counted a survivor.
MUTATIONS = ISOLATION_MUTATIONS + [
    (
        "a decision leaves injected files stale",
        "naru.py",
        "        _refresh(ms)\n    return changed\n",
        "    return changed\n",
    ),
    (
        "the inbox decides without refreshing injected files",
        "naru.py",
        'return "promoted" if _decide(ms, seq, True)',
        'return "promoted" if ms.decide(seq, True)',
    ),
    (
        "refresh writes a file whose markers were removed",
        "naru.py",
        "        if not _has_block(old):\n",
        "        if False:\n",
    ),
    (
        "archive search surfaces promoted facts",
        "ms.py",
        "            if h.promoted == PROMOTED or",
        "            if False or",
    ),
    (
        "archive search surfaces another repository's claims",
        "ms.py",
        "(h.scope is not None and h.scope != scope):",
        "False:",
    ),
    (
        "one shared word surfaces an archive claim",
        "ms.py",
        "        need = min(2, len(terms))\n",
        "        need = 1\n",
    ),
    (
        "inject into a missing folder crashes",
        "naru.py",
        "            if not folder.is_dir():\n",
        "            if False:\n",
    ),
    (
        "a word that ends a sentence keeps its period",
        "ms.py",
        '        w = w.rstrip("._-")\n',
        "",
    ),
    (
        "a rejection cannot be undone",
        "ms.py",
        '    "archive": (ARCHIVED, (PENDING, PROMOTED, REJECTED)),',
        '    "archive": (ARCHIVED, (PENDING, PROMOTED)),',
    ),
    (
        "archiving an archived item reports a change",
        "ms.py",
        '    "archive": (ARCHIVED, (PENDING, PROMOTED, REJECTED)),',
        '    "archive": (ARCHIVED, (PENDING, PROMOTED, REJECTED, ARCHIVED)),',
    ),
    (
        "promote moves an item that is not pending",
        "ms.py",
        '    "promote": (PROMOTED, (PENDING,)),',
        '    "promote": (PROMOTED, (PENDING, ARCHIVED, PROMOTED)),',
    ),
    (
        "rejecting a rejected item reports a change",
        "ms.py",
        '    "reject": (REJECTED, (PENDING, PROMOTED, ARCHIVED)),',
        '    "reject": (REJECTED, (PENDING, PROMOTED, ARCHIVED, REJECTED)),',
    ),
    (
        "a promoted fact cannot be rejected",
        "ms.py",
        '    "reject": (REJECTED, (PENDING, PROMOTED, ARCHIVED)),',
        '    "reject": (REJECTED, (PENDING, ARCHIVED)),',
    ),
    (
        "the prompt hook skips the archive",
        "naru.py",
        '        archive = _archive_section(ms.archive(event["prompt"], repo))\n',
        "        archive = ''\n",
    ),
    (
        "reject leaves a promoted fact in the doc",
        "naru.py",
        "        _refresh(ms)  # a rejected fact may have been in the doc\n",
        "        pass\n",
    ),
    (
        "a copied store rewrites the real files",
        "ms.py",
        '"SELECT path FROM inject_target WHERE store_id=? ORDER BY path",',
        '"SELECT path FROM inject_target WHERE ? IS NOT NULL ORDER BY path",',
    ),
    (
        "promote records no check baseline",
        "naru.py",
        "                    ms.set_check(seq, row[0].check_cmd, out)\n",
        "                    pass\n",
    ),
    (
        "a changed check output goes unnoticed",
        "naru.py",
        '    return "confirmed" if now == confirmed else "changed"\n',
        '    return "confirmed"\n',
    ),
    (
        "a failing check leaves the inbox once it has a baseline",
        "naru.py",
        '    if not ok:\n        return "failing"\n',
        "",
    ),
    (
        "keep stores a failed check as the baseline",
        "naru.py",
        '        if state == "failing":\n            return "kept; the check failed',
        '        if False:\n            return "kept; the check failed',
    ),
    (
        "keeping a stale fact does not confirm the new output",
        "naru.py",
        "        if ms.set_check(row.seq, row.check_cmd, now):\n",
        "        if True:\n",
    ),
    (
        "an inbox archive retires a fact another writer promoted",
        "naru.py",
        "_decide(ms, seq, False, expect=0)",
        "_decide(ms, seq, False)",
    ),
    (
        "an inbox reject overrides another writer's verdict",
        "naru.py",
        "_reject(ms, seq, expect=0)",
        "_reject(ms, seq)",
    ),
    (
        "any word with the right first letter decides a claim",
        "naru.py",
        "    verdict = INBOX_ANSWERS.get(answer)\n",
        "    verdict = INBOX_ANSWERS.get(answer[:1])\n",
    ),
    (
        "a failed check becomes the confirmed baseline",
        "naru.py",
        "                if ok:\n                    ms.set_check(seq, row[0].check_cmd, out)\n",
        "                ms.set_check(seq, row[0].check_cmd, out)\n",
    ),
    (
        "naru check attaches a failing command",
        "naru.py",
        "        if not ok:\n            print(f\"check not recorded",
        "        if False:\n            print(f\"check not recorded",
    ),
    (
        "a stale drop undoes another writer's rejection",
        "naru.py",
        "_decide(ms, row.seq, False, expect=1)",
        "_decide(ms, row.seq, False)",
    ),
    (
        "markers in the wrong order crash a saved decision",
        "naru.py",
        "    if begins != 1 or ends != 1 or end < start:\n",
        "    if begins != 1 or ends != 1:\n",
    ),
    (
        "a stray begin marker reads as the block start",
        "naru.py",
        "    if begins != 1 or ends != 1 or end < start:\n",
        "    if ends != 1 or end < start:\n",
    ),
    (
        "splice translates the file's line endings",
        "naru.py",
        "        with open(p, newline=\"\") as f:\n            old = f.read()\n",
        "        with open(p) as f:\n            old = f.read()\n",
    ),
    (
        "splice trims whitespace the user wrote",
        "naru.py",
        "        new = (old + sep if old.strip() else old) + block + \"\\n\"\n",
        "        new = (old.rstrip() + \"\\n\\n\" if old.strip() else \"\") + block + \"\\n\"\n",
    ),
    (
        "one unwritable inject file stops a decision",
        "naru.py",
        "        except OSError as error:\n            # The verdict is already saved.",
        "        except ZeroDivisionError as error:\n            # The verdict is already saved.",
    ),
    (
        "retiring a fact leaves the doc version unchanged",
        "ms.py",
        '            if PROMOTED in (row["promoted"], new):\n',
        "            if new == PROMOTED:\n",
    ),
    (
        "the doc version is never stamped",
        "ms.py",
        '            if PROMOTED in (row["promoted"], new):\n',
        "            if False:\n",
    ),
    (
        "archiving a pending claim moves the doc version",
        "ms.py",
        '            if PROMOTED in (row["promoted"], new):\n',
        "            if True:\n",
    ),
    (
        "prune deletes the trace a pending claim cites",
        "ms.py",
        "curated.promoted IN (0, 1)",
        "curated.promoted = 1",
    ),
    (
        "a check is confirmed on a fact that is not promoted",
        "ms.py",
        "            \" AND kind IN ('claim','skill') AND promoted=1\",\n",
        "            \" AND kind IN ('claim','skill')\",\n",
    ),
    (
        "a verdict move ignores the verdict its caller saw",
        "ms.py",
        "        allowed = sources if expect is None else [v for v in sources if v == expect]\n",
        "        allowed = sources\n",
    ),
    (
        'K1: a child death between cells is respawned in silence',
        'kernel.py',
        'reply = None if self._lost else self._ask({"op": "run", "code": code})',
        'reply = self._ask({"op": "run", "code": code})',
    ),
    (
        'K1: run() does not notice a dead child before it asks',
        'kernel.py',
        '        self._reap()\n        # A loss nobody has been told about',
        '        # A loss nobody has been told about',
    ),
    (
        'K2: one unreadable variable takes the whole digest down',
        'kernel.py',
        'shape = f"<unreadable: {type(e).__name__}>"',
        'raise',
    ),
    (
        'K3: an unbalanced quote in NARU_KERNEL_JAIL raises out of run()',
        'kernel.py',
        'except (OSError, ValueError) as e:',
        'except OSError as e:',
    ),
    (
        'K4: a cell can raise its soft limit back to the hard limit',
        'kernel.py',
        'resource.setrlimit(what, (cap, cap))',
        'resource.setrlimit(what, (cap, hard))',
    ),
    (
        'K4: limits() repeats the startup report',
        'kernel.py',
        'reply = {"limits": _limits_in_force(limits)}',
        'reply = {"limits": limits}',
    ),
    (
        'K5: BaseException from a cell escapes the in-process kernel',
        'kernel.py',
        'exec(compile(code, "<cell>", "exec"), self.ns)\n        except BaseException as e:',
        'exec(compile(code, "<cell>", "exec"), self.ns)\n        except (Exception, SystemExit) as e:',
    ),
    (
        'K5: a KeyboardInterrupt raised by a cell in a worker thread escapes',
        'kernel.py',
        '        and threading.current_thread() is threading.main_thread()\n',
        '',
    ),
    (
        'K5: a real Ctrl-C in the main thread is swallowed as a cell error',
        'kernel.py',
        '        isinstance(e, KeyboardInterrupt)\n',
        '        False\n',
    ),
    (
        'A1: a second submit_answer overwrites the first',
        'agent.py',
        'if answer["text"] is None:\n            answer["text"] = str(text)',
        'if True:\n            answer["text"] = str(text)',
    ),
    (
        'A2: an answer recorded during the digest costs another model call',
        'agent.py',
        'digest = kernel.digest()\n            if answer["text"] is not None:',
        'digest = kernel.digest()\n            if False:',
    ),
    (
        'A2: sandbox digest drops the callback calls it collected',
        'kernel.py',
        '        reply = self._ask({"op": "digest"}) or {}\n        self._replay(reply)\n',
        '        reply = self._ask({"op": "digest"}) or {}\n',
    ),
    (
        'A3a: replay continues past a callback that raised',
        'kernel.py',
        '                return f"{type(e).__name__}: {e}", printed',
        '                pass',
    ),
    (
        "A3a: the child's later error hides the callback error",
        'kernel.py',
        'return _cap(out), rejected or reply.get("err")',
        'return _cap(out), reply.get("err") or rejected',
    ),
    (
        'A3b: submit_answer no longer keeps str() of a non-JSON argument',
        'kernel.py',
        'a, k = [str(x) for x in a], {key: str(v) for key, v in k.items()}',
        'pass',
    ),
    (
        'A3b: a non-JSON callback argument is encoded with the reply',
        'kernel.py',
        'calls.append(json.loads(json.dumps([_n, a, k])) + [printed])',
        'calls.append([_n, list(a), k, printed])',
    ),
    (
        'a recovered is_error retry marks a reported cost unmeasured',
        'backend.py',
        '                if self.usage.calls == reported:\n                    self.usage.cost_measured = False',
        '                if True:\n                    self.usage.cost_measured = False',
    ),
    (
        "a failed probe attempt is averaged into the harness floor",
        "backend.py",
        "        failed = b.usage.errors or b.usage.call_retries\n",
        "        failed = b.usage.errors\n",
    ),
    (
        'a worker resolves the answer provider from the environment',
        'bench.py',
        'be = get_backend(model, backend=backend, command=backend_command)',
        'be = get_backend(model)',
    ),
    (
        'a worker resolves the judge provider from the environment',
        'bench.py',
        'jb = get_backend(judge_model, backend=backend, command=backend_command)',
        'jb = get_backend(judge_model)',
    ),
    (
        'main() does not pass the resolved provider to workers',
        'bench.py',
        '                backend=backend_kind,\n                backend_command=backend_command,\n            ): (q, arm)',
        '            ): (q, arm)',
    ),
    (
        'main() probes token reporting on a re-resolved provider',
        'bench.py',
        '    probe_backend = get_backend(\n        a.model, backend=backend_kind, command=backend_command\n    )',
        '    probe_backend = get_backend(a.model)',
    ),
    (
        'main() measures the floor on a re-resolved provider',
        'bench.py',
        '        a.harness_floor = measure_floor(\n            a.model, backend=backend_kind, command=backend_command\n        )',
        '        a.harness_floor = measure_floor(a.model)',
    ),
    (
        'a lost judge vote is counted by the backend and by the judge',
        'bench.py',
        '            backend.usage.errors = counted + lost',
        '            backend.usage.errors += lost',
    ),
    (
        'a recovered lost vote leaves the row a judge error',
        'bench.py',
        '            backend.usage.errors = counted\n            backend.usage.call_retries += lost',
        '            backend.usage.errors = counted + lost',
    ),
    (
        'a recovered lost vote is not visible as a retry',
        'bench.py',
        '            backend.usage.call_retries += lost',
        '            pass',
    ),
    (
        'a crashed worker records a measured cost of zero',
        'bench.py',
        '                    "cost": None,\n                    "judge_cost": None,',
        '                    "cost": 0,\n                    "judge_cost": 0,',
    ),
    (
        'a crashed worker records a task cost of zero',
        'bench.py',
        '                    "task_cost_usd": None,',
        '                    "task_cost_usd": 0,',
    ),
    (
        'a crashed worker records a latency of zero',
        'bench.py',
        '                    "latency_ms": None,',
        '                    "latency_ms": 0,',
    ),
    (
        "a judge that never ran makes the row's cost unmeasurable",
        'bench.py',
        '            judge_cost = 0.0',
        '            judge_cost = None',
    ),
    (
        'regrade leaves the old failure class on a regraded row',
        'regrade.py',
        '                r.update(status)',
        '                r.update(status, failure_class=r.get("failure_class"))',
    ),
    (
        'regrade leaves the old judge error text on a regraded row',
        'regrade.py',
        '                r.pop("judge_error", None)',
        '                pass',
    ),
    (
        "regrade keeps the original judge's name on the row",
        'regrade.py',
        '                r["judge_backend"] = getattr(be, "label", model)',
        '                pass',
    ),
    (
        "regrade keeps the original judge's provenance in the config",
        'regrade.py',
        '        d["config"].update(backend_provenance(kind, command, "judge_"))',
        '        pass',
    ),
    (
        'regrade turns a harness loss into a model error',
        'regrade.py',
        '                    status["failure_class"] = "harness"',
        '                    pass',
    ),
    (
        'regrade leaves task success stale',
        'regrade.py',
        '                r.update(status)',
        '                r.update(status, task_success=False)',
    ),
    (
        'regrade keeps stale judge errors',
        'regrade.py',
        '                r.update(status)',
        '                r.update(status, judge_errors=r.get("judge_errors", 0))',
    ),
    (
        'an unknown cost hides a failed guardrail',
        'experiment.py',
        '"decision": "no-go" if failed else "defer" if unmeasured else "go",',
        '"decision": "defer" if unmeasured else "no-go" if failed else "go",',
    ),
    (
        'unmeasured latency counts as a failed guardrail',
        'experiment.py',
        '        unmeasured.append("latency is not measured for both runs")',
        '        failed.append("latency is not measured for both runs")',
    ),
    (
        'a hook event that is not an object breaks the tool call',
        'hook_spill.py',
        '    if not isinstance(event, dict):',
        '    if False:',
    ),
    (
        "another run's show receipt reopens a spill",
        'metrics.py',
        '            and shown.get("run") in (None, spill.get("run"))',
        '            and True',
    ),
    (
        'a spill read in slices never counts as reopened',
        'metrics.py',
        '        if e.get("e") == "show_part"',
        '        if False',
    ),
    (
        'a slice of a row authorizes a claim',
        'metrics.py',
        '    record("show_part", store=store_id, run=run_id, seq=seq)',
        '    record("show", v=2, store=store_id, run=run_id, lo=seq, hi=seq)',
    ),
    (
        'a metrics line that is not an event reaches the readers',
        'metrics.py',
        '        if not (isinstance(d, dict) and isinstance(d.get("e"), str)\n'
        '                and isinstance(d.get("t"), str)):\n            continue',
        '        if not isinstance(d, dict):\n            continue',
    ),
    (
        'a number in a metrics time crashes a dated read',
        'metrics.py',
        '                and isinstance(d.get("t"), str)):\n',
        '                ):\n',
    ),
    (
        'a claim cites a span whose start is after its end',
        'naru.py',
        '        if lo is None or lo > hi:\n',
        '        if lo is None:\n',
    ),
    (
        'compact plans from a per-line estimate',
        'naru.py',
        '        size = len(ms.doc(without={r.seq for r, _ in plan}))\n',
        '        size -= len(_oneline(row.content)) + 3\n',
    ),
    (
        'a metrics trim keeps the oldest events',
        'metrics.py',
        '    for e in reversed([e for e in events if e["t"] >= cutoff]):\n',
        '    for e in [e for e in events if e["t"] >= cutoff]:\n',
    ),
    (
        'a metrics trim ignores the size limit',
        'metrics.py',
        '        if size > limit:\n            break\n',
        '',
    ),
    (
        'a slice of a large spill leaves no reopen event',
        'naru.py',
        '            metrics.record_show_part(ms.store_id, run, r.seq)\n',
        '',
    ),
    (
        'the triage judge sees a repository name',
        'triage_probe.py',
        '        return "one repository" if r["scope"] else "general"\n',
        '        return r["scope"] or "general"\n',
    ),
    (
        'a pending claim becomes a triage case',
        'triage_probe.py',
        '" AND promoted <> 0 AND (? IS NULL OR created_at >= ?) ORDER BY seq",',
        '" AND (? IS NULL OR created_at >= ?) ORDER BY seq",',
    ),
    (
        'an unreadable triage reply counts as a disagreement',
        'triage_probe.py',
        '"errors": backend.usage.errors + (parsed is None),',
        '"errors": backend.usage.errors,',
    ),
    (
        'a wrong promotion is not counted',
        'triage_probe.py',
        'wrong_promote = sum(row["human"] != "promote" for row in promoted)',
        'wrong_promote = 0',
    ),
    (
        'the triage confidence threshold is ignored',
        'triage_probe.py',
        'if row["confidence"] >= threshold]',
        'if row["confidence"] >= 0]',
    ),
    (
        'a verdict buried in prose is accepted',
        'triage_probe.py',
        '_REPLY.fullmatch(',
        '_REPLY.search(',
    ),
    (
        'the triage parser reads past the first line',
        'triage_probe.py',
        '_REPLY.fullmatch(lines[0].strip().upper())',
        '_REPLY.fullmatch(lines[-1].strip().upper())',
    ),
    (
        'a triage case is shown its own verdict as an example',
        'triage_probe.py',
        'earlier = [h for h in history if h["seq"] < row["seq"]]',
        'earlier = [h for h in history if h["seq"] <= row["seq"]]',
    ),
    (
        'a later decision is shown to the triage judge',
        'triage_probe.py',
        'earlier = [h for h in history if h["seq"] < row["seq"]]',
        'earlier = list(history)',
    ),
    (
        'triage archives a verdict under the threshold',
        'triage_probe.py',
        'if threshold is None or not keep_out or row["confidence"] < threshold:',
        'if threshold is None or not keep_out:',
    ),
    (
        'a triage suggestion run archives claims',
        'triage_probe.py',
        'if threshold is None or not keep_out or row["confidence"] < threshold:',
        'if not keep_out or row["confidence"] < (threshold or 0):',
    ),
    (
        'triage acts on a PROMOTE verdict',
        'triage_probe.py',
        'keep_out = not row["errors"] and row["judge"] != "promote"',
        'keep_out = not row["errors"]',
    ),
    (
        'triage acts on an unreadable reply',
        'triage_probe.py',
        'keep_out = not row["errors"] and row["judge"] != "promote"',
        'keep_out = row["judge"] != "promote"',
    ),
    (
        'an automatic archive leaves no record',
        'triage_probe.py',
        '    if archived:\n',
        '    if False:\n',
    ),
    (
        'sandbox output printed after a rejected callback reaches the model',
        'kernel.py',
        '            out = out[:printed]\n',
        '            pass\n',
    ),
    (
        'a crashed worker reports zero tokens',
        'bench.py',
        '                    "billed_input": None,\n',
        '                    "billed_input": 0,\n',
    ),
    (
        'Jev-promoted block takes budget ahead of a required block',
        'context_policy.py',
        '        selected = _fit(candidates, budget, promoted)',
        '        selected = _fit(candidates, budget)',
    ),
    (
        'Jev answer that cannot fit is delivered over budget',
        'context_policy.py',
        '        if _budgeted_tokens(selected) > budget:\n            selected = None',
        '        if False:\n            selected = None',
    ),
    (
        'bad Jev usage number voids a valid decision',
        'context_policy.py',
        '        int(usage_number(usage.get("input_tokens", 0))),',
        '        int(usage.get("input_tokens", 0) or 0),',
    ),
    (
        'usage coercion accepts negative and non-finite numbers',
        'jev.py',
        '    if not 0 <= value < math.inf:\n        return 0',
        '    if False:\n        return 0',
    ),
    (
        'low-confidence Jev answer is reported as applied',
        'context_policy.py',
        '    if candidates != list(blocks):',
        '    if mode == "jev" and jev_invoked and not jev_errors:',
    ),
    (
        'unknown context checkpoint is skipped silently',
        'context_policy.py',
        '    if checkpoint != "turn" and checkpoint not in JEV_CHECKPOINTS:',
        '    if False:',
    ),
    (
        'budget pressure counts unbudgeted blocks',
        'context_policy.py',
        '    budgeted = [block for block in blocks if block.budgeted]\n    return est(_joined(budgeted)) if budgeted else 0',
        '    budgeted = list(blocks)\n    return est(_joined(budgeted)) if budgeted else 0',
    ),
    (
        'first required block leaves no room for a later recovery handle',
        'context_policy.py',
        '        reserve = floors[index + 1:]',
        '        reserve = []',
    ),
    (
        'line read restarts its timeout on every chunk',
        'jev.py',
        '            elif not self._ready(deadline - time.monotonic()):',
        '            elif not self._ready(1):',
    ),
    (
        'line reader loses a second line that arrived with the first',
        'jev.py',
        '                del self._buffer[: end + 1]',
        '                self._buffer.clear()',
    ),
    (
        'late host answer is read as the next answer',
        'jev.py',
        '        if reader is not None:\n            reader.discard_pending()',
        '        if reader is not None:\n            pass',
    ),
    (
        'host response for another request id is accepted',
        'jev.py',
        '                and decoded.get("request_id", request_id) != request_id',
        '                and False',
    ),
    (
        'extra adapter line shifts later answers',
        'jev.py',
        '            self._reader.discard_pending()',
        '            pass',
    ),
    (
        'MCP notifications extend the call deadline',
        'jev.py',
        '            message = self._read_mcp(deadline)',
        '            message = self._read_mcp(time.monotonic() + self.timeout)',
    ),
    (
        'unexpected adapter failure escapes with the child alive',
        'jev.py',
        '        except Exception as error:\n            # Every failure is handled here',
        '        except (JevError, OSError, subprocess.TimeoutExpired) as error:\n            # Every failure is handled here',
    ),
    (
        'unserializable request counts an error without an attempt',
        'jev.py',
        '        self.usage.attempts += 1\n        try:\n            request = json.dumps(payload',
        '        try:\n            request = json.dumps(payload',
    ),
    (
        'the agent counts unbudgeted blocks as budget pressure',
        'agent.py',
        '    if budget_pressure(blocks, budget):\n',
        '    if est("\\n\\n".join(block.render() for block in blocks)) > budget:\n',
    ),
    (
        'a judge verdict followed by a reason is a lost vote',
        'bench.py',
        '        v = lines[0].strip().upper() if lines else ""\n',
        '        v = reply.strip().upper()\n',
    ),
    (
        'a second run replaces the first results file',
        'bench.py',
        '    out = fresh_path(DATA.parent / "results" / f"{a.tag}_{a.split}_n{len(qs)}.json")\n',
        '    out = DATA.parent / "results" / f"{a.tag}_{a.split}_n{len(qs)}.json"\n',
    ),
    (
        'a finished row is not saved until the run ends',
        'bench.py',
        '            saved.write(json.dumps(r) + "\\n")\n',
        '',
    ),
    (
        'a raise in the report loses the run',
        'bench.py',
        '    with open(out, "w") as handle:\n        json.dump({"config": cfg, "rows": rows}, handle, indent=1)\n    partial.unlink()\n\n    for arm in arms:\n        report([r for r in rows if r["arm"] == arm], arm, a.harness_floor, measured)\n    separability(rows, arms)\n',
        '    for arm in arms:\n        report([r for r in rows if r["arm"] == arm], arm, a.harness_floor, measured)\n    separability(rows, arms)\n    with open(out, "w") as handle:\n        json.dump({"config": cfg, "rows": rows}, handle, indent=1)\n    partial.unlink()\n',
    ),
    (
        'a complete run leaves its partial file behind',
        'bench.py',
        '    partial.unlink()\n',
        '',
    ),
    (
        'a negative harness floor is accepted',
        'bench.py',
        '    if a.harness_floor is not None and a.harness_floor < 0:\n',
        '    if False:\n',
    ),
    (
        'a floor for a backend without token counts is dropped silently',
        'bench.py',
        '    if a.harness_floor is not None and not measured:\n',
        '    if False:\n',
    ),
    (
        'cost per success ignores the failed rows',
        'experiment.py',
        'round(sum(effective_costs) / success, 6)',
        'round(sum(c for r, c in zip(rows, effective_costs) if _task_success(r)) / success, 6)',
    ),
    (
        'a measured floor that differs blocks the comparison',
        'experiment.py',
        '"jev_command", "harness_floor")',
        '"jev_command")',
    ),
    (
        'a setting that is not a number crashes every hook',
        'metrics.py',
        '    except ValueError:\n        print(f"naru: {name}=',
        '    except ZeroDivisionError:\n        print(f"naru: {name}=',
    ),
    (
        'the spill threshold is read with a bare int',
        'hook_spill.py',
        'THRESHOLD = metrics.env_int("NARU_SPILL_THRESHOLD", 2400)',
        'THRESHOLD = int(os.environ.get("NARU_SPILL_THRESHOLD", "2400"))',
    ),
    (
        "the inbox skips stale facts",
        "naru.py",
        "        pend, stale = ms.pending(), _stale(ms)\n",
        "        pend, stale = ms.pending(), []\n",
    ),
    (
        "a hung check blocks the inbox",
        "naru.py",
        "timeout=CHECK_SECONDS, cwd=",
        "cwd=",
    ),
    (
        "claim drops its check command",
        "naru.py",
        "                check_cmd=check,\n",
        "",
    ),
    (
        "repository facts leak into the general doc",
        "ms.py",
        '"SELECT * FROM conversation_history WHERE promoted=1 AND scope IS ?"',
        '"SELECT * FROM conversation_history WHERE promoted=1 AND (scope IS ? OR 1)"',
    ),
    (
        "the hook drops repository facts",
        "naru.py",
        '    repo_doc = ms.repo_doc(repo) if repo else ""\n',
        '    repo_doc = ""\n',
    ),
    (
        "claim --repo stores no scope",
        "naru.py",
        "source_seq_hi=hi, scope=scope,",
        "source_seq_hi=hi, scope=None,",
    ),
    (
        "the repository id drops the owner of an ssh remote",
        "naru.py",
        '.removesuffix(".git").replace(":", "/").split("/")',
        '.removesuffix(".git").split("/")',
    ),
    (
        "Claude reads AGENTS.md beside a CLAUDE.md",
        "naru.py",
        '    agents = [] if found else [d / "AGENTS.md" for d in dirs]\n',
        '    agents = [d / "AGENTS.md" for d in dirs]\n',
    ),
    (
        "Claude and Codex share delivery state",
        "naru.py",
        '    return f"{harness}:{session_id}"\n',
        '    return f"codex:{session_id}"\n',
    ),
    (
        "a new Codex session gets the doc twice",
        "naru.py",
        '    in_file = event_name == "SessionStart" and _hook_file_has(doc, harness, cwd)\n',
        "    in_file = False\n",
    ),
    (
        "a running Codex session skips a promotion",
        "naru.py",
        '    in_file = event_name == "SessionStart" and _hook_file_has(doc, harness, cwd)\n',
        "    in_file = _hook_file_has(doc, harness, cwd)\n",
    ),
    (
        "subagents are told to file claims",
        "naru.py",
        "doc, harness, subagent=event_name == \"SubagentStart\",",
        "doc, harness, subagent=False,",
    ),
    (
        "inbox hides the promotion rule",
        "naru.py",
        "        print(PROMOTE_RULE + \"\\n\")\n",
        "",
    ),
    (
        "claim accepts any length",
        "naru.py",
        "    if size > CLAIM_BYTES:\n",
        "    if False:\n",
    ),
    (
        "claim limit counts characters",
        "naru.py",
        "    size = len(text.encode())\n",
        "    size = len(text)\n",
    ),
    (
        "show ignores its output budget",
        "naru.py",
        "        if shown and used + size > SHOW_CHARS:\n",
        "        if False:\n",
    ),
    (
        "show writes a receipt for rows it did not print",
        "naru.py",
        "metrics.record_show(ms.store_id, run, shown[0].seq, shown[-1].seq)",
        "metrics.record_show(ms.store_id, run, rows[0].seq, rows[-1].seq)",
    ),
    (
        "a slice of one row writes a receipt",
        "naru.py",
        "            return\n        if shown and used",
        "            metrics.record_show(ms.store_id, run, r.seq, r.seq)\n"
        "            return\n        if shown and used",
    ),
    (
        "show prints an oversized row whole",
        "naru.py",
        "part = r.content[at:at + SHOW_CHARS]",
        "part = r.content[at:]",
    ),
    (
        "inject does not record the file it wrote",
        "naru.py",
        "            ms.remember_target(os.path.realpath(args[0]))\n",
        "",
    ),
    (
        "context policy drops the recovery handle",
        "context_policy.py",
        '        if self.recovery:\n            body += "\\n-> " + self.recovery',
        '        if False:\n            body += "\\n-> " + self.recovery',
    ),
    (
        "low-confidence Jev choices change context",
        "context_policy.py",
        '                    if answer and answer["confidence"] >= MIN_JEV_CONFIDENCE:',
        '                    if answer and answer["confidence"] <= MIN_JEV_CONFIDENCE:',
    ),
    (
        "metadata evaluator receives raw block content",
        "context_policy.py",
        '            "token_count": self.token_count,\n            "provenance":',
        '            "token_count": self.token_count,\n            "content": self.content,\n            "provenance":',
    ),
    (
        "malformed Jev response bypasses deterministic fallback",
        "context_policy.py",
        "        except Exception as error:\n            jev_errors = 1",
        "        except Exception as error:\n            raise",
    ),
    (
        "trace index consumes the mutable context budget",
        "context_policy.py",
        "        (i, block) for i, block in enumerate(blocks) if not block.budgeted",
        "        (i, block) for i, block in enumerate(blocks) if False",
    ),
    (
        "Jev bridge accepts an untyped response",
        "jev.py",
        '    if isinstance(value.get("answers"), dict):',
        "    if True:",
    ),
    (
        "regrade leaves task success stale",
        "regrade.py",
        "                r.update(status)",
        "                r.update(status, task_success=False)",
    ),
    (
        "regrade leaves task cost stale",
        "regrade.py",
        '                base_cost = r.get("cost", 0)',
        '                base_cost = None',
    ),
    (
        "agent context metrics record prompt payloads",
        "metrics.py",
        '        "fallback_reason",\n    )',
        '        "fallback_reason",\n        "prompt",\n    )',
    ),
    (
        "Jev bridge leaks command stderr",
        "jev.py",
        '            raise JevError("command_failed")',
        "            raise JevError(process.stderr)",
    ),
    (
        "persistent Jev pays startup per decision",
        "jev.py",
        "        if process is None or process.poll() is not None:",
        "        if True:",
    ),
    (
        "Jev bridge accepts an MCP error result",
        "jev.py",
        '    if value.get("isError") is True:',
        "    if False:",
    ),
    (
        "MCP JSON-RPC result is not decoded",
        "jev.py",
        '    if "result" in value and value.get("result") is not None:',
        "    if False:",
    ),
    (
        "host Jev bridge loses its request marker",
        "jev.py",
        '        output_stream.write(f"\\n{prefix}{encoded}\\n")',
        "        output_stream.write(encoded)",
    ),
    (
        "Jev ignores its input-size safety cap",
        "context_policy.py",
        "        and jev_request_tokens <= JEV_INPUT_TOKEN_BUDGET\n",
        "        and True\n",
    ),
    (
        "telemetry copies task identifiers",
        "bench.py",
        '    return hashlib.sha256(str(value).encode()).hexdigest()[:16]',
        "    return str(value)",
    ),
    (
        "first Jev checkpoint is skipped",
        "agent.py",
        "    last_jev_checkpoint = object()",
        "    last_jev_checkpoint = None",
    ),
    (
        "normalized usage loses cache reads",
        "backend.py",
        '            "cache_read_tokens": self.cache_read,',
        '            "cache_read_tokens": 0,',
    ),
    (
        "Jev usage loses cache reads",
        "jev.py",
        '            "cache_read_tokens": self.cache_read_tokens,',
        '            "cache_read_tokens": 0,',
    ),
    (
        "paired experiment accepts different question sets",
        "experiment.py",
        '    if set(left) != set(right):',
        "    if False:",
    ),
    (
        "paired experiment trusts unmeasured provider cost",
        "experiment.py",
        '    return bool(run["config"].get("tokens_measured") is True) and all(',
        "    return bool(True) and all(",
    ),
    (
        "paired experiment omits Jev cost from adoption",
        "experiment.py",
        '    if calls and not row.get("cost_includes_jev", False):',
        "    if False:",
    ),
    (
        "rag falls through to full",
        "bench.py",
        'if arm == "rag":\n        ms, _ = ingest(q, build_index=False, db=":memory:")',
        'if False:\n        ms, _ = ingest(q, build_index=False, db=":memory:")',
    ),
    (
        "benchmark jobs share process stdout",
        "bench.py",
        "from concurrent.futures import Future, ProcessPoolExecutor, as_completed",
        (
            "from concurrent.futures import ThreadPoolExecutor as "
            "ProcessPoolExecutor, as_completed"
        ),
    ),
    (
        "rag creates a sandbox file log",
        "bench.py",
        'ms, _ = ingest(q, build_index=False, db=":memory:")',
        "ms, _ = ingest(q, build_index=False)",
    ),
    (
        "errored runs score as wrong answers",
        "bench.py",
        'if not r.get("errors") and not r.get("judge_errors")',
        "if True",
    ),
    (
        "judge accepts a verdict prefix",
        "bench.py",
        'if v == "CORRECT":',
        'if v.startswith("CORRECT"):',
    ),
    (
        "saved answers truncate before the judge boundary",
        "bench.py",
        "                else candidate",
        "                else candidate[:400]",
    ),
    (
        "regrade keeps stale judge errors",
        "regrade.py",
        "                r.update(status)",
        '                r.update(status, judge_errors=r.get("judge_errors", 0))',
    ),
    (
        "regrade accepts legacy truncated answers",
        "regrade.py",
        "if old_format < RESULT_FORMAT and any(",
        "if False and any(",
    ),
    (
        "unmeasured judge errors print as zero",
        "bench.py",
        'if all("judge_errors" in r for r in rows)',
        "if True",
    ),
    (
        "no Bonferroni across the arm pairs",
        "bench.py",
        "alpha = 0.05 / pairs",
        "alpha = 0.05",
    ),
    (
        "failed arms relax the planned threshold",
        "bench.py",
        "alpha = 0.05 / pairs",
        "alpha = 0.05 / len(list(combinations(verdicts, 2)))",
    ),
    (
        "duplicate result rows overwrite each other",
        "bench.py",
        'if len(qids) != len(set(qids)):',
        "if False:",
    ),
    (
        "separability verdict inverted",
        "bench.py",
        'f"REAL at p<{alpha:.3g}"\n            if p < alpha',
        'f"REAL at p<{alpha:.3g}"\n            if p >= alpha',
    ),
    (
        "gap names the losing arm",
        "bench.py",
        "gap = 100 * (only_b - only_a) / shared",
        "gap = 100 * (only_a - only_b) / shared",
    ),
    (
        "main() stops validating --arms",
        "bench.py",
        "unknown = unknown_arms(arms)",
        "unknown = []",
    ),
    (
        "main() accepts duplicate arms",
        "bench.py",
        'if len(set(arms)) != len(arms):\n        sys.exit("--arms must not contain duplicates")',
        "if False:\n        sys.exit(\"--arms must not contain duplicates\")",
    ),
    (
        "--rag-k accepts SQLite's 'no limit'",
        "bench.py",
        "if a.rag_k < 1:",
        "if False:",
    ),
    (
        "run config records the backend's arguments",
        "bench.py",
        'return (shlex.split(cmd) or ["auto"])[0] if cmd else "auto"',
        'return cmd if cmd else "auto"',
    ),
    (
        "prompt estimates omit the system text",
        "backend.py",
        'supplied = f"{system}\\n\\n{p}" if system else p',
        "supplied = p",
    ),
    (
        "failed floor calls report a measured value",
        "backend.py",
        "if not result or failed or not b.usage.billed_input:",
        "if not b.usage.billed_input:",
    ),
    (
        "later failures discard known answer usage",
        "bench.py",
        '"billed_input": be.usage.billed_input,',
        '"billed_input": 0,',
    ),
    (
        "BEAM drops estimated prompt totals",
        "beam.py",
        'row.get("prompt_tokens_estimated", 0)',
        'row.get("peak_view_tokens", 0)',
    ),
    (
        "rag hits keep BM25 rank order",
        "bench.py",
        'sorted(hits, key=lambda h: h["seq"])',
        "hits",
    ),
    (
        "rsm packer exceeds its token budget",
        "bench.py",
        'if est("\\n\\n".join((*groups, group))) > budget:',
        "if False:",
    ),
    (
        "rsm runs without an embedder",
        "bench.py",
        'if "rsm" in arms:',
        "if False:",
    ),
    (
        "zero centroid reaches division",
        "bench.py",
        "    if not norm:\n        return None",
        "    if False:\n        return None",
    ),
    (
        "FTS5 operators reach the query from question text",
        "bench.py",
        "t.lower() if t in _FTS_OPS else t for t in question.split()",
        "t for t in question.split()",
    ),
    (
        "McNemar p-value becomes one-sided",
        "noise.py",
        "return a_only, b_only, min(1.0, 2 * tail)",
        "return a_only, b_only, min(1.0, tail)",
    ),
    (
        "noise keeps errored rows",
        "noise.py",
        "if backend or judge:",
        "if False:",
    ),
    (
        "noise hides exclusion counts",
        "noise.py",
        'f"  {name} | excluded {excluded[\'rows\']} error row(s)"',
        'f"  {name} | excluded {0} error row(s)"',
    ),
    (
        "a refused rlimit is reported as applied",
        "kernel.py",
        'applied[name] = f"NOT APPLIED: {type(e).__name__}"',
        "applied[name] = want",
        # Linux grants RLIMIT_AS, so the except branch never runs there and the
        # mutation is a no-op. macOS refuses it, which is the whole reason the
        # branch exists.
        'sys.platform == "darwin"',
    ),
    (
        "kernel digest copies the full resident list",
        "kernel.py",
        "items = v[:200] if isinstance(v, (list, tuple)) else []",
        "items = list(v)[:200] if isinstance(v, (list, tuple)) else []",
    ),
    (
        "a crashed child is reported as a timeout",
        "kernel.py",
        'f"exceeded {self.timeout}s wall clock"\n            if hung',
        'f"exceeded {self.timeout}s wall clock"\n            if not hung',
    ),
    (
        "sandbox stderr becomes a blocking pipe",
        "kernel.py",
        "stderr=self._stderr,",
        "stderr=subprocess.PIPE,",
    ),
    (
        "a first prose reply is banked as the answer",
        "agent.py",
        "if turn == 0 and turn < max_turns - 1:",
        "if False:",
    ),
    (
        "agent trace omits the system prompt",
        "agent.py",
        '"prompt_tokens": est(f"{system}\\n\\n{prompt}"),',
        '"prompt_tokens": est(prompt),',
    ),
    (
        "agent.py never takes the sandbox branch",
        "agent.py",
        'if os.environ.get("NARU_KERNEL") == "sandbox" and path and path != ":memory:":',
        "if False:",
    ),
    (
        "run_naru leaves its kernel open",
        "agent.py",
        "        kernel.close()",
        "        pass",
    ),
    (
        "agent trace uses a local sequence",
        "agent.py",
        "reply_seq = ms.append(",
        "reply_seq = 0\n            ms.append(",
    ),
    (
        "invalid headline state reaches the log",
        "agent.py",
        "or not isinstance(verified, list)",
        "or False",
    ),
    (
        "headline state is never persisted",
        "agent.py",
        'kind="agent_state",',
        'kind="agent_state_off",',
    ),
    (
        "default search exposes agent trace",
        "ms.py",
        "return f\"({column} IS NULL OR {column} NOT GLOB 'agent_*')\"",
        "return \"1\"",
    ),
    (
        "session-scoped recovery includes other rows",
        "ms.py",
        'where.append("session_id IS ?")\n            params.append(session_id)',
        "pass",
    ),
    (
        "source range accepts another run",
        "ms.py",
        'if {r["seq"] for r in rows} != {source_seq_lo, source_seq_hi}:',
        "if False:",
    ),
    (
        "externalized trace pointer loses its session",
        "ms.py",
        'f"-> ms.expand({seq}{scope})]"',
        'f"-> ms.expand({seq})]"',
    ),
    (
        "trace index pointer loses its session",
        "agent.py",
        '                "session_id": run_id,',
        '                "session_id": None,',
    ),
    (
        "callback dispatch is unguarded in the parent",
        "kernel.py",
        (
            "            try:\n"
            "                fn(*args, **kwargs)\n"
            "            except Exception as e:\n"
            "                # The arguments come from model-authored code. Dispatching them\n"
            "                # unguarded let `headline(1,2,3,4,5)` raise a live TypeError out\n"
            "                # of run() and into the harness — the one thing a child process\n"
            "                # is here to prevent.\n"
            "                return f\"{type(e).__name__}: {e}\", printed"
        ),
        "            fn(*args, **kwargs)",
    ),
    (
        "the log path stays in the child's environment",
        "kernel.py",
        'db = os.environ.pop("NARU_KERNEL_DB", None)',
        'db = os.environ.get("NARU_KERNEL_DB")',
    ),
    (
        "submit_answer no longer stops the cell",
        "kernel.py",
        '            if _n == "submit_answer":\n                raise _Done()',
        '            if False:\n                raise _Done()',
    ),
    (
        "the child opens the log writable",
        "kernel.py",
        'ns["ms"] = MemorySurface.open_readonly(db).readonly()',
        'ns["ms"] = MemorySurface(db).readonly()',
    ),
    (
        "the child runs without -I, so CWD is importable",
        "kernel.py",
        '            "-I",\n            "-c",',
        '            "-c",',
    ),
    (
        "an in-memory log is accepted for a child process",
        "kernel.py",
        'if db == ":memory:":',
        "if False:",
    ),
    (
        "prune preview forgets PRUNE_KEEP",
        "ms.py",
        (
            '" WHERE created_at IS NOT NULL AND created_at < ?" + PRUNE_KEEP,\n'
            "            (before_iso,),\n        ).fetchone()"
        ),
        (
            '" WHERE created_at IS NOT NULL AND created_at < ?",\n'
            "            (before_iso,),\n        ).fetchone()"
        ),
    ),
    (
        "prune does not reserve the writer",
        "ms.py",
        '        self.db.execute("BEGIN IMMEDIATE")\n        try:\n            doomed =',
        "        try:\n            doomed =",
    ),
    (
        "blob gc does not reserve the writer",
        "ms.py",
        '        self.db.execute("BEGIN IMMEDIATE")\n        try:\n            if not self.blobs.is_dir():',
        "        try:\n            if not self.blobs.is_dir():",
    ),
    (
        "prune deletes promoted provenance",
        "ms.py",
        "curated.source_run_id = conversation_history.session_id",
        "0",
    ),
    (
        "prune keeps dropped provenance",
        "ms.py",
        "curated.promoted IN (0, 1)",
        "curated.promoted <> 0",
    ),
    (
        "promoted provenance has no range index",
        "ms.py",
        "CREATE INDEX IF NOT EXISTS ix_promoted_sources",
        "CREATE INDEX IF NOT EXISTS ix_promoted_sources_off",
    ),
    (
        "store identity ignores database incarnation",
        "ms.py",
        'f"{location}\\0{store_uuid}".encode()',
        "location.encode()",
    ),
    (
        "legacy store metadata is rejected",
        "ms.py",
        'if "key" in meta_cols:',
        "if False:",
    ),
    (
        "an existing store gets a no-op metadata write",
        "ms.py",
        "if row is None:",
        "if True:",
    ),
    (
        "blob gc deletes live payloads",
        "ms.py",
        "if not path.is_file() or str(path) in live:",
        "if not path.is_file():",
    ),
    (
        "outline has no session index",
        "ms.py",
        "CREATE INDEX IF NOT EXISTS ix_session_id",
        "CREATE INDEX IF NOT EXISTS ix_session_id_off",
    ),
    (
        "show receipt ignores store identity",
        "metrics.py",
        'and e.get("store") == store_id',
        "and True",
    ),
    (
        "show receipt ignores run identity",
        "metrics.py",
        'and e.get("run") == run_id',
        "and True",
    ),
    (
        "legacy show receipt authorizes a claim",
        "metrics.py",
        'e.get("v") == 2',
        "True",
    ),
    (
        "separate endpoint receipts cover a span",
        "metrics.py",
        'and e["lo"] <= lo <= hi <= e["hi"]',
        'and (e["lo"] <= lo <= e["hi"] or e["lo"] <= hi <= e["hi"])',
    ),
    (
        "show receipts never link back to spills",
        "metrics.py",
        'and shown["lo"] <= spill["seq"] <= shown["hi"]',
        "and False",
    ),
    (
        "spill metrics omit store identity",
        "hook_spill.py",
        "        store=ms.store_id,",
        "        store=None,",
    ),
    (
        "empty show records evidence",
        "naru.py",
        (
            "    if shown:\n"
            "        metrics.record_show(ms.store_id, run, shown[0].seq, shown[-1].seq)"
        ),
        (
            "    metrics.record_show(ms.store_id, run, "
            "shown[0].seq if shown else 0, "
            "shown[-1].seq if shown else 10**9)"
        ),
    ),
    (
        "inject treats an unreadable file as empty",
        "naru.py",
        "except FileNotFoundError:",
        "except (OSError, UnicodeDecodeError):",
    ),
    (
        "Codex repeats unchanged Naru context",
        "naru.py",
        '            and _hook_seen(ms, session_id, harness) == doc_hash):',
        '            and False):',
    ),
    (
        "Codex delivery state bypasses its typed table",
        "naru.py",
        "    remember_context_delivery(\n",
        "    ms.append(\n",
    ),
    (
        "legacy Codex delivery state is ignored",
        "naru.py",
        (
            "    rows = ms.sql_query(\n"
            "        \"SELECT content, created_at FROM conversation_history\"\n"
            "        \" WHERE kind='agent_state' AND agent_id='codex' AND session_id=?\"\n"
            "        \" ORDER BY seq DESC LIMIT 1\",\n"
            "        (session_id,),\n"
            "    )"
        ),
        "    rows = []",
    ),
    (
        "Codex delivery metrics omit the harness",
        "naru.py",
        '        harness=harness,\n        hook=event_name,',
        '        harness="legacy",\n        hook=event_name,',
    ),
    (
        "Codex refresh watches only the highest promoted seq",
        "naru.py",
        "doc_hash = hashlib.sha256((doc + repo_doc).encode()).hexdigest()",
        "doc_hash = str(doc_seq)",
    ),
    (
        "paired probe omits approved context",
        "curation_probe.py",
        (
            "    system = (\n"
            "        BASE_SYSTEM if arm == \"plain\" else "
            "f\"{BASE_SYSTEM}\\n\\n{_hook_context(doc)}\"\n"
            "    )"
        ),
        "    system = BASE_SYSTEM",
    ),
    (
        "paired probe ignores forbidden answer text",
        "curation_probe.py",
        'return {"passed": not missing and not present, "missing": missing, "present": present}',
        'return {"passed": not missing, "missing": missing, "present": present}',
    ),
    (
        "paired probe accepts duplicate case ids",
        "curation_probe.py",
        "    if len(ids) != len(set(ids)):",
        "    if False:",
    ),
    (
        "paired probe scores failed model calls",
        "curation_probe.py",
        (
            "            if not row[\"plain\"][\"usage\"][\"errors\"]\n"
            "            and not row[\"naru\"][\"usage\"][\"errors\"]"
        ),
        "            if True",
    ),
    (
        "a long pasted prompt counts as a fact use",
        "ms.py",
        "        if len(prompt) > USE_PROMPT_CHARS:\n            return []\n",
        "",
    ),
    (
        "common words count toward a fact use",
        "ms.py",
        "rare_in[w] <= USE_RARE_IN",
        "rare_in[w] > 0",
    ),
    (
        "repository facts are counted as uses",
        "ms.py",
        "            \" AND scope IS NULL AND kind IN ('claim','skill')\")]\n        rare_in",
        "            \" AND kind IN ('claim','skill')\")]\n        rare_in",
    ),
    (
        "the prompt hook does not count uses",
        "naru.py",
        '            ms.record_use(event["prompt"], datetime.now().date().isoformat())',
        "            pass",
    ),
    (
        "compact ranks by length instead of use",
        "naru.py",
        "key=lambda r: (counts.get(r.seq, 0), -len(r.content), r.seq)",
        "key=lambda r: (-len(r.content), r.seq)",
    ),
    (
        "compact judges a fact newer than the window",
        "naru.py",
        '\n        if (r.created_at or "")[:10] <= since]',
        "]",
    ),
    (
        "compact applies before counting covers the window",
        "naru.py",
        "        if not ready:\n            print(f\"--apply refused",
        "        if False:\n            print(f\"--apply refused",
    ),
    (
        "compact rejects instead of archiving",
        "naru.py",
        "if uses == 0 and _decide(ms, r.seq, False, expect=1)]",
        "if uses == 0 and _reject(ms, r.seq, expect=1)]",
    ),
    (
        "compact counts a holiday as days of evidence",
        "naru.py",
        "    ready = days >= USE_DAYS\n",
        "    ready = days > 0\n",
    ),
    (
        "the use window ignores its day limit",
        "ms.py",
        '"SELECT day FROM fact_use WHERE seq=0 ORDER BY day DESC LIMIT ?", (days,))]',
        '"SELECT day FROM fact_use WHERE seq=0 ORDER BY day DESC")]',
    ),
    (
        "an automatic compact archives a used fact",
        "naru.py",
        "if uses == 0 and _decide(ms, r.seq, False, expect=1)]",
        "if _decide(ms, r.seq, False, expect=1)]",
    ),
    (
        "an automatic compact leaves no record",
        "naru.py",
        '        metrics.record("compact", archived=done, budget=budget, before=size, after=now)\n',
        "",
    ),
    (
        "search returns rejected claims",
        "ms.py",
        '        where.append("c.promoted <> -2")\n',
        "",
    ),
    (
        "a dangling search operator reaches FTS5",
        "ms.py",
        "            if out and out[-1] not in ops and i + 1 < len(toks) and toks[i + 1] not in ops:\n",
        "            if True:\n",
    ),
    (
        "an empty search reaches FTS5",
        "ms.py",
        "        if not match:\n            return []\n",
        "",
    ),
    (
        "a worktree's .git file is ignored",
        "naru.py",
        "        if dot.is_file():\n            text = dot.read_text()",
        "        if False:\n            text = dot.read_text()",
    ),
    (
        "a worktree's commondir is ignored",
        "naru.py",
        "            if common.is_file():\n",
        "            if False:\n",
    ),
    (
        "any remote section supplies the origin url",
        "naru.py",
        """            section = re.fullmatch(r'\\[\\s*remote\\s+"origin"\\s*\\]', s, re.I) is not None\n""",
        """            section = "remote" in s.lower()\n""",
    ),
    (
        "a quoted origin url keeps its quotes",
        "naru.py",
        """            return value[1:-1] if value[:1] == value[-1:] == '"' else value\n""",
        """            return value\n""",
    ),
    (
        "an inline config comment stays in the url",
        "naru.py",
        '            value = re.split(r"\\s[#;]", m.group(1))[0].strip()\n',
        "            value = m.group(1).strip()\n",
    ),
    (
        "the hook imports subprocess again",
        "naru.py",
        "import pathlib\nimport re\n",
        "import pathlib\nimport re\nimport subprocess\n",
    ),
    (
        "opening a store imports tempfile again",
        "ms.py",
        "import sqlite3\nimport threading\n",
        "import sqlite3\nimport tempfile\nimport threading\n",
    ),
    (
        "an unresolved key is printed raw",
        "ms.py",
        'lines.append(f"▲ {kind} {_oneline(key)} — {len(rows)} versions")',
        'lines.append(f"▲ {kind} {key} — {len(rows)} versions")',
    ),
    (
        "an unresolved agent name is printed raw",
        "ms.py",
        "{_oneline(r.agent_id or 'unknown')}",
        "{r.agent_id or 'unknown'}",
    ),
]


def selfcheck_command(target):
    """Return the command that owns invariants in target."""
    return {
        "ms.py": ["ms.py"],
        "kernel.py": ["kernel.py"],
        "agent.py": ["agent.py"],
        "eviction.py": ["eviction.py"],
        "naru.py": ["naru.py", "--selfcheck"],
        "noise.py": ["noise.py", "--selfcheck"],
        "metrics.py": ["metrics.py", "--selfcheck"],
        "hook_spill.py": ["hook_spill.py", "--selfcheck"],
        "curation_probe.py": ["curation_probe.py", "--selfcheck"],
        "triage_probe.py": ["triage_probe.py", "--selfcheck"],
        "backend.py": ["backend.py", "--selfcheck"],
        "regrade.py": ["regrade.py", "--selfcheck"],
        "beam.py": ["beam.py", "--selfcheck"],
        "context_policy.py": ["context_policy.py"],
        "jev.py": ["jev.py"],
        "experiment.py": ["experiment.py", "--selfcheck"],
    }.get(target, ["bench.py", "--selfcheck"])


def run_selfcheck(target, cwd):
    """Run one self-check with an outer deadline."""
    try:
        return subprocess.run(
            [sys.executable, *selfcheck_command(target)],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
            timeout=SELF_CHECK_TIMEOUT,
        )
    except subprocess.TimeoutExpired as error:
        return subprocess.CompletedProcess(
            error.cmd,
            124,
            stdout="",
            stderr=f"timed out after {SELF_CHECK_TIMEOUT}s\n",
        )


def run_mutated(target, find, replace):
    """Apply one edit in a throwaway copy and return the self-check result."""
    body = (REPO / target).read_text()
    if find not in body:
        raise AssertionError(
            f"anchor not found in {target} — the code moved. Re-confirm this "
            f"mutation still describes a real bug, then update the anchor:\n{find}"
        )
    with tempfile.TemporaryDirectory() as work_dir:
        work = pathlib.Path(work_dir)
        for name in (*COPY, "bench.py"):
            shutil.copy(REPO / name, work / name)
        published = REPO / "results" / "published"
        if published.is_dir():
            (work / "results" / "published").mkdir(parents=True)
            for f in published.glob("*.json"):
                shutil.copy(f, work / "results" / "published" / f.name)
        mutated = body.replace(find, replace)
        try:
            ast.parse(mutated, filename=target)
        except SyntaxError as error:
            raise AssertionError(
                f"mutation creates invalid Python in {target}: {error}"
            ) from error
        (work / target).write_text(mutated)
        return run_selfcheck(target, work)


def mutation_caught(result):
    """Return whether a valid self-check rejected the mutation."""
    if result.returncode == 124 or result.returncode < 0:
        raise RuntimeError(
            f"self-check infrastructure failed with exit {result.returncode}: "
            f"{result.stderr.strip()}"
        )
    return result.returncode != 0


def main():
    try:
        mutation_caught(subprocess.CompletedProcess([], 124, "", "outer timeout"))
    except RuntimeError:
        pass
    else:
        raise AssertionError("an outer timeout counted as a caught mutation")

    for target in dict.fromkeys(m[1] for m in MUTATIONS):
        result = run_selfcheck(target, REPO)
        if result.returncode:
            print(
                f"baseline failed for {target}, exit {result.returncode}",
                file=sys.stderr,
            )
            print(result.stdout, end="", file=sys.stderr)
            print(result.stderr, end="", file=sys.stderr)
            return 1

    survivors, skipped, failures = [], [], []
    for mutation in MUTATIONS:
        name, target, find, replace = mutation[:4]
        only_if = mutation[4] if len(mutation) > 4 else None
        if only_if and not eval(only_if):
            print(f"  {'n/a':9} {name}  ({only_if})")
            skipped.append(name)
            continue
        result = run_mutated(target, find, replace)
        try:
            caught = mutation_caught(result)
        except RuntimeError as error:
            print(f"  {'FAILED':9} {name}  ({error})")
            failures.append(name)
            continue
        print(f"  {'caught' if caught else 'SURVIVED':9} {name}")
        if not caught:
            survivors.append(name)
    n = len(MUTATIONS) - len(skipped)
    if failures:
        print(f"\n{len(failures)} mutation run(s) had infrastructure failures:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    if survivors:
        print(
            f"\n{len(survivors)} of {n} mutations survived — those checks are decorative:"
        )
        for s in survivors:
            print(f"  - {s}")
        return 1
    tail = f" ({len(skipped)} n/a on {sys.platform})" if skipped else ""
    print(f"\nok — {n}/{n} mutations caught{tail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
