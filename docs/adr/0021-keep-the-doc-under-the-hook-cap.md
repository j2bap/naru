# 0021. Keep the doc under the hook cap with use-ranked compaction

## Context

A promoted fact stays in the doc until a person retires it, and nothing asks
the person to. On 2026-12-08 the general doc held 84 facts and 22,802
characters. Promotions per month went from 16 in September to 17 in October
and 37 in November.

The size is now a delivery failure, not only a cost. Claude Code shows the
model only a 2,000-character preview of hook context over 10,000 characters
(ADR 0017). From 2026-11-20 to 2026-12-08, the metrics file recorded these
Claude Code deliveries over 10,000 characters:

| Hook | Over the cap |
|---|---|
| `SubagentStart` | 206 of 206 |
| `UserPromptSubmit` | 75 of 75 |
| `SessionStart` | 17 of 118 |

Research gives three constraints:

- Context files do not generally raise coding-agent success and add over 20%
  to inference cost. They help for non-standard practices (arXiv 2602.11988).
  A smaller doc of the facts that matter is the target.
- A wrong deletion costs more than a wrong keep. With unreliable labels,
  hard-dropping stale facts turned a gain of about +0.2 into a loss of about
  -0.18 (arXiv 2611.17338). Utility-based deletion helps only with a strict
  evaluator, and a noisy one makes agents worse (arXiv 2505.16067).
- Eviction errors are mostly permanent unless the evicted item can come back
  (arXiv 2609.08279). Consolidation, such as merging stored rules, can
  reproduce its own errors and needs to be reversible and auditable (arXiv
  2610.27406, arXiv 2609.33013). ACE removes duplicates lazily, only when the
  context is over budget (arXiv 2510.04618).

Verdicts are columns, so the store has no history of facts a person demoted,
and no labelled data for a replay as in ADR 0020. The usage signal was
measured instead, by replaying 30 days of real prompts against the 84 facts:

| Rule | Result |
|---|---|
| Archive rule: two shared significant words | every fact matched, median 378 prompts |
| Two shared words that occur in at most two facts, prompts up to 1,500 characters | 16 facts unmatched, quartiles 1, 2 and 6 prompts |

Under the second rule, 7 of the 14 facts a person picked for removal were
among the 20 least matched. Adding the shell commands the agents ran changed
9 of those 20, so the signal is useful for ranking and noisy as a verdict.

## Decision

- The prompt hook counts, per day, the promoted general facts that each
  prompt touches, in a `fact_use` table. A prompt counts toward a fact when
  it shares at least two words that occur in at most two promoted facts. A
  prompt over 1,500 characters counts nothing. Row `seq` 0 counts every
  counted prompt, so it records which days had prompts. A counting failure
  never stops the hook.
- The counting window is the last 30 days that had a counted prompt, not 30
  calendar days. With calendar days, counting that stopped for a holiday left
  every fact at 0 uses, and `--apply` archived 5 of 6 facts in a bounded
  search.
- The doc budget is 7,000 characters: the 10,000-character hook cap, less
  1,500 for the archive section and 1,500 for the filing text and a
  repository section. On 2026-12-08 the filing text was 397 characters and the
  largest repository section 665.
- `naru compact` ranks the general facts filed before the window: fewest
  counted prompts first, then longest first, so the doc fits after the fewest
  archives. It plans the shortest prefix that brings the doc under the budget.
  - Without a flag it prints the plan and changes nothing. On a terminal it
    asks about each fact, archive or keep, until the doc fits.
  - `--apply` archives only planned facts with no counted prompt. It refuses
    until the window holds 30 days, and writes one `compact` line to the
    metrics file with the archived sequence numbers.
  - It archives and never rejects, so `naru search` and the prompt hook can
    still bring a fact back as a lead. Promotion works only from pending
    (ADR 0005, ADR 0020), so a person restores a fact by filing it again with
    `naru claim` and promoting it.
- `promote` and `inbox` print one line when the doc is over the budget.
- Nothing merges facts. A group of related facts that is too large for one
  400-byte claim belongs in a skill that a harness loads on demand.

## Why

The hook cap turns size into a measured limit, so the budget needs no
judgment call. Counting at the hook works for every harness that sends a
prompt, and stores no prompt text. Archive is the cheap error: the fact stays
searchable and returns as a dated lead when a prompt matches it. Limiting
`--apply` to unused facts follows the cost asymmetry. On a copy of the store
with replayed counts, the plan for the full budget reached facts used 13
times. `--apply` archived the 10 facts with no use and took the doc from
22,802 to 20,794 characters.

## Limits

- A match is a proxy. A tool quirk can help in a session whose prompt never
  names it, so tool quirks are undercounted.
- The age test uses the time the claim was filed, not the time it was
  promoted, which can be later.
- An archive has no undo. Filing the fact again is the restore path, because
  an archived claim's cited trace can already be pruned (ADR 0005).
- On 2026-12-08 the doc cannot reach the budget by archiving unused facts.
  The rest needs a person: `naru compact` on a terminal, moving large groups
  to skills, and dropping facts that a claim with a narrower scope replaces.
- The thresholds come from one person's 30 days of prompts. Measure again
  with `naru compact` dry runs before changing them.
