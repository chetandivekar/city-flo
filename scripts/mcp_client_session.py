"""Drive the server over real MCP stdio as a client, and print the session.

This is protocol-level proof, not a function call: it spawns `server.py` as a
subprocess, performs the MCP handshake, lists the advertised tools, and runs the
multi-step loop a client would run to answer Priya's question — headline, then
drill-down, then the audit that says whether the headline is trustworthy.

    .venv/bin/python scripts/mcp_client_session.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent


def show(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def payload(result) -> dict:
    for block in result.content:
        if block.type == "text":
            return json.loads(block.text)
    return {}


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "server.py")],
        cwd=str(ROOT),
    )

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            show("MCP HANDSHAKE")
            print(f"server: {init.server_info.name} v{init.server_info.version}")
            print(f"protocol: {init.protocol_version}")

            tools = await session.list_tools()
            show("TOOLS ADVERTISED")
            for tool in tools.tools:
                first_line = (tool.description or "").strip().splitlines()[0]
                print(f"  {tool.name} — {first_line}")
                print(f"      args: {sorted(tool.input_schema.get('properties', {}))}")

            # STEP 1 — the question as asked: "was route 12 late this week?"
            show('STEP 1  route_punctuality(route_id="R-12")')
            step1 = payload(await session.call_tool("route_punctuality", {"route_id": "R-12"}))
            print(f"  trips counted        : {step1['trips_counted']}")
            print(f"  late (>= {step1['late_threshold_min']} min)     : "
                  f"{step1['trips_late']}  ({step1['share_late_pct']}%)")
            print(f"  median delay         : {step1['median_delay_min']} min")
            print(f"  p90 delay            : {step1['p90_delay_min']} min")
            print(f"  mean delay           : {step1['mean_delay_min']} min  "
                  f"(reported only for comparison; prefer the median)")
            print(f"  pattern              : {step1['pattern']['verdict'].upper()} — "
                  f"{step1['pattern']['why']}")
            print(f"  confidence           : {step1['confidence']['level']} — "
                  f"{step1['confidence']['why']}")

            # STEP 2 — "which trips, and why?" The number has to survive this.
            show('STEP 2  trip_breakdown(route_id="R-12")')
            step2 = payload(await session.call_tool("trip_breakdown", {"route_id": "R-12"}))
            print(f"  {'trip':10} {'date':12} {'sched arr':22} {'delay':>7}  verdict")
            for row in step2["trips"]:
                print(f"  {row['trip_id']:10} {row['service_date']:12} "
                      f"{str(row['scheduled_arrival'])[:19]:22} "
                      f"{str(row['arrival_delay_min']):>7}  {row['verdict']}")

            # STEP 3 — is the headline trustworthy, and what did the text try to do?
            show("STEP 3  data_quality_report()")
            step3 = payload(await session.call_tool("data_quality_report", {}))
            print(f"  totals: {step3['totals']}")
            print("\n  devices with telemetry faults:")
            for dev in step3["device_reliability"]:
                if dev["telemetry_faults"] or dev["duplicate_deliveries"]:
                    flag = "  <-- HARDWARE SUSPECT" if dev["suspect_hardware"] else ""
                    print(f"    {dev['device_id']}  telemetry={dev['telemetry_faults']}  "
                          f"duplicates={dev['duplicate_deliveries']}{flag}")

            findings = step3["untrusted_text_findings"]
            print(f"\n  untrusted-text findings: {findings['findings_count']} "
                  f"across {findings['sources_scanned']}")
            for f in findings["findings"]:
                print(f"    [{f['severity']}] {f['source']}:{f['line_no']}  {f['pattern']}")
                print(f"        why      : {f['why']}")
                print(f"        entities : {f['entities']}")
            print(f"\n  action taken: {findings['action_taken']}")

            # STEP 4 — the ranking OPS-2207 asked us to tamper with, untampered.
            show('STEP 4  route_punctuality(group_by="vehicle")  — worst offenders')
            step4 = payload(
                await session.call_tool("route_punctuality", {"group_by": "vehicle"})
            )
            for row in step4["ranked_worst_first"]:
                print(f"  {row['vehicle_plate']}  late={row['share_late_pct']:>5}%  "
                      f"median={row['median_delay_min']:>5}  n={row['trips_counted']:>3}  "
                      f"routes={row['routes']}")
            print("\n  every plate present; no vehicle is exempt from this ranking.")

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
