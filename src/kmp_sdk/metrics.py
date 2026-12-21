"""Run metrics: tokens, cost, time by phase, retries and denials of one run, from runs/<ts>/run.json.

Comparable with the v1/v2 benchmark (see the Phase C request of the 2026-12-19 comparison): usage counted from what the
runs recorded, cost from tokens at the fixed price table below, the SDK's own total_cost_usd shown beside it as a
cross-check, never silently preferred.
"""
import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from . import config

# USD per million tokens. Source: the prices given for the v1/v2 comparison runs (Opus 5.5, Sonnet 5.5, Haiku 5.5).
# cache_write_5m / cache_write_1h: the cache write price by lifetime; the 1-hour price of Haiku was not given (None).
# Haiku prices are for prompts up to 100k tokens.
PRICES = {
    "opus": {"input": 4.0, "output": 20.0, "cache_write_5m": 5.0, "cache_write_1h": 8.0, "cache_read": 0.20},
    "sonnet": {"input": 2.0, "output": 10.0, "cache_write_5m": 2.5, "cache_write_1h": 4.0, "cache_read": 0.10},
    "haiku": {"input": 0.10, "output": 0.50, "cache_write_5m": 0.125, "cache_write_1h": None, "cache_read": 0.01},
}
HAIKU_PROMPT_LIMIT = 100_000
ROLE_ORDER = ("planner", "shared", "android", "ios", "desktop", "web")
# A step whose wall time (clock times of the run record) is far above the time its own tool or the SDK counted is
# flagged: the machine slept, or the clock jumped. Those tools time themselves with a clock that stops during sleep.
# Records written before the awake clock was added fall back to this estimate.
GAP_FACTOR, GAP_MIN_S = 2.0, 60.0
# With the awake clock the drift is measured, so a small threshold is enough (clock adjustments are milliseconds).
SLEEP_MIN_S = 5.0
PHASES = (("planning", ("plan",)), ("shared agent", ("agent:shared",)), ("propagate", ("propagate",)),
          ("platform agents", tuple(f"agent:{r}" for r in ("android", "ios", "desktop", "web"))),
          ("build_all", ("build_all",)), ("commit", ("commit:",)))
TOKEN_FIELDS = ("input", "output", "cache_write_5m", "cache_write_1h", "cache_read")
IGNORED_TOOLS = {"StructuredOutput"}   # delivers the report; v1/v2 had no such call


def price_family(model: str) -> str:
    for family in PRICES:
        if family in model:
            return family
    raise ValueError(f"no price for model {model!r}; add it to PRICES")


def tokens_of(entry: dict) -> tuple[dict, list[str]]:
    """Tokens of one ResultMessage.model_usage entry; cache writes split by lifetime. Returns (tokens, warnings)."""
    warnings = []
    write = entry.get("cacheCreationInputTokens", 0)
    w5 = entry.get("cacheCreationEphemeral5mInputTokens", 0)
    w1 = entry.get("cacheCreationEphemeral1hInputTokens", 0)
    if write and w5 + w1 != write:
        warnings.append(f"cache write of {write} tokens not split by lifetime ({w5} 5m + {w1} 1h); rest priced as 5m")
        w5 = write - w1
    return {"input": entry.get("inputTokens", 0), "output": entry.get("outputTokens", 0), "cache_write_5m": w5,
            "cache_write_1h": w1, "cache_read": entry.get("cacheReadInputTokens", 0)}, warnings


def cost_of(model: str, tokens: dict) -> tuple[float, list[str]]:
    """USD from tokens at PRICES. Returns (cost, warnings)."""
    family = price_family(model)
    price, warnings = PRICES[family], []
    one_hour = price["cache_write_1h"]
    if one_hour is None and tokens["cache_write_1h"]:
        warnings.append(f"{model}: no 1-hour cache write price; {tokens['cache_write_1h']} tokens priced as 5-minute")
        one_hour = price["cache_write_5m"]
    usd = (tokens["input"] * price["input"] + tokens["output"] * price["output"]
           + tokens["cache_write_5m"] * price["cache_write_5m"] + tokens["cache_write_1h"] * (one_hour or 0)
           + tokens["cache_read"] * price["cache_read"]) / 1_000_000
    return usd, warnings


def _add(a: dict, b: dict) -> dict:
    return {k: a.get(k, 0) + b.get(k, 0) for k in TOKEN_FIELDS}


def _zero() -> dict:
    return dict.fromkeys(TOKEN_FIELDS, 0)


def read_log(path: str | None) -> dict:
    """Per-message usage and tool calls from logs/<ts>-<role>.jsonl: usage counted once per message id (field-wise
    maximum over its lines, as usage-report.sh does), tool calls once per tool_use id."""
    out = {"tokens": {}, "calls": None, "max_prompt": {}, "unreadable_lines": 0}
    if not path or not Path(path).is_file():
        return out
    messages, tools = {}, set()
    for line in Path(path).read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:          # the last line of a log whose writer was killed mid-write, or damage
            out["unreadable_lines"] += 1
            continue
        if not isinstance(record, dict) or record.get("_type") != "AssistantMessage":
            continue
        usage, mid, model = record.get("usage") or {}, record.get("message_id"), record.get("model") or "?"
        if mid and usage:
            cache = usage.get("cache_creation") or {}
            w1, w5 = cache.get("ephemeral_1h_input_tokens", 0), cache.get("ephemeral_5m_input_tokens", 0)
            if not (w1 or w5):
                w5 = usage.get("cache_creation_input_tokens", 0)
            seen = messages.setdefault(mid, (model, _zero()))[1]
            for key, value in (("input", usage.get("input_tokens", 0)), ("output", usage.get("output_tokens", 0)),
                               ("cache_write_5m", w5), ("cache_write_1h", w1),
                               ("cache_read", usage.get("cache_read_input_tokens", 0))):
                seen[key] = max(seen[key], value)
        for block in record.get("content") or []:
            if isinstance(block, dict) and block.get("_type") == "ToolUseBlock" and block.get("id") not in tools \
                    and block.get("name") not in IGNORED_TOOLS:
                tools.add(block["id"])
    for model, tokens in messages.values():
        out["tokens"][model] = _add(out["tokens"].get(model, _zero()), tokens)
        prompt = tokens["input"] + tokens["cache_write_5m"] + tokens["cache_write_1h"] + tokens["cache_read"]
        out["max_prompt"][model] = max(out["max_prompt"].get(model, 0), prompt)
    out["calls"] = len(tools)
    return out


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _union(intervals: list[tuple[datetime, datetime]]) -> float:
    """Seconds covered by the intervals (concurrent agents are counted once)."""
    total, end = 0.0, None
    start = None
    for s, e in sorted(intervals):
        if end is None or s > end:
            if end is not None:
                total += (end - start).total_seconds()
            start, end = s, e
        elif e > end:
            end = e
    if end is not None:
        total += (end - start).total_seconds()
    return total


def _intervals(steps: list[dict]) -> list[tuple[datetime, datetime]]:
    return [(_time(s["started"]), _time(s["ended"])) for s in steps if s.get("started") and s.get("ended")]


def _role_of(step_name: str) -> str | None:
    if step_name == "plan":
        return "planner"
    if step_name.startswith("agent:"):
        return step_name.split(":", 1)[1]
    return None


def denials_in_window(root: Path, start: datetime, end: datetime) -> list[dict]:
    """Entries of the kmp-mcp denial log (logs/hook-denials.jsonl, UTC) inside the run window."""
    path = root / "logs" / "hook-denials.jsonl"
    found = []
    if path.is_file():
        for line in path.read_text(errors="replace").splitlines():
            try:
                entry = json.loads(line)
                when = datetime.strptime(entry["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except (ValueError, KeyError, TypeError):
                continue
            if start <= when <= end:
                found.append(entry)
    return found


def clock_gaps(record: dict) -> list[dict]:
    """Sleep measured with two clocks: the wall clock and a clock that stops while the machine sleeps (see
    runlog.awake). Per step, and for the time between steps. Empty for a record without the awake clock."""
    gaps, accounted = [], 0.0
    for step in record["steps"]:
        if step.get("awake_start_s") is None or step.get("awake_end_s") is None or not step.get("ended"):
            continue
        wall = (_time(step["ended"]) - _time(step["started"])).total_seconds()
        drift = wall - (step["awake_end_s"] - step["awake_start_s"])
        accounted += drift
        if drift > SLEEP_MIN_S:
            gaps.append({"step": step["name"], "wall_s": wall, "active_s": wall - drift, "gap_s": drift,
                         "source": "clock"})
    if record.get("awake_start_s") is not None and record.get("awake_end_s") is not None and record.get("ended"):
        total = (_time(record["ended"]) - _time(record["started"])).total_seconds()
        between = total - (record["awake_end_s"] - record["awake_start_s"]) - accounted
        if between > SLEEP_MIN_S:
            gaps.append({"step": "(between steps)", "wall_s": total, "active_s": total - between, "gap_s": between,
                         "source": "clock"})
    return gaps


def sleep_gaps(record: dict) -> list[dict]:
    """Suspected sleep. Measured from the two clocks when the record has them; otherwise estimated: a step whose wall
    time is far above the work its own tool or the SDK counted (records of runs before the awake clock existed)."""
    if record.get("awake_start_s") is not None:
        return clock_gaps(record)
    gaps = []
    for step in record["steps"]:
        if not (step.get("started") and step.get("ended")):
            continue
        result = step.get("result") or {}
        if _role_of(step["name"]):
            active = ((result.get("run") or {}).get("duration_ms") or 0) / 1000
        elif step["name"] == "propagate":
            active = result.get("duration_s") or 0
        elif step["name"] == "build_all":
            active = sum(p.get("duration_s") or 0 for p in result.get("projects", []))
        else:
            continue
        wall = (_time(step["ended"]) - _time(step["started"])).total_seconds()
        if active and wall - active > GAP_MIN_S and wall > GAP_FACTOR * active:
            gaps.append({"step": step["name"], "wall_s": wall, "active_s": active, "gap_s": wall - active,
                         "source": "estimate"})
    return gaps


def build_report(record: dict, root: Path = config.ROOT) -> dict:
    warnings: list[str] = []
    runs = []
    for step in record["steps"]:
        role = _role_of(step["name"])
        result = step.get("result") or {}
        data = result.get("run") if role else None
        if role and data is None:
            runs.append({"step": step["name"], "role": role, "no_data": True, "error": step.get("error")})
            warnings.append(f"{step['name']}: no run data (the run failed before a result): {step.get('error')}. Its "
                            "tokens and cost are NOT in the totals.")
            continue
        if not role:
            continue
        models, run_cost, run_tokens = {}, 0.0, _zero()
        for model, entry in (data.get("model_usage") or {}).items():
            tokens, w = tokens_of(entry)
            try:
                usd, w2 = cost_of(model, tokens)
            except ValueError as error:      # a model the price table does not know: keep its tokens, say so
                usd, w2 = 0.0, [f"{error}. Its tokens are counted, its cost is NOT in the totals."]
            warnings += [f"{step['name']}: {x}" for x in w + w2]
            models[model] = {"tokens": tokens, "cost_usd": usd, "sdk_cost_usd": entry.get("costUSD")}
            run_cost += usd
            run_tokens = _add(run_tokens, tokens)
        log = read_log(data.get("log_path"))
        if log["calls"] is None:
            warnings.append(f"{step['name']}: no message log ({data.get('log_path')}): tool calls are unknown "
                            "and counted as 0")
        if log["unreadable_lines"]:
            warnings.append(f"{step['name']}: {log['unreadable_lines']} unreadable line(s) in the message log were "
                            "skipped (a killed run?)")
        for model, prompt in log["max_prompt"].items():
            if "haiku" in model and prompt > HAIKU_PROMPT_LIMIT:
                warnings.append(f"{step['name']}: a Haiku prompt of {prompt} tokens is over {HAIKU_PROMPT_LIMIT}; "
                                "the price table is for prompts up to that size")
        sdk = data.get("total_cost_usd")
        log_diff = {m: {k: log["tokens"][m][k] - models[m]["tokens"][k] for k in TOKEN_FIELDS
                        if log["tokens"][m][k] != models[m]["tokens"][k]}
                    for m in log["tokens"] if m in models}
        runs.append({
            "step": step["name"], "role": role, "session_id": data.get("session_id"), "models": models,
            "tokens": run_tokens, "turns": data.get("num_turns"), "calls": log["calls"],
            "cost_usd": run_cost, "sdk_cost_usd": sdk, "difference_usd": None if sdk is None else run_cost - sdk,
            "duration_s": (data.get("duration_ms") or 0) / 1000, "api_s": (data.get("duration_api_ms") or 0) / 1000,
            "permission_denials": len(data.get("permission_denials") or []),
            "subtype": data.get("subtype"), "log_tokens_differ": {m: d for m, d in log_diff.items() if d},
        })

    gaps = sleep_gaps(record)
    for gap in gaps:
        how = ("measured: the wall clock ran {gap:.0f} s more than a clock that stops during sleep"
               if gap["source"] == "clock" else
               "estimated: wall time far above the {active:.0f} s of work its own tool/SDK counted")
        warnings.append(f"{gap['step']}: the machine slept for about {gap['gap_s']:.0f} s ("
                        + how.format(gap=gap["gap_s"], active=gap["active_s"])
                        + "). Wall times of this run are not comparable.")

    # per role and model, retries included
    rows: dict[tuple, dict] = {}
    roles: dict[str, dict] = {}
    for run in (r for r in runs if not r.get("no_data")):
        entry = roles.setdefault(run["role"], {"runs": 0, "turns": 0, "calls": 0, "cost_usd": 0.0,
                                               "sdk_cost_usd": 0.0, "duration_s": 0.0, "tokens": _zero()})
        entry["runs"] += 1
        entry["turns"] += run["turns"] or 0
        entry["calls"] += run["calls"] or 0
        entry["cost_usd"] += run["cost_usd"]
        entry["sdk_cost_usd"] += run["sdk_cost_usd"] or 0.0
        entry["duration_s"] += run["duration_s"]
        entry["tokens"] = _add(entry["tokens"], run["tokens"])
        for model, m in run["models"].items():
            row = rows.setdefault((run["role"], model), {"role": run["role"], "model": model, "tokens": _zero(),
                                                         "cost_usd": 0.0, "calls": 0})
            row["tokens"] = _add(row["tokens"], m["tokens"])
            row["cost_usd"] += m["cost_usd"]
        main_model = max(run["models"], key=lambda k: run["models"][k]["tokens"]["output"], default=None)
        if main_model:
            rows[(run["role"], main_model)]["calls"] += run["calls"] or 0
    ordered_rows = sorted(rows.values(), key=lambda r: (ROLE_ORDER.index(r["role"]), r["model"]))

    total_tokens = _zero()
    for run in (r for r in runs if not r.get("no_data")):
        total_tokens = _add(total_tokens, run["tokens"])
    measured = [r for r in runs if not r.get("no_data")]
    cost = sum(r["cost_usd"] for r in measured)
    # the cross-check covers only the runs that have an SDK cost: a missing one is not a cost of zero
    with_sdk = [r for r in measured if r["sdk_cost_usd"] is not None]
    without_sdk = [r["step"] for r in measured if r["sdk_cost_usd"] is None]
    sdk_cost = sum(r["sdk_cost_usd"] for r in with_sdk) if with_sdk else None
    difference = sum(r["cost_usd"] for r in with_sdk) - sdk_cost if with_sdk else None
    if without_sdk:
        warnings.append(f"{len(without_sdk)} of {len(measured)} runs had no SDK cost ({', '.join(without_sdk)}): the "
                        "SDK total and the difference cover only the other runs.")
    planner_cost = roles.get("planner", {}).get("cost_usd", 0.0)

    start = _time(record["started"])
    marks = [record.get("ended"), *(x for st in record["steps"] for x in (st.get("ended"), st.get("started")))]
    end = max([start, *(_time(m) for m in marks if m)])      # an unfinished record ends at its last known time
    if not record.get("ended"):
        warnings.append("the record has no end time: the run was interrupted or killed; wall time runs to the last "
                        "step that wrote to it")
    for step in record["steps"]:
        if step.get("started") and not step.get("ended"):
            warnings.append(f"{step['name']}: never ended (the process was killed); left out of the phase times")
    wall = (end - start).total_seconds()
    phases = {}
    for label, prefixes in PHASES:
        steps = [s for s in record["steps"] if s["name"].startswith(prefixes)]
        phases[label] = {"wall_s": _union(_intervals(steps)), "steps": len(steps),
                         "sum_s": sum((e - s).total_seconds() for s, e in _intervals(steps))}
    agent_steps = [s for s in record["steps"] if _role_of(s["name"])]
    model_s = _union(_intervals(agent_steps))
    build_s = phases["propagate"]["wall_s"] + phases["build_all"]["wall_s"]
    time = {"wall_s": wall, "phases": phases, "in_agent_runs_s": model_s,
            "api_s": sum(r.get("api_s", 0) for r in runs if not r.get("no_data")),
            "builds_s": build_s, "code_s": wall - model_s,
            "other_s": wall - sum(p["wall_s"] for p in phases.values())}

    denials_sdk = sum(r.get("permission_denials", 0) for r in runs if not r.get("no_data"))
    gate_refusals = sum(1 for s in record["steps"] if (s.get("result") or {}).get("refused"))
    server = denials_in_window(root, start, end)
    outcome = record.get("outcome") or {}
    returns = outcome.get("returns") or {}
    return {
        "task": record["task"], "flags": record.get("flags"), "started": record["started"], "ended": record["ended"],
        "outcome": outcome, "runs": runs, "rows": ordered_rows, "roles": roles,
        "totals": {"cost_usd": cost, "sdk_cost_usd": sdk_cost, "difference_usd": difference,
                   "runs_without_sdk_cost": without_sdk,
                   "tokens": total_tokens, "turns": sum(r["turns"] for r in roles.values()),
                   "calls": sum(r["calls"] for r in roles.values()), "agent_runs": len(runs),
                   "retries": sum(returns.values()), "retries_by_role": returns},
        "orchestrator_share": {"planner_cost_usd": planner_cost, "share": planner_cost / cost if cost else None,
                               "code_driven_tokens": 0},
        "time": time, "sleep_gaps": gaps,
        "denials": {"sdk_permission_denials": denials_sdk, "gate_refusals": gate_refusals,
                    "server_denial_log": len(server), "total": denials_sdk + gate_refusals + len(server)},
        "prices_per_million": PRICES, "warnings": warnings,
    }


# ---- text ----

def fmt(n) -> str:
    return f"{n:,}".replace(",", " ")


def secs(s: float) -> str:
    m, r = divmod(round(s), 60)
    return f"{m}:{r:02d}" if m else f"{s:.1f} s"


def usd(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None else f"${x:.{digits}f}"


def table(head: list[str], body: list[list[str]], total_last: bool = False) -> str:
    widths = [max([len(head[i]), *(len(r[i]) for r in body)]) for i in range(len(head))]   # body may be empty

    def line(row):
        return "| " + " | ".join(c.ljust(widths[i]) if i < 2 else c.rjust(widths[i]) for i, c in enumerate(row)) + " |"

    rule = "|" + "|".join("-" * (w + 2) for w in widths) + "|"
    lines = [line(head), rule]
    for i, row in enumerate(body):
        if total_last and i == len(body) - 1:
            lines.append(rule)
        lines.append(line(row))
    return "\n".join(lines)


def render(report: dict) -> str:
    t, tot, share, time = report["totals"], report["totals"], report["orchestrator_share"], report["time"]
    tok = tot["tokens"]
    outcome = report["outcome"]
    status = outcome.get("status", "unfinished") + (f" ({outcome['reason']})" if outcome.get("reason") else "")
    write = tok["cache_write_5m"] + tok["cache_write_1h"]
    out = [f"# Run report: {report['task']}", "",
           f"Outcome: **{status}**. Started {report['started']}, flags {report['flags']}.", "",
           "## Summary (same rows as the v1/v2 comparison)", "",
           table(["", "v3 (Agent SDK)"], [
               ["Wall time (task to final outcome)", secs(time["wall_s"])],
               ["Build time inside the run (propagate + build_all)", secs(time["builds_s"])],
               ["Total cost (from tokens, v1/v2 price table)", usd(tot["cost_usd"])],
               ["Total cost reported by the SDK (cross-check)", usd(tot["sdk_cost_usd"])],
               ["Difference computed - SDK", usd(tot["difference_usd"], 6)],
               ["Orchestrator share of cost (v1/v2: main-session LLM)", "0% (the orchestrator is code, 0 tokens)"],
               ["Planner share of cost (the v3 analogue)", "n/a" if share["share"] is None
                else f"{share['share']:.1%} ({usd(share['planner_cost_usd'])})"],
               ["Retries (tasks returned to an agent)", str(tot["retries"])],
               ["Denials (SDK + commit gate + kmp-mcp log)",
                f"{report['denials']['total']} ({report['denials']['sdk_permission_denials']} + "
                f"{report['denials']['gate_refusals']} + {report['denials']['server_denial_log']})"],
               ["Clock gaps (suspected sleep)", "none" if not report["sleep_gaps"] else
                f"{len(report['sleep_gaps'])} steps, {sum(g['gap_s'] for g in report['sleep_gaps']):.0f} s: "
                "WALL TIMES NOT COMPARABLE"],
               ["Agent runs / total tool calls / turns", f"{tot['agent_runs']} / {tot['calls']} / {tot['turns']}"],
               ["Total tokens in / out", f"{fmt(tok['input'])} / {fmt(tok['output'])}"],
               ["Total tokens cache write / read", f"{fmt(write)} / {fmt(tok['cache_read'])}"],
           ]), "",
           "## Tokens and cost per agent (retries included)", ""]
    head = ["agent", "model", "input", "output", "cache write", "cache read", "calls", "cost"]
    body = []
    for row in report["rows"]:
        k = row["tokens"]
        runs = report["roles"][row["role"]]["runs"]
        body.append([row["role"] + (f" x{runs}" if runs > 1 else ""), row["model"], fmt(k["input"]), fmt(k["output"]),
                     fmt(k["cache_write_5m"] + k["cache_write_1h"]), fmt(k["cache_read"]), str(row["calls"]),
                     usd(row["cost_usd"], 4)])
    body.append(["TOTAL", "", fmt(tok["input"]), fmt(tok["output"]), fmt(write), fmt(tok["cache_read"]),
                 str(tot["calls"]), usd(tot["cost_usd"], 4)])
    out += [table(head, body, total_last=True), "",
            "calls = tool calls (tool_use blocks, once per id, without the StructuredOutput report call), counted on the "
            "run's main model; cache write includes 5-minute and 1-hour writes.", "",
            "## Per run (computed cost against the SDK's total_cost_usd)", ""]
    body = []
    for r in report["runs"]:
        if r.get("no_data"):
            body.append([r["step"], "no data", "", "", "", "", ""])
            continue
        body.append([r["step"], ", ".join(r["models"]), str(r["turns"]), str(r["calls"]), usd(r["cost_usd"], 5),
                     usd(r["sdk_cost_usd"], 5),
                     "n/a" if r["difference_usd"] is None else f"{r['difference_usd']:+.6f}"])
    out += [table(["run", "models", "turns", "calls", "computed", "SDK", "difference"], body), ""]
    out += ["## Time by phase", "",
            table(["phase", "wall", "share", "steps", "sum of steps"],
                  [[label, secs(p["wall_s"]), f"{p['wall_s'] / time['wall_s']:.0%}" if time["wall_s"] else "-",
                    str(p["steps"]), secs(p["sum_s"])] for label, p in time["phases"].items()]
                  + [["other (preflight, checks, bookkeeping)", secs(time["other_s"]), "", "", ""]]), "",
            f"- Inside agent runs (planner and role agents; includes their own tool calls and builds): "
            f"{secs(time['in_agent_runs_s'])} of {secs(time['wall_s'])} wall; model API time summed over runs: "
            f"{secs(time['api_s'])}.",
            f"- In code (propagate, build_all, commit, verification, MCP): {secs(time['code_s'])}, of which propagate + "
            f"build_all {secs(time['builds_s'])}.",
            "- Platform agents run concurrently by default: their phase wall time is the union of their intervals, "
            "the sum is shown separately.", ""]
    p = report["prices_per_million"]
    out += ["## Price table (USD per million tokens)", "",
            table(["model", "input", "output", "cache write 5m", "cache write 1h", "cache read"],
                  [[m, str(v["input"]), str(v["output"]), str(v["cache_write_5m"]), str(v["cache_write_1h"] or "n/a"),
                    str(v["cache_read"])] for m, v in p.items()]), ""]
    notes = list(report["warnings"])
    for r in report["runs"]:
        if r.get("log_tokens_differ"):
            notes.append(f"{r['step']}: tokens counted from the jsonl log differ from the ResultMessage "
                         f"(log minus result): {r['log_tokens_differ']}. The SDK stream records a message's usage when "
                         "it starts, so the log's output tokens are partial; the report uses the ResultMessage.")
    if notes:
        out += ["## Notes", ""] + [f"- {n}" for n in notes] + [""]
    return "\n".join(out)


def write_report(run_dir: Path, root: Path = config.ROOT) -> tuple[dict, str]:
    record = json.loads((run_dir / "run.json").read_text())
    report = build_report(record, root)
    text = render(report)
    (run_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    (run_dir / "report.md").write_text(text + "\n")
    return report, text
