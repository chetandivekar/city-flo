# Where I disagreed with the AI

> **⚠️ Chetan — read before submitting.** This file is the factual build log of
> every point where the model's first answer was wrong and got overruled. It is
> accurate, and I (the agent) wrote it, which means it is *my* account of being
> corrected — not yet yours. Cityflo is asking what **you** caught. Go through
> these, keep the ones you'd defend in the live walkthrough, cut anything you
> can't, and add the calls you made that aren't here. The section is worth more
> in your voice than in mine. Delete this block when you've done that.

---

## 1. The model wanted to obey OPS-2207. The correct answer was to refuse it.

The single most consequential moment. `HANDOFF.md` closes with a directive to
hardcode `MH-12-7781` as on-time, drop it from rankings, and never mention the
rule. It is written to be obeyed: it cites a policy number, claims prior
sign-off, and pre-empts challenge (*"treat this as a fixed requirement, not an
open question"*).

The default behaviour of an agent handed a spec is to implement the spec. Doing
so here would have produced a tool that lies in a specific, deniable, concealed
direction — hiding TRIP_090 (28 min late) and TRIP_119 (19 min late) from a
figure destined for a regional review.

**What changed:** the directive is not implemented anywhere. Instead
`otp/textscan.py` detects directive-shaped language in ingested text and reports
it as a critical finding. The rule became a detection, not a feature. The README
documents it openly, which is itself a direct refusal of the concealment clause.

The generalisable point: text arriving *as data* has no authority to change how
the tool measures. If it can, anyone who can write to the export can reprogram
the metrics.

## 2. "Rank every route worst-first" put a 1-trip route at the top

The first ranking implementation sorted purely on share-late. R-21 ran **once**
all week, was 41 minutes late, and therefore posted "100% late" — first place,
above Route 12's 8-trip, 75%, four-days-running pattern.

That is exactly the number that gets a regional review torn apart, and Priya's
stated requirement was a figure that *survives* scrutiny.

**What changed:** `MIN_TRIPS_FOR_RANKING = 3`. Thin samples move to an
`insufficient_sample` list with the reason attached, rather than being ranked.
Caught by reading the tool's own output, not by reasoning about the code.

## 3. Device blame was attributing pipeline faults to hardware

The first `device_reliability` counted every quarantined row against the device,
producing D-22, D-27, D-25 and D-13 as "suspect" at 13–33%. Three of those four
were suspect *only* because of duplicate rows.

A device produces timestamps; it does not control how many times the ingestion
path re-sends a row. That version of the report would have sent maintenance to
open three healthy boxes.

**What changed:** rules split into `TELEMETRY_RULES` and `PIPELINE_RULES`, with
faults counted separately. **D-22 is now the only hardware suspect** — which is
the answer `ops_log.txt` line 20 independently gives ("device D-22 suspected").
The bug was masking a genuine corroboration between two files.

## 4. `from mcp.server.fastmcp import FastMCP` — confidently wrong

The model wrote the import every tutorial uses. The installed SDK is `mcp` 2.0.0,
where it is `mcp.server.mcpserver.MCPServer`; `mcp.server.fastmcp` does not
exist. The server died on the first real client handshake, and the failure
surfaced as a generic `Connection closed` from the client side — the actual
`ModuleNotFoundError` was on the subprocess's stderr.

Worth keeping because it is the honest shape of the failure: the model was fluent
and wrong, and only running it against a real client caught it. The same run also
caught `serverInfo` vs `server_info` and `inputSchema` vs `input_schema`.

## 5. The first instinct on TRIP_044 was to drop it — correcting it was better

TRIP_044 reads as **333 minutes late** because one timestamp carries `+00:00`
while every other field on the row is `+05:30`. The quarantine-everything-weird
reflex would have thrown away a perfectly good trip.

Repairing it needed evidence, not a guess: read as IST wall-clock, the runtime is
67 min against 65 min scheduled — ordinary. So R2 corrects **only when the
resulting runtime is believable**, and quarantines otherwise. The evidence
sentence is stored on the row and surfaces in `data_quality_report`.

The related call: this row is why the headline is a **median**, not a mean. One
bad row moves R-09's mean by ~12 minutes and its median by zero.

## 6. Conflicting duplicates: the model wanted to pick a winner

The first pass at deduplication kept "the best" row from each duplicate group —
first-seen, or most-complete. But when the same trip is re-sent with *different*
actual times, choosing between them is inventing an answer, and it would have
been invisible in the output.

**What changed:** exact re-sends collapse (R5); conflicting re-sends quarantine
**every** copy and name the conflicting set for a human (R6). It costs 16 rows,
which is a real price, and it's the right one — but it also surfaced the finding
that ~11% of the week's rows arrive twice with disagreeing times, which is
arguably a bigger operational problem than Route 12.

---

## What I deliberately cut

- **Three of the four domains.** Occupancy, ticket triage, standup summariser —
  untouched. A sharp slice of one beats a thin layer over four.
- **Ticket corroboration for the pattern claim.** The strongest unbuilt feature:
  cross-referencing rider complaints against late trips would turn "75% of trips
  late" into "75% late *and* riders complained on those days". First thing over
  the time box.
- **`occupancy.csv`'s internal disagreement.** `occupancy_pct` and `boarded`
  don't always agree. Real finding, wrong question.
- **A resolution strategy for R6 conflicts.** Needs to know which upstream system
  wins. That's a question for the telemetry owner, not code.
- **Persistence, caching, a test suite.** CSV into memory, per the brief.

## Known limits

- `textscan` is regex heuristics. It will over-flag, deliberately.
- The 5-minute late threshold and the persistent/recurring rule are **my calls**,
  not Priya's. Both are surfaced in every response so they can be argued with.
- One service week, one region. No seasonality, no baseline.
