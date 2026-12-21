import json
from pathlib import Path

import pytest

from kmp_sdk import metrics

FIX = Path(__file__).parent / "fixtures"
TOKENS = {"input": 1000, "output": 2000, "cache_write_5m": 3000, "cache_write_1h": 4000, "cache_read": 10000}


def load(name):
    return json.loads((FIX / name).read_text())


# hand computed, per million: tokens x price
#   opus   : 1000*4 + 2000*20 + 3000*5 + 4000*8 + 10000*0.2   = 4000 + 40000 + 15000 + 32000 + 2000 = 93000
#   sonnet : 1000*2 + 2000*10 + 3000*2.5 + 4000*4 + 10000*0.1 = 2000 + 20000 + 7500 + 16000 + 1000   = 46500
#   haiku  : 1000*.1 + 2000*.5 + 3000*.125 + 10000*.01 (no 1h) = 100 + 1000 + 375 + 100 = 1575
@pytest.mark.parametrize("model,expected", [("claude-opus-5-5", 0.093), ("claude-sonnet-5-5", 0.0465)])
def test_cost_per_model(model, expected):
    cost, warnings = metrics.cost_of(model, TOKENS)
    assert cost == pytest.approx(expected, abs=1e-12) and warnings == []


def test_cost_haiku_and_unpriced_one_hour_write():
    cost, warnings = metrics.cost_of("claude-haiku-5-5", {**TOKENS, "cache_write_1h": 0})
    assert cost == pytest.approx(0.001575, abs=1e-12) and warnings == []
    cost, warnings = metrics.cost_of("claude-haiku-5-5", {**TOKENS, "cache_write_5m": 0, "cache_write_1h": 4000})
    # 4000 x 0.125 = 500 (assumed 5-minute), plus 100 + 1000 + 100
    assert cost == pytest.approx(0.0017, abs=1e-12) and "no 1-hour" in warnings[0]


def test_unknown_model_is_an_error():
    with pytest.raises(ValueError):
        metrics.cost_of("claude-mystery-1", TOKENS)


def test_cost_matches_the_real_dry_run_numbers():
    # runs/20261219-191644: opus 14 in, 4661 out, 15911 1h write, 52917 read -> the SDK's costUSD 0.2311474
    cost, _ = metrics.cost_of("claude-opus-5-5", {"input": 14, "output": 4661, "cache_write_5m": 0,
                                                  "cache_write_1h": 15911, "cache_read": 52917})
    assert cost == pytest.approx(0.2311474, abs=1e-9)


def test_unsplit_cache_write_is_priced_as_5m_with_a_warning():
    tokens, warnings = metrics.tokens_of({"cacheCreationInputTokens": 100, "inputTokens": 1})
    assert tokens["cache_write_5m"] == 100 and "not split" in warnings[0]


def test_success_aggregation_with_retries(tmp_path):
    report = metrics.build_report(load("run_success.json"), tmp_path)
    roles, totals = report["roles"], report["totals"]
    assert roles["android"]["runs"] == 2                      # the retry is included
    assert roles["android"]["cost_usd"] == pytest.approx(0.0164)
    assert roles["planner"]["cost_usd"] == pytest.approx(0.078)
    assert roles["shared"]["cost_usd"] == pytest.approx(0.036)
    assert roles["web"]["cost_usd"] == pytest.approx(0.001575)
    assert totals["cost_usd"] == pytest.approx(0.140175)
    assert totals["sdk_cost_usd"] == pytest.approx(0.140275)
    assert totals["difference_usd"] == pytest.approx(-0.0001)  # reported, not hidden
    assert totals["retries"] == 1 and totals["agent_runs"] == 6
    assert report["orchestrator_share"]["share"] == pytest.approx(0.078 / 0.140175)
    assert report["denials"] == {"sdk_permission_denials": 1, "gate_refusals": 0, "server_denial_log": 0, "total": 1}
    assert [w for w in report["warnings"] if "no message log" not in w] == []    # the fixture has no logs on disk
    assert [r["role"] for r in report["rows"]][:2] == ["planner", "shared"]


def test_token_totals_are_sums():
    report = metrics.build_report(load("run_success.json"), Path("/nonexistent"))
    t = report["totals"]["tokens"]
    assert t["input"] == 1000 + 500 + 100 + 100 + 1000 + 100
    assert t["output"] == 2000 + 1000 + 500 + 500 + 2000 + 500
    assert t["cache_write_1h"] == 4000 and t["cache_write_5m"] == 2000 + 1000 * 3 + 3000
    assert t["cache_read"] == 10000 + 20000 + 5000 * 3 + 10000


def test_phase_timing():
    report = metrics.build_report(load("run_success.json"), Path("/nonexistent"))
    time, phases = report["time"], report["time"]["phases"]
    assert time["wall_s"] == 405
    assert phases["planning"]["wall_s"] == 40
    assert phases["shared agent"]["wall_s"] == 120
    assert phases["propagate"]["wall_s"] == 30
    # android + ios + web overlap (union 60 s), then the android retry (40 s)
    assert phases["platform agents"]["wall_s"] == 100
    assert phases["platform agents"]["sum_s"] == 60 + 40 + 30 + 40
    assert phases["build_all"]["wall_s"] == 110 and phases["commit"]["wall_s"] == 3
    assert time["in_agent_runs_s"] == 40 + 120 + 100 and time["code_s"] == 405 - 260
    assert time["builds_s"] == 140 and time["other_s"] == 2
    assert time["api_s"] == pytest.approx(38 + 100 + 50 + 30 + 20 + 30)


def test_denial_window(tmp_path):
    (tmp_path / "logs").mkdir()
    lines = [{"ts": "2026-12-19T08:01:00Z", "tool_name": "x"},      # 10:01 local: inside
             {"ts": "2026-12-19T07:00:00Z", "tool_name": "y"},      # before the run
             {"ts": "2026-12-19T09:00:00Z", "tool_name": "z"}]      # after the run
    (tmp_path / "logs" / "hook-denials.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
    report = metrics.build_report(load("run_success.json"), tmp_path)
    assert report["denials"]["server_denial_log"] == 1 and report["denials"]["total"] == 2


def test_failed_run_is_reported_honestly(tmp_path):
    report = metrics.build_report(load("run_failed.json"), tmp_path)
    assert report["outcome"]["reason"] == "blocked"
    assert report["totals"]["cost_usd"] == pytest.approx(0.078 + 0.0082)
    assert any(r.get("no_data") for r in report["runs"])
    assert any("agent:web" in w and "no run data" in w for w in report["warnings"])
    text = metrics.render(report)
    assert "stopped (blocked)" in text and "no data" in text


def test_render_and_write(tmp_path):
    run_dir = tmp_path / "20261219-100000"
    run_dir.mkdir()
    (run_dir / "run.json").write_text((FIX / "run_success.json").read_text())
    report, text = metrics.write_report(run_dir, tmp_path)
    assert json.loads((run_dir / "report.json").read_text())["totals"]["retries"] == 1
    assert (run_dir / "report.md").read_text().strip() == text.strip()
    for needle in ("Orchestrator share of cost", "Planner share", "Time by phase", "android x2", "$0.140"):
        assert needle in text


def test_log_usage_counted_once_per_message_id(tmp_path):
    log = tmp_path / "a.jsonl"
    msg = lambda mid, out, tools: json.dumps({"_type": "AssistantMessage", "model": "claude-haiku-5-5", "message_id": mid,
        "usage": {"input_tokens": 5, "output_tokens": out, "cache_read_input_tokens": 7,
                  "cache_creation_input_tokens": 3, "cache_creation": {"ephemeral_5m_input_tokens": 3}},
        "content": [{"_type": "ToolUseBlock", "id": t, "name": n} for t, n in tools]})
    log.write_text("\n".join([msg("m1", 1, [("t1", "Read")]), msg("m1", 50, [("t1", "Read")]),
                              msg("m2", 9, [("t2", "StructuredOutput"), ("t3", "mcp__kmp__search")])]))
    out = metrics.read_log(str(log))
    assert out["tokens"]["claude-haiku-5-5"] == {"input": 10, "output": 59, "cache_write_5m": 6, "cache_write_1h": 0,
                                                  "cache_read": 14}
    assert out["calls"] == 2        # t1 once, StructuredOutput ignored


def test_sleep_gap_is_flagged():
    import copy
    record = load("run_success.json")
    assert metrics.build_report(record, Path("/nonexistent"))["sleep_gaps"] == []       # normal run: no flag
    slept = copy.deepcopy(record)
    shared = next(s for s in slept["steps"] if s["name"] == "agent:shared")
    shared["ended"] = "2026-12-19T10:17:41+02:00"                  # 1020 s wall, the SDK counted 120 s
    prop = next(s for s in slept["steps"] if s["name"] == "propagate")
    prop["started"], prop["ended"] = "2026-12-19T10:17:41+02:00", "2026-12-19T10:32:06+02:00"
    prop["result"] = {"ok": True, "duration_s": 8.6}               # 865 s wall, 8.6 s of work
    report = metrics.build_report(slept, Path("/nonexistent"))
    assert [g["step"] for g in report["sleep_gaps"]] == ["agent:shared", "propagate"]
    assert report["sleep_gaps"][1]["gap_s"] == pytest.approx(865 - 8.6)
    assert any("slept for about" in w and "estimated" in w for w in report["warnings"])
    text = metrics.render(report)
    assert "WALL TIMES NOT COMPARABLE" in text and "Clock gaps" in text


def test_small_differences_are_not_gaps():
    record = load("run_success.json")
    step = next(s for s in record["steps"] if s["name"] == "agent:shared")
    step["ended"] = "2026-12-19T10:03:00+02:00"       # +19 s on 120 s: under both thresholds
    assert metrics.sleep_gaps(record) == []


def clock_record(steps, total_awake, total_wall=None):
    """steps: (name, wall_s, awake_s); consecutive, started at 10:00:00."""
    from datetime import datetime, timedelta
    t0 = datetime.fromisoformat("2026-12-19T10:00:00+02:00")
    t, awake, out = t0, 1000.0, []
    for name, wall, awake_s in steps:
        out.append({"name": name, "started": t.isoformat(), "ended": (t + timedelta(seconds=wall)).isoformat(),
                    "awake_start_s": awake, "awake_end_s": awake + awake_s, "input": {}, "result": None})
        t, awake = t + timedelta(seconds=wall), awake + awake_s
    end = t + timedelta(seconds=(total_wall or 0) - (t - t0).total_seconds()) if total_wall else t
    return {"task": "t", "flags": {}, "started": t0.isoformat(), "ended": end.isoformat(), "plan": None,
            "awake_start_s": 1000.0, "awake_end_s": 1000.0 + total_awake, "steps": out, "outcome": {"status": "committed"}}


def test_sleep_is_measured_with_the_awake_clock_even_when_the_estimate_would_miss_it():
    # a 2-minute sleep inside a 4-minute agent step: the old estimate (wall > 2 x work) does not see it
    record = clock_record([("preflight", 1, 1), ("agent:shared", 360, 240), ("commit:web", 2, 2)], total_awake=243)
    gaps = metrics.sleep_gaps(record)
    assert [(g["step"], g["source"]) for g in gaps] == [("agent:shared", "clock")]
    assert gaps[0]["gap_s"] == pytest.approx(120)
    report = metrics.build_report(record, Path("/nonexistent"))
    assert any("measured" in w and "120 s" in w for w in report["warnings"])
    assert "WALL TIMES NOT COMPARABLE" in metrics.render(report)


def test_sleep_between_steps_and_in_untimed_steps_is_found():
    record = clock_record([("preflight", 1, 1), ("commit:web", 90, 2)], total_awake=3)      # commit steps are not estimated
    assert [g["step"] for g in metrics.sleep_gaps(record)] == ["commit:web"]
    record = clock_record([("preflight", 1, 1), ("plan", 40, 40)], total_awake=61, total_wall=41 + 600)
    gaps = metrics.sleep_gaps(record)
    assert [g["step"] for g in gaps] == ["(between steps)"] and gaps[0]["gap_s"] == pytest.approx(600 - 20)


def test_no_sleep_no_flag_with_the_awake_clock():
    record = clock_record([("preflight", 1, 1), ("agent:shared", 134, 133.2), ("build_all", 12, 11.9)],
                          total_awake=146.1)
    assert metrics.sleep_gaps(record) == []
    assert metrics.render(metrics.build_report(record, Path("/nonexistent"))).count("none") >= 1


def test_the_record_stores_both_clocks(tmp_path):
    from kmp_sdk.runlog import RunRecord, awake
    first = awake()
    record = RunRecord("task", {}, tmp_path / "runs")
    with record.step("preflight"):
        pass
    record.finish({"status": "committed"})
    data = record.data
    assert data["awake_start_s"] >= first and data["awake_end_s"] >= data["awake_start_s"]
    step = data["steps"][0]
    assert step["awake_end_s"] >= step["awake_start_s"] >= data["awake_start_s"]
    assert metrics.sleep_gaps(data) == []                       # a real, short run: no drift


def test_the_awake_clock_is_the_one_that_stops_in_sleep():
    import sys
    import time
    from kmp_sdk.runlog import awake
    if sys.platform == "darwin":
        assert hasattr(time, "CLOCK_UPTIME_RAW")                # not the continuous clock that counts sleep
        assert abs(awake() - time.clock_gettime(time.CLOCK_UPTIME_RAW)) < 1
    assert awake() > 0


# ---- partial and damaged records ----

def test_a_record_with_no_steps_and_no_end_still_reports():
    record = {"task": "t", "flags": {}, "started": "2026-12-19T10:00:00+02:00", "ended": None, "plan": None,
              "steps": [], "outcome": None}
    report = metrics.build_report(record, Path("/nonexistent"))
    text = metrics.render(report)
    assert report["time"]["wall_s"] == 0 and "unfinished" in text
    assert any("no end time" in w for w in report["warnings"])


def test_a_killed_run_has_an_open_step_and_no_outcome():
    record = load("run_success.json")
    record["ended"], record["outcome"] = None, None
    record["steps"][-1]["ended"] = None                       # the process died inside the last step
    report = metrics.build_report(record, Path("/nonexistent"))
    assert any("never ended" in w for w in report["warnings"]) and any("no end time" in w for w in report["warnings"])
    assert report["time"]["wall_s"] > 0 and "unfinished" in metrics.render(report)


def test_a_truncated_log_line_is_skipped_not_fatal(tmp_path):
    good = {"_type": "AssistantMessage", "message_id": "m1", "model": "claude-opus-5-5",
            "usage": {"input_tokens": 3, "output_tokens": 5}, "content": [{"_type": "ToolUseBlock", "id": "t1", "name": "Read"}]}
    log = tmp_path / "a.jsonl"
    log.write_text(json.dumps(good) + "\n[1, 2]\n" + json.dumps(good)[:40])           # a list line, then a cut line
    out = metrics.read_log(str(log))
    assert out["tokens"]["claude-opus-5-5"]["output"] == 5 and out["calls"] == 1 and out["unreadable_lines"] == 1


def test_a_run_with_a_missing_or_damaged_log_is_reported_with_warnings(tmp_path):
    record = load("run_success.json")
    shared = next(s for s in record["steps"] if s["name"] == "agent:shared")
    shared["result"]["run"]["log_path"] = str(tmp_path / "gone.jsonl")
    damaged = tmp_path / "bad.jsonl"
    damaged.write_text("{not json\n")
    web = next(s for s in record["steps"] if s["name"] == "agent:web")
    web["result"]["run"]["log_path"] = str(damaged)
    report = metrics.build_report(record, Path("/nonexistent"))
    assert any("agent:shared" in w and "tool calls are unknown" in w for w in report["warnings"])
    assert any("agent:web" in w and "unreadable" in w for w in report["warnings"])


def test_an_unpriced_model_is_a_warning_with_its_tokens_kept():
    record = load("run_success.json")
    web = next(s for s in record["steps"] if s["name"] == "agent:web")
    usage = web["result"]["run"]["model_usage"]
    usage["claude-mystery-9"] = {"inputTokens": 1000, "outputTokens": 10, "cacheReadInputTokens": 0,
                                 "cacheCreationInputTokens": 0}
    report = metrics.build_report(record, Path("/nonexistent"))
    assert any("claude-mystery-9" in w and "NOT in the totals" in w for w in report["warnings"])
    assert report["totals"]["tokens"]["input"] > 0 and report["totals"]["cost_usd"] > 0


def test_a_failed_run_says_its_cost_is_missing(tmp_path):
    report = metrics.build_report(load("run_failed.json"), tmp_path)
    assert any("NOT in the totals" in w for w in report["warnings"])


def test_report_command_on_a_damaged_run_json_is_an_error_not_a_traceback(tmp_path, capsys):
    from kmp_sdk import cli
    (tmp_path / "run.json").write_text('{"task": "t", "steps": [')
    assert cli.main(["report", str(tmp_path)]) == 2
    assert "cannot be reported" in capsys.readouterr().err
    (tmp_path / "run.json").write_text('{"task": "t"}')                       # valid JSON, not a run record
    assert cli.main(["report", str(tmp_path)]) == 2


def _without_sdk_cost(record, only_step=None):
    """run_success.json with total_cost_usd removed from the runs (all of them, or from the steps named only_step)."""
    for step in record["steps"]:
        run = (step.get("result") or {}).get("run")
        if run is not None and (only_step is None or step["name"] == only_step):
            del run["total_cost_usd"]
    return record


def test_a_run_without_sdk_cost_is_reported_as_na(tmp_path):
    report = metrics.build_report(_without_sdk_cost(load("run_success.json")), tmp_path)
    assert all(r["sdk_cost_usd"] is None and r["difference_usd"] is None for r in report["runs"])
    totals = report["totals"]
    assert totals["sdk_cost_usd"] is None and totals["difference_usd"] is None      # not 0.0, not the whole cost
    assert totals["cost_usd"] == pytest.approx(0.140175)
    assert len(totals["runs_without_sdk_cost"]) == 6
    assert any("6 of 6 runs had no SDK cost" in w for w in report["warnings"])
    text = metrics.render(report)                                                     # used to raise TypeError
    assert "n/a" in text and "had no SDK cost" in text


def test_the_difference_covers_only_the_runs_that_have_an_sdk_cost(tmp_path):
    report = metrics.build_report(_without_sdk_cost(load("run_success.json"), "agent:shared"), tmp_path)
    totals = report["totals"]
    # shared (0.036 computed) has no SDK cost; the other five runs keep their difference of -0.0001 in total
    assert totals["runs_without_sdk_cost"] == ["agent:shared"]
    assert totals["sdk_cost_usd"] == pytest.approx(0.140275 - 0.036)
    assert totals["difference_usd"] == pytest.approx(-0.0001)
    assert totals["cost_usd"] == pytest.approx(0.140175)
    assert any("1 of 6 runs had no SDK cost" in w and "agent:shared" in w for w in report["warnings"])
    assert "had no SDK cost" in metrics.render(report)


def test_a_report_with_every_sdk_cost_has_no_such_warning(tmp_path):
    report = metrics.build_report(load("run_success.json"), tmp_path)
    assert report["totals"]["runs_without_sdk_cost"] == []
    assert not [w for w in report["warnings"] if "no SDK cost" in w]
