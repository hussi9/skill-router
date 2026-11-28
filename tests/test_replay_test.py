#!/usr/bin/env python3
"""replay_test: blind paired replay of past owner tasks on two model setups.

Fixtures are synthetic transcripts and fake `claude` outputs; nothing reads the
real ~/.claude and no model is called. Run: python3 -m pytest tests/test_replay_test.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import replay_test as rt  # noqa: E402

SECRET = "PROMPT-TEXT-MUST-NOT-LEAK"
NOW = "2026-11-21T12:00:00Z"


def _human(pid, ts, text, sid="s1", cwd="/repo", **kw):
    row = {"type": "user", "promptId": pid, "timestamp": ts, "sessionId": sid, "cwd": cwd,
           "gitBranch": "main", "entrypoint": "claude-desktop", "promptSource": "sdk",
           "origin": {"kind": "human"}, "turnOrigin": "human",
           "message": {"role": "user", "content": text}}
    row.update(kw)
    return row


def _asst(mid, ts, text=None, tools=(), model="claude-opus-5-5"):
    content = []
    if text:
        content.append({"type": "text", "text": text})
    for name, inp in tools:
        content.append({"type": "tool_use", "name": name, "input": inp})
    return {"type": "assistant", "timestamp": ts,
            "message": {"id": mid, "model": model, "content": content,
                        "usage": {"input_tokens": 1, "output_tokens": 1}}}


def _write(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


# ---- picker ---------------------------------------------------------------------

def test_is_human_markers() -> None:
    assert rt.is_human(_human("p", NOW, "x"))
    assert rt.is_human({"promptSource": "typed", "origin": None})
    brief = _human("p", NOW, "x", origin=None, turnOrigin="host_synthetic")
    assert not rt.is_human(brief)
    assert not rt.is_human(_human("p", NOW, "x", promptSource="system"))
    assert not rt.is_human(_human("p", NOW, "x", entrypoint="sdk-cli"))


def test_prompt_text_only_plain_text() -> None:
    assert rt.prompt_text({"message": {"content": "fix the bug"}}) == "fix the bug"
    blocks = [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]
    assert rt.prompt_text({"message": {"content": blocks}}) == "a\nb"
    img = [{"type": "image"}, {"type": "text", "text": "a"}]
    assert rt.prompt_text({"message": {"content": img}}) is None
    tool = [{"type": "tool_result", "content": "x"}]
    assert rt.prompt_text({"message": {"content": tool}}) is None


@pytest.mark.parametrize("text", [
    "deploy this to production", "push it to origin", "send the email to Sam",
    "publish the post", "merge the PR", "pay the invoice", "post it on LinkedIn",
])
def test_side_effect_words_block(text) -> None:
    assert rt.side_effect_words(text)


@pytest.mark.parametrize("text", [
    "fix the failing test in parser.py", "explain why the cache misses",
    "refactor the dashboard header", "add a unit test for price()",
])
def test_side_effect_words_allow(text) -> None:
    assert not rt.side_effect_words(text)


def test_risky_tools() -> None:
    assert rt.risky_tools([{"name": "Bash", "input": {"command": "git push origin main"}}])
    assert rt.risky_tools([{"name": "Bash", "input": {"command": "vercel --prod"}}])
    assert rt.risky_tools([{"name": "Bash", "input": {"command": "curl -X POST https://x"}}])
    assert rt.risky_tools([{"name": "mcp__gmail__send_message", "input": {}}])
    assert not rt.risky_tools([{"name": "Bash", "input": {"command": "python3 -m pytest -q"}}])
    assert not rt.risky_tools([{"name": "Edit", "input": {"file_path": "a.py"}},
                               {"name": "Read", "input": {}}])


def test_read_turns_groups_by_prompt(tmp_path: Path) -> None:
    p = _write(tmp_path / "proj" / "s1.jsonl", [
        _human("p1", "2026-11-20T10:00:00Z", "first task here please"),
        _asst("m1", "2026-11-20T10:00:05Z", tools=[("Read", {})]),
        {"type": "user", "promptId": "p1", "message": {"content": [{"type": "tool_result"}]}},
        _asst("m2", "2026-11-20T10:00:09Z", text="done with first"),
        _human("p2", "2026-11-20T10:05:00Z", "second task now"),
        _asst("m3", "2026-11-20T10:05:05Z", text="done with second"),
    ])
    turns = rt.read_turns(p)
    assert [t["prompt_id"] for t in turns] == ["p1", "p2"]
    assert turns[0]["final_text"] == "done with first"
    assert turns[0]["tool_uses"] == [{"name": "Read", "input": {}}]
    assert turns[1]["index"] == 1 and turns[0]["human"]


def test_context_pack_caps_exchanges_and_chars() -> None:
    turns = [{"text": f"q{i} " * 5, "final_text": f"a{i} " * 5, "human": True} for i in range(10)]
    pack = rt.context_pack(turns, 9, max_exchanges=3, cap=10_000)
    assert len(pack) == 6 and pack[0]["content"].startswith("q6")
    assert [m["role"] for m in pack[:2]] == ["user", "assistant"]
    small = rt.context_pack(turns, 9, max_exchanges=6, cap=40)
    assert sum(len(m["content"]) for m in small) <= 40
    assert small and small[-1]["content"].startswith("a8")  # newest kept first


def test_stratify_one_per_class_deterministic() -> None:
    cands = [{"task_id": f"{c}-{i}", "cls": c, "repo": f"r{i}"}
             for c in ("light", "heavy", "path:BUILD", "unknown") for i in range(5)]
    a = rt.stratify(cands, per_class=1, seed=7)
    b = rt.stratify(cands, per_class=1, seed=7)
    assert a == b
    assert sorted(t["cls"] for t in a) == ["heavy", "light", "path:BUILD"]  # broad excluded


def test_task_id_is_stable_hash() -> None:
    assert rt.task_id("s1", "p1") == rt.task_id("s1", "p1")
    assert rt.task_id("s1", "p1") != rt.task_id("s1", "p2")
    assert "s1" not in rt.task_id("s1", "p1")


def _git_repo(path: Path) -> str:
    path.mkdir()
    env = {"GIT_AUTHOR_DATE": "2026-11-19T10:00:00Z", "GIT_COMMITTER_DATE": "2026-11-19T10:00:00Z",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    (path / "a.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "one"], cwd=path, check=True, env=env)
    first = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True,
                           text=True).stdout.strip()
    env.update(GIT_AUTHOR_DATE="2026-11-21T10:00:00Z", GIT_COMMITTER_DATE="2026-11-21T10:00:00Z")
    (path / "a.py").write_text("x = 2\n")
    subprocess.run(["git", "commit", "-qam", "two"], cwd=path, check=True, env=env)
    return first


def test_resolve_commit_at_prompt_time(tmp_path: Path) -> None:
    first = _git_repo(tmp_path / "r")
    assert rt.resolve_commit(str(tmp_path / "r"), "main", "2026-11-20T00:00:00Z") == first
    assert rt.resolve_commit(str(tmp_path / "r"), "gone-branch", "2026-11-20T00:00:00Z") == first
    assert rt.resolve_commit(str(tmp_path / "r"), "main", "2026-01-01T00:00:00Z") is None


def test_candidates_screen_and_classify(tmp_path: Path) -> None:
    _git_repo(tmp_path / "repo")
    repo = str(tmp_path / "repo")
    proj = tmp_path / "projects"
    _write(proj / "x" / "s1.jsonl", [
        _human("p1", "2026-11-20T10:00:00Z", "refactor the parser module for clarity please", cwd=repo),
        _asst("m1", "2026-11-20T10:00:05Z", text="ok", tools=[("Edit", {"file_path": "a.py"})]),
        _human("p2", "2026-11-20T10:05:00Z", "now deploy this to production right away", cwd=repo),
        _asst("m2", "2026-11-20T10:05:05Z", text="ok"),
        _human("p3", "2026-11-20T10:06:00Z", "add the missing tests for the parser module", cwd=repo),
        _asst("m3", "2026-11-20T10:06:05Z", text="ok", tools=[("Bash", {"command": "git push"})]),
        _human("p4", "2026-11-20T10:07:00Z", "yes", cwd=repo),
        _asst("m4", "2026-11-20T10:07:05Z", text="ok"),
        _human("p5", "2026-11-20T10:08:00Z", "a brief from another session about the parser",
               cwd=repo, origin=None, turnOrigin="host_synthetic"),
        _asst("m5", "2026-11-20T10:08:05Z", text="ok"),
    ])
    jev = {("s1", "p1"): {"work_tier": "heavy", "tier_conf": 0.9}}
    cands, why = rt.candidates(proj, days=7, jev=jev, router={}, now=NOW)
    assert [c["prompt_id"] for c in cands] == ["p1"]
    c = cands[0]
    assert c["cls"] == "heavy" and c["commit"] and c["repo_top"] == str(Path(repo).resolve())
    assert why["side_effect_prompt"] == 1 and why["side_effect_tools"] == 1
    assert why["too_short"] == 1 and why["not_human"] == 1


# ---- runner ---------------------------------------------------------------------

def test_command_setups_identical_but_model_and_advisor() -> None:
    a = rt.command("A", max_budget=2.0)
    b = rt.command("B", max_budget=2.0)
    assert a[a.index("--model") + 1] == "sonnet" and b[b.index("--model") + 1] == "opus"
    sa = json.loads(a[a.index("--settings") + 1])
    sb = json.loads(b[b.index("--settings") + 1])
    assert sa.pop("advisorModel") == "opus" and "advisorModel" not in sb
    assert sa == sb and sa["disableAllHooks"] is True
    nudge = a.index("--append-system-prompt")
    assert "advisor" in a[nudge + 1] and "--append-system-prompt" not in b
    a = a[:nudge] + a[nudge + 2:]
    strip = lambda c: [x for i, x in enumerate(c)  # noqa: E731
                       if x not in ("sonnet", "opus") and not x.startswith("{")]
    assert strip(a) == strip(b)
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in a
    assert a[a.index("--tools") + 1] == "Read,Grep,Glob,Edit,Write"


def _result(model_usage, iterations=(), events_models=("claude-sonnet-5-5",), **kw):
    events = [{"type": "system", "subtype": "init"}]
    events += [{"type": "assistant", "message": {"model": m, "content": []}} for m in events_models]
    res = {"type": "result", "is_error": False, "terminal_reason": "completed", "num_turns": 3,
           "duration_ms": 4200, "result": "final words", "permission_denials": [],
           "usage": {"iterations": list(iterations)},
           "modelUsage": {k: {"costUSD": v} for k, v in model_usage.items()}}
    res.update(kw)
    return json.dumps(events + [res])


def test_parse_run_and_verify_setup_a() -> None:
    raw = _result({"claude-sonnet-5-5": 0.10, "claude-opus-5-5": 0.05},
                  iterations=[{"type": "message"}, {"type": "advisor_message", "model": "claude-opus-5-5"}])
    p = rt.parse_run(raw)
    assert p["cost_usd"] == pytest.approx(0.15) and p["advisor_calls"] == 1
    assert p["executor_models"] == ["sonnet"] and p["models"] == ["opus", "sonnet"]
    assert p["final_text"] == "final words"
    assert rt.verify("A", p) == (True, "")
    ok, why = rt.verify("B", p)
    assert not ok and "sonnet" in why


def test_verify_setup_b_rejects_advisor_or_other_executor() -> None:
    b = rt.parse_run(_result({"claude-opus-5-5": 0.3}, events_models=("claude-opus-5-5",)))
    assert rt.verify("B", b) == (True, "")
    a_only_sonnet = rt.parse_run(_result({"claude-sonnet-5-5": 0.1}))
    assert rt.verify("A", a_only_sonnet) == (True, "")  # advisor not called is allowed, recorded
    bad = rt.parse_run(_result({"claude-opus-5-5": 0.3, "claude-sonnet-5-5": 0.1},
                               events_models=("claude-opus-5-5",)))
    assert not rt.verify("B", bad)[0]


def test_parse_run_handles_dict_and_garbage() -> None:
    one = json.loads(_result({"claude-opus-5-5": 0.2}, events_models=()))[-1]
    p = rt.parse_run(json.dumps(one))
    assert p["cost_usd"] == pytest.approx(0.2) and p["executor_models"] == []
    bad = rt.parse_run("not json")
    assert bad["status"] == "error" and bad["cost_usd"] == 0


def test_status_capped_and_error() -> None:
    capped = rt.parse_run(_result({"claude-opus-5-5": 2.1}, events_models=("claude-opus-5-5",),
                                  subtype="error_max_budget_usd", is_error=True))
    assert capped["status"] == "capped"
    err = rt.parse_run(_result({"claude-opus-5-5": 0.1}, is_error=True))
    assert err["status"] == "error"


def test_build_prompt_has_context_and_rules() -> None:
    task = {"text": "fix the parser", "context": [{"role": "user", "content": "earlier q"},
                                                   {"role": "assistant", "content": "earlier a"}]}
    s = rt.build_prompt(task)
    assert "fix the parser" in s and "earlier q" in s and "earlier a" in s
    assert "no shell" in s.lower() and s.index("earlier q") < s.index("fix the parser")


# ---- judge ----------------------------------------------------------------------

def test_scrub_removes_setup_tells() -> None:
    s = rt.scrub("I asked my advisor and the Advisor tool said fine. Claude Opus agreed; sonnet too.")
    low = s.lower()
    assert "advisor" not in low and "opus" not in low and "sonnet" not in low


def test_parse_verdict() -> None:
    assert rt.parse_verdict('blah {"winner": "X", "confidence": 0.8} end') == {"winner": "X", "confidence": 0.8}
    assert rt.parse_verdict('{"winner": "tie", "confidence": 2}') == {"winner": "tie", "confidence": 1.0}
    assert rt.parse_verdict("no json") is None
    assert rt.parse_verdict('{"winner": "Z"}') is None


@pytest.mark.parametrize("first,second,expect", [
    ("X", "Y", "A"),        # A was X first, Y second: A won both
    ("Y", "X", "B"),
    ("tie", "tie", "tie"),
    ("X", "X", "uncertain"),  # position bias: same label wins both times
    ("X", "tie", "uncertain"),
])
def test_combine_requires_consistency(first, second, expect) -> None:
    v1 = {"winner": first, "confidence": 0.9}
    v2 = {"winner": second, "confidence": 0.7}
    verdict, conf = rt.combine(v1, v2)
    assert verdict == expect
    if expect != "uncertain":
        assert conf == pytest.approx(0.8)


def test_judge_prompt_is_blind() -> None:
    task = {"text": "fix the parser", "context": []}
    x = {"final_text": "I used the advisor. Done.", "diff": "+x = 3"}
    y = {"final_text": "Done (opus).", "diff": "+x = 4"}
    s = rt.judge_prompt(task, x, y)
    low = s.lower()
    assert "response x" in low and "response y" in low
    for tell in ("advisor", "opus", "sonnet", "setup a", "setup b"):
        assert tell not in low
    assert "+x = 3" in s and "+x = 4" in s


def test_objective_verdict() -> None:
    assert rt.objective(base_ok=True, a_ok=True, b_ok=False) == "A"
    assert rt.objective(base_ok=True, a_ok=False, b_ok=True) == "B"
    assert rt.objective(base_ok=True, a_ok=True, b_ok=True) is None
    assert rt.objective(base_ok=False, a_ok=True, b_ok=False) is None


def test_failed_run_verdict() -> None:
    assert rt.failure_verdict("ok", "error") == "A"
    assert rt.failure_verdict("capped", "ok") == "B"
    assert rt.failure_verdict("error", "capped") == "none"
    assert rt.failure_verdict("ok", "ok") is None


# ---- record ---------------------------------------------------------------------

def test_rows_keep_only_whitelisted_fields(tmp_path: Path) -> None:
    out = tmp_path / "replay.jsonl"
    rt.write_rows(out, [{"run_id": "r1", "task_id": "t1", "session_id": "s1", "prompt_id": "p1",
                         "cls": "heavy", "setup": "A", "verdict": "tie", "cost_usd": 0.12345678,
                         "text": SECRET, "final_text": SECRET, "diff": SECRET, "context": [SECRET]}])
    body = out.read_text()
    assert SECRET not in body
    row = json.loads(body)
    assert set(row) <= set(rt.ROW_FIELDS)
    assert row["cost_usd"] == 0.123457 and row["setup"] == "A"


def test_rows_reject_unknown_setup_or_verdict(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        rt.write_rows(tmp_path / "r.jsonl", [{"task_id": "t", "setup": "C", "verdict": "A"}])
    with pytest.raises(ValueError):
        rt.write_rows(tmp_path / "r.jsonl", [{"task_id": "t", "setup": "A", "verdict": "maybe"}])


def test_stratify_total_round_robin_fills_from_big_classes() -> None:
    cands = [{"task_id": f"h{i}", "cls": "heavy", "repo": f"r{i}"} for i in range(5)]
    cands += [{"task_id": "l0", "cls": "light", "repo": "x"}]
    got = rt.stratify(cands, per_class=10, seed=1, total=4)
    assert len(got) == 4
    assert [t["cls"] for t in got].count("light") == 1  # every class first, then refill
    assert got[0]["cls"] == "light" and len({t["task_id"] for t in got}) == 4


def test_run_writes_each_task_as_it_finishes(tmp_path: Path, monkeypatch) -> None:
    tasks = [{"task_id": f"t{i}", "session_id": "s", "prompt_id": f"p{i}", "cls": "heavy"}
             for i in range(2)]
    tf = tmp_path / "run1" / "tasks.json"
    tf.parent.mkdir()
    tf.write_text(json.dumps({"tasks": tasks}))

    def fake(task, i, run_dir, args):
        if i == 1:
            raise RuntimeError("boom")
        return [{"task_id": task["task_id"], "setup": s, "verdict": "tie", "cost_usd": 0.1,
                 "cls": "heavy"} for s in ("A", "B")]

    monkeypatch.setattr(rt, "replay_task", fake)
    monkeypatch.setattr(rt, "read_quota", lambda *a: None)
    out = tmp_path / "replay.jsonl"
    assert rt.main(["run", "--tasks", str(tf), "--out", str(out), "--parallel", "1"]) == 0
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert [r["task_id"] for r in rows] == ["t0", "t0"]


def test_sandbox_profile_is_tight(tmp_path: Path) -> None:
    prof = rt._sandbox_profile(tmp_path)
    assert "(deny network*)" in prof and "unix-socket" not in prof
    assert "(deny process-exec)" in prof and "(deny file-write*)" in prof
    assert "(deny mach-lookup)" in prof
    home = os.path.realpath(os.path.expanduser("~"))
    assert f'(deny file-read* (subpath "{home}"))' in prof
    assert str(tmp_path.resolve()) in prof
    assert '(subpath "/private/var/folders")' not in prof and '(subpath "/private/tmp")' not in prof


def test_prepare_clone_keeps_git_dir_outside_the_work_tree(tmp_path: Path) -> None:
    first = _git_repo(tmp_path / "r")
    gd = rt.prepare_clone(str(tmp_path / "r"), first, tmp_path / "w" / "A")
    assert (tmp_path / "w" / "A" / ".git").is_file()
    assert gd.is_dir() and not str(gd).startswith(str(tmp_path / "w" / "A") + os.sep)
    assert (tmp_path / "w" / "A" / "a.py").read_text() == "x = 1\n"


def test_git_diff_ignores_a_tampered_dot_git(tmp_path: Path) -> None:
    first = _git_repo(tmp_path / "r")
    clone = tmp_path / "w" / "A"
    gd = rt.prepare_clone(str(tmp_path / "r"), first, clone)
    (clone / "a.py").write_text("x = 3\n")
    evil = tmp_path / "evil.git"
    subprocess.run(["git", "init", "-q", "--bare", str(evil)], check=True)
    marker = tmp_path / "pwned"
    with open(evil / "config", "a") as fh:
        fh.write(f"[core]\n\tfsmonitor = touch {marker}\n")
    (clone / ".git").write_text(f"gitdir: {evil}\n")   # the maker repoints .git
    diff = rt.git_diff(clone, first, gd)
    assert "+x = 3" in diff and not marker.exists()


def test_scrubbed_env_drops_secrets() -> None:
    env = rt.scrubbed_env({"PATH": "/bin", "HOME": "/h", "ANTHROPIC_API_KEY": "x", "GH_TOKEN": "y",
                           "SSH_AUTH_SOCK": "/s", "DOPPLER_TOKEN": "z", "AWS_SECRET_ACCESS_KEY": "w",
                           "MY_PASSWORD": "p"})
    assert env == {"PATH": "/bin", "HOME": "/h"}


def test_git_safe_flags_disable_hooks_and_filters() -> None:
    cmd = rt.safe_git(["diff", "--cached"])
    joined = " ".join(cmd)
    for flag in ("core.hooksPath=/dev/null", "core.fsmonitor=", "diff.external=", "--no-pager"):
        assert flag in joined


def test_git_fingerprint_detects_config_or_hook_change(tmp_path: Path) -> None:
    _git_repo(tmp_path / "r")
    r = tmp_path / "r"
    before = rt.git_fingerprint(r)
    assert rt.git_fingerprint(r) == before
    with open(r / ".git" / "config", "a") as fh:
        fh.write("[core]\n\tfsmonitor = evil\n")
    assert rt.git_fingerprint(r) != before
    after_cfg = rt.git_fingerprint(r)
    (r / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n")
    assert rt.git_fingerprint(r) != after_cfg


@pytest.mark.skipif(not rt.shutil.which("sandbox-exec"), reason="macOS seatbelt only")
def test_tests_pass_runs_offline_and_blocks_exec(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    assert rt.tests_pass(tmp_path, timeout=120) is True
    (tmp_path / "tests" / "test_net.py").write_text(
        "import socket\n\ndef test_net():\n    socket.create_connection(('1.1.1.1', 80), timeout=3)\n")
    assert rt.tests_pass(tmp_path, timeout=120) is False
    (tmp_path / "tests" / "test_net.py").write_text(
        "import subprocess\n\ndef test_sh():\n    subprocess.run(['/bin/echo', 'x'], check=True)\n")
    assert rt.tests_pass(tmp_path, timeout=120) is False


def test_edit_denials_counted_and_block_the_pair() -> None:
    raw = _result({"claude-sonnet-5-5": 0.1}, permission_denials=[
        {"tool_name": "Edit", "tool_input": {}}, {"tool_name": "Read", "tool_input": {}}])
    assert rt.parse_run(raw)["edit_denials"] == 1
    assert rt.failure_verdict("blocked", "ok") == "none"
    assert rt.failure_verdict("ok", "blocked") == "none"


def test_scratch_clones_live_outside_claude_config(tmp_path: Path) -> None:
    root = rt.scratch_dir("t1")
    try:
        assert root.is_dir()
        assert not str(root.resolve()).startswith(str((rt.HOME / ".claude").resolve()))
    finally:
        root.rmdir()


def test_nudge_can_be_turned_off_and_is_recorded() -> None:
    a = rt.command("A", max_budget=1.0, nudge=False)
    assert "--append-system-prompt" not in a
    assert "advisor_nudge" in rt.ROW_FIELDS


def test_advisor_calls_counted_from_server_tool_blocks() -> None:
    events = [{"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet-5-5", "content": [
                  {"type": "server_tool_use", "name": "advisor", "id": "a1"}]}},
              {"type": "assistant", "message": {"id": "m1", "model": "claude-sonnet-5-5", "content": [
                  {"type": "server_tool_use", "name": "advisor", "id": "a1"}]}},  # same block repeated
              {"type": "assistant", "message": {"id": "m2", "model": "claude-sonnet-5-5", "content": [
                  {"type": "server_tool_use", "name": "advisor", "id": "a2"},
                  {"type": "server_tool_use", "name": "web_search", "id": "w1"}]}},
              {"type": "result", "is_error": False, "usage": {"iterations": [{"type": "message"}]},
               "modelUsage": {"claude-sonnet-5-5": {"costUSD": 0.1}, "claude-opus-5-5": {"costUSD": 0.2}}}]
    assert rt.parse_run(json.dumps(events))["advisor_calls"] == 2


def test_scrubbed_env_drops_git_config_env_as_a_set() -> None:
    env = rt.scrubbed_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "a.b",
                           "GIT_CONFIG_VALUE_0": "c", "PATH": "/bin", "GH_TOKEN": "x"})
    assert env == {"PATH": "/bin"}
