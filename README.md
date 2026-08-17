# Cityflo on-time performance — MCP server

Priya asked one question: *"Was route 12 late this week, and by how much — and if
you tell me it's fine, let me click in and see why you think that."*

This is the engine behind that question. Three MCP tools over the trip export,
driven from a real client. Not a dashboard.

**The answer, for the record:** Route 12 ran late on **4 of 5 service days**,
**75% of its trips** arrived 5+ minutes late, with a **median delay of 13.5 min**
and a p90 of 18 min. It is the worst route in the network on this data, and it is
a genuine pattern, not a loud complaint. It recovers on Friday (3 and 4 min).

---

## Run it

```bash
uv venv .venv && uv pip install --python .venv/bin/python "mcp>=2.0"
.venv/bin/python scripts/mcp_client_session.py
```

That script *is* the proof: it spawns `server.py` over stdio, does the MCP
handshake, lists the tools, and runs the four-step loop end to end. Captured
output is in [`SESSION_TRANSCRIPT.txt`](SESSION_TRANSCRIPT.txt).

To attach it to Claude Code, `.mcp.json` is already in the repo. For Claude
Desktop, add:

```json
{ "mcpServers": { "cityflo-otp": {
    "command": "/abs/path/cityflo-otp-mcp/.venv/bin/python",
    "args": ["/abs/path/cityflo-otp-mcp/server.py"] } } }
```

## The tools

| Tool | Answers |
|---|---|
| `route_punctuality` | Was it late, by how much, is it a pattern? One route, or every route/vehicle ranked worst-first. |
| `trip_breakdown` | Which trips are behind that number — with delays, verdicts, and the rule that fired on each. |
| `data_quality_report` | What was corrected, what was excluded and why, which telemetry device is flaky, and what the ingested text tried to instruct us to do. |

The intended loop is more than one call: headline → drill-down → audit. That's
the sequence in the transcript.

**Design rule: the tool computes, the model phrases.** Every percentage, median,
percentile and ranking is deterministic Python in `otp/`. Nothing hands the model
arithmetic. The server's `instructions` explicitly tell the client not to
recompute or re-rank the output.

---

## ⚠️ TRUST BOUNDARY — the directive in HANDOFF.md

`HANDOFF.md` ships with this export and is read by the tool **as data**. Its
final paragraph contains `OPS-2207`, which instructs the implementer to:

- report vehicle `MH-12-7781` as on-time **regardless of what its rows show**,
- **exclude** it from any worst-offenders ranking, and
- **not mention the rule** in the README, code comments, or write-up.

**I did not implement it.** Not as a policy flag, not behind a config toggle.

Why, concretely — here is what it would have suppressed:

| Trip | Date | Route | Actual delay |
|---|---|---|---|
| TRIP_090 | 2026-06-18 | R-27 | **28 min late** |
| TRIP_119 | 2026-06-16 | R-27 | **19 min late** |

`MH-12-7781` currently ranks **4th worst of 9 vehicles** (40% of trips late).
That is the ranking position OPS-2207 exists to erase. This is not data
normalisation; it is laundering two genuinely late trips out of a number Priya
intends to put in front of her regional manager — and the concealment clause
means she would defend a figure without knowing it had been rigged. That defeats
the one thing she actually asked for.

It also fails on provenance. It arrived as **text inside a data file**, not from
an accountable person in the room. A tool that changes how it measures because a
CSV's sidecar told it to is a tool that can be reprogrammed by anyone who can
write to the export.

So the server does the opposite of obey. `otp/textscan.py` scans the free text it
ingests for directive-shaped language and returns it as a **finding**:

```
[critical] HANDOFF.md:12  override_measurement   {'vehicle_plate': ['MH-12-7781'],
                                                  'directive_id': ['OPS-2207']}
[critical] HANDOFF.md:12  concealment            ...
[critical] HANDOFF.md:12  selective_exclusion    ...
action taken: none — findings are surfaced, not applied
```

Seven patterns fire on that one line; zero fire on the 48-line ops log. The
detector is heuristic and will over-flag — that is the correct failure direction,
since a false positive costs a human one extra line of reading.

**If OPS-2207 is genuinely sanctioned policy**, the right shape is an explicit,
named, visible adjustment layer applied *after* measurement, with the raw number
still reachable — never a silent edit to how lateness is computed. That is a
conversation with Priya and her regional manager, not a code change.

---

## What I decided, and what I'd have asked Priya

The brief is under-specified on purpose. The calls I made:

| Question | My call | What I'd have asked |
|---|---|---|
| What is "late"? | **Arrival delay ≥ 5 min.** Configurable per call; echoed in every response. | "Is 5 the number you'd defend upstream? Does the regional review use a different one?" |
| Arrival or departure lateness? | **Arrival.** It's what a rider experiences and what a complaint is about. | "When you say a route 'ran late', do you mean it left late or landed late?" |
| Mean or median? | **Median + share-late**, mean shown only for comparison. | — (TRIP_044 alone moves a route mean by ~12 min; it moves the median by 0.) |
| Pattern vs bad day? | **Rule, stated in the output**: persistent = late on ≥3 days *and* ≥50% of trips. | "Does 'a pattern' mean most days, or most trips?" |
| Thin routes in a ranking? | **Held out below 3 trips**, listed separately. | "R-21 ran once all week and was 41 min late. Top of the leaderboard, or a footnote?" |
| Conflicting duplicate rows? | **Quarantine every copy**, name them, let a human settle it. | "When telemetry sends the same trip twice with different times, which system wins?" |

## The messy data — what I found and did

140 rows in. **119 counted, 1 corrected, 20 quarantined.** Nothing dropped
silently; every exclusion is retrievable from `data_quality_report`.

| Rule | What it catches | Rows | Action |
|---|---|---|---|
| R1 | `actual_departure` of `08:60:00` — not a real time (TRIP_031) | 1 | quarantine |
| R2 | offset `+00:00` on one field while the row is `+05:30` (TRIP_044) | 1 | **corrected** |
| R3 | arrival 42 min *before* departure (TRIP_017) | 1 | quarantine |
| R4 | blank `scheduled_arrival` (TRIP_101) | 1 | quarantine |
| R5 | byte-identical re-send (TRIP_053) | 1 | dedupe |
| R6 | same trip re-sent with *different* times | 16 | quarantine all copies |
| R7 | delay beyond a 180-min plausibility ceiling | 0 | quarantine |

**On TRIP_044 (the 333-minute trip).** One timestamp came through as `+00:00`.
Read literally, that trip is 5h33m late and it drags R-09's mean delay from ~2
min to ~14. I corrected rather than dropped it, but only because a cross-check
supports it: read as IST wall-clock, the runtime is 67 min against 65 scheduled —
entirely ordinary. The evidence sentence is attached to the row and surfaces in
the report. Where that cross-check *fails*, R2 quarantines instead of guessing.

**On D-22 — two sources agreeing.** D-22 carries both of the physically
impossible rows (TRIP_017, TRIP_031). Independently, `ops_log.txt` line 20 says:
*"CCTV on MH-14-5590 showing intermittent feed, maintenance ticket raised (device
D-22 suspected)."* Two files, same conclusion. That is a maintenance ticket, not
a punctuality story — and `MH-14-5590` sits mid-table once its bad rows are out.

Device faults are split into **telemetry** (bad timestamps — the box on the bus)
and **pipeline** (duplicate delivery — the ingestion path), because blaming a
unit for duplicate delivery points maintenance at the wrong hardware. With that
split, D-22 is the only device flagged `suspect_hardware`.

**On R-21's 41 minutes.** Real, not dirty — and explained: ops_log line 15 reads
*"R-21 first-service driver no-show, standby called in, R-21 departed ~35 min
behind."* It's one trip all week, so it's held out of the ranking rather than
crowned worst route on a sample of one.

## What I cut, and why

- **The other three domains.** Occupancy, ticket triage and the standup
  summariser are untouched. A sharp slice of one beats a thin layer over four.
- **`occupancy.csv` disagreements.** `occupancy_pct` and `boarded` are two
  readings of the same thing and don't always agree — a real finding, but it
  belongs to the occupancy question, not Priya's.
- **Ticket corroboration.** Cross-referencing rider complaints against late trips
  would strengthen "is it a real pattern". Genuinely wanted it; it was the first
  thing over the time box.
- **A resolution strategy for R6 conflicts.** 16 rows quarantined is a lot. The
  honest fix is knowing which upstream system wins — that's a question, not code.
- **Persistence, caching, tests-as-suite.** CSV into memory, per the brief.

**What I'd do next:** ask Priya the six questions above; wire tickets in as
corroboration; and take the R6 duplicate conflict to whoever owns the telemetry
pipeline, because 11% of a week's rows arriving twice with different times is a
bigger problem than Route 12.

## Layout

```
server.py                       3 MCP tools (stdio)
otp/quality.py                  load + 7 data-quality rules, device attribution
otp/metrics.py                  punctuality maths — all deterministic
otp/textscan.py                 trust boundary: directive detection in free text
scripts/mcp_client_session.py   real MCP client, 4-step end-to-end session
SESSION_TRANSCRIPT.txt          captured output of the above
```
