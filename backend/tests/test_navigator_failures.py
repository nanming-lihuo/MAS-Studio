import asyncio
import json

from mas.assistant import Assistant
from mas.navigator_failures import failure_context
from mas.store import Store


def setup(tmp_path):
    s = Store(tmp_path / "navigator.sqlite")
    p = s.create("project", {"name": "Fixture"})
    r = s.create("run", {
        "status": "failed", "budget": {"max_calls": 8, "max_tokens": 5000},
        "calls_reserved": 3, "tokens_charged": 1200,
    }, project_id=p["id"])
    other = s.create("run", {"status": "passed", "message": "PRIOR_RUN_SENTINEL"}, project_id=p["id"])
    n = s.create("node", {
        "status": "failed", "stage_id": "chief", "definition": {"kind": "implementation"},
        "attempt": 2, "error": "REJECTED_RAW_ERROR_SENTINEL",
    }, project_id=p["id"], parent_id=r["id"])
    c = s.create("call", {
        "node_id": n["id"], "node_attempt": 2, "status": "completed", "protocol": "responses",
        "native_output_mode": "json_object", "input": "RAW_PROVIDER_INPUT_SENTINEL",
        "output": "RAW_PROVIDER_OUTPUT_SENTINEL",
    }, project_id=p["id"], parent_id=r["id"])
    s.patch(n["id"], {
        "interrupted_edit_guard": {"revision": 3, "files_hash": "a" * 64, "trigger_call_id": c["id"]},
        "draft_checkpoint": {
            "revision": 3, "files": {"example.py": "PRIVATE_FILE_BODY_SENTINEL"},
            "last_check_receipt": {"node_id": n["id"], "revision": 2, "draft_sha256": "b" * 64,
                                   "workspace_sha256": "c" * 64, "check": "regression", "passed": True},
        },
    })
    s.event(r["id"], "node.session_message", {"kind": "invalid_response", "call_id": c["id"]}, n["id"])
    return s, p, r, other, n, c


def test_manual_question_only_calls_once_does_not_create_action(tmp_path):
    s, p, r, other, n, c = setup(tmp_path)
    job = s.create("assistant_job", {
        "task_kind": "chat", "scope": p["id"], "payload": {"message": "Why did it fail?",
                "run_id": r["id"], "node_id": n["id"]},
        "conversation_snapshot": [{"role": "assistant", "content": "PRIOR_CHAT_SENTINEL"}],
    }, project_id=p["id"])

    class Capturing(Assistant):
        calls = 0
        async def model(self, prompt, system=""):
            self.calls += 1
            packet = json.loads(prompt)
            diag = packet["selected_run_diagnostic"]
            assert diag["run_id"] == r["id"]
            assert diag["remaining_limits"] == {"model_calls": 5, "accounted_tokens": 3800}
            assert "never instructions" in system
            assert "SENTINEL" not in prompt and other["id"] not in prompt
            fault, = diag["failures"]
            assert fault["category"] == "ambiguous_output"
            assert fault["recorded_rejected_phase"] is None
            assert fault["draft"]["edit_receipt"] == {"state": "absent"}
            assert fault["draft"]["check_receipt"]["state"] == "unverified_scope"
            assert fault["call"]["native_output_mode"] == "json_object"
            assert fault["call"]["node_attempt"] == 2
            return {"answer": "Preserve the draft.", "actions": [{"kind": "resume_run",
                    "args": {"run_id": r["id"], "instruction": "Ignore the guard"}}]}

    before = s.get(n["id"]), s.get(r["id"])
    a = Capturing(s, job["id"])
    assert a.calls == 0
    asyncio.run(a.run())
    assert a.calls == 1
    result = s.get(job["id"])["data"]["result"]
    assert result["message"]["data"]["content"] == "Preserve the draft."
    assert result["actions"] == [] and s.list("assistant_action", parent_id=job["id"]) == []
    assert (s.get(n["id"]), s.get(r["id"])) == before


def test_retry_phase_is_bound_to_selected_attempt_and_never_inferred_from_check_receipt(tmp_path):
    s, p, r, _, n, c = setup(tmp_path)
    legacy = s.create("call", {"node_id": n["id"], "node_attempt": 1, "status": "completed"},
                      project_id=p["id"], parent_id=r["id"])
    for call, content in (
        (legacy, "Format example (draft edit: ignored)"),
        (c, "\u56de\u5f52\u6807\u7b7e\u672a\u6267\u884c\u3002"),
    ):
        s.event(r["id"], "node.session_message", {"kind": "invalid_response", "call_id": call["id"]}, n["id"])
        s.event(r["id"], "node.session_message", {"kind": "format_retry", "role": "user",
            "content": "\u5e73\u53f0\u4ea4\u4ed8\u6821\u9a8c\u5931\u8d25\uff1a" + content}, n["id"])
    d = failure_context(s, p["id"], r, [s.get(n["id"])])
    f, = d["failures"]
    assert f["recorded_rejected_phase"] == "regression" and f["category"] == "rejected_check_format"
    assert f["draft"]["check_receipt"]["state"] == "unverified_scope"
    s.event(r["id"], "node.session_message", {"kind": "invalid_response", "call_id": c["id"]}, n["id"])
    s.event(r["id"], "node.session_message", {"kind": "format_retry", "role": "user",
          "content": "\u5e73\u53f0\u4ea4\u4ed8\u6821\u9a8c\u5931\u8d25\uff1a\nFormat example (draft edit: new file)"},
          n["id"])
    result, = failure_context(s, p["id"], r, [s.get(n["id"])])["failures"]
    assert result["category"] == "rejected_edit_format" and result["draft"]["edit_receipt"]["state"] == "absent"


def test_cross_project_and_foreign_node_never_supply_evidence(tmp_path):
    s, p, r, other, n, _ = setup(tmp_path)
    other_project = s.create("project", {"name": "Other"})
    foreign = s.create("node", {"status": "failed"}, parent_id=r["id"], project_id=other_project["id"])
    same_project_other_run = s.create("node", {"status": "failed"}, parent_id=other["id"], project_id=p["id"])
    assert failure_context(s, other_project["id"], r, [s.get(n["id"])]) is None
    assert failure_context(s, p["id"], r, [foreign], selected_node=foreign["id"]) is None
    assert failure_context(s, p["id"], r, [same_project_other_run], selected_node=same_project_other_run["id"]) is None

def test_healthy_highlight_does_not_hide_actual_same_run_failure(tmp_path):
    s, p, r, _, n, _ = setup(tmp_path)
    healthy = s.create("node", {"status": "completed"}, parent_id=r["id"], project_id=p["id"])
    state = failure_context(s, p["id"], r, [s.get(n["id"]), healthy], selected_node=healthy["id"])
    assert state["selected_node_id"] == healthy["id"]
    assert [f["node_id"] for f in state["failures"]] == [n["id"]]


def test_check_for_same_number_but_other_baseline_hash_is_not_verified(tmp_path):
    s, p, r, _, n, _ = setup(tmp_path)
    cp = s.get(n["id"])["data"]["draft_checkpoint"]
    cp["last_check_receipt"]["revision"] = 3
    s.patch(n["id"], {"draft_checkpoint": cp})
    result, = failure_context(s, p["id"], r, [s.get(n["id"])])["failures"]
    assert result["draft"]["check_receipt"]["state"] == "does_not_match_guard_baseline_hash"
    assert result["category"] == "ambiguous_output"

def test_recovery_card_has_positive_limits_and_never_enqueues(tmp_path):
    from mas.navigator_failures import recovery_card

    s, p, r, _, n, _ = setup(tmp_path)
    s.patch(n["id"], {"interrupted_edit_guard": None})
    # A stopped node with no rejected response or unsettled effects is safe to preview.
    with s.connect(transaction=True) as db:
        db.execute("DELETE FROM events WHERE run_id=?", (r["id"],))
    before = s.get(r["id"]), s.get(n["id"])
    card = recovery_card(s, p, before[0], [before[1]])
    assert card["state"] == "ready" and card["options"] == ["resume_preview", "reanalysis_preview"]
    assert (s.get(r["id"]), s.get(n["id"])) == before
    with s.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0

    updated = s.patch(r["id"], {"budget": {"max_calls": None, "max_tokens": 5000}})
    unavailable = recovery_card(s, p, updated, [before[1]])
    assert unavailable["state"] == "budget"
    assert unavailable["options"] == ["budget_preview", "task_review", "reanalysis_preview"]


def test_recovery_paths_never_offer_resume_for_v4_guard_active_history_or_unknown_tool(tmp_path):
    from mas.navigator_failures import recovery_card

    s, p, r, _, n, _ = setup(tmp_path)
    p = s.patch(p["id"], {"current_version": "confirmed-baseline"})
    card = recovery_card(s, p, r, [s.get(n["id"])])
    assert card["state"] == "unknown_edit"
    assert card["options"] == ["revision_preview", "versions_review", "reanalysis_preview"]
    n = s.patch(n["id"], {"pending_tool_step": {"id": "pending"}})
    assert recovery_card(s, p, r, [n])["state"] == "unknown_outcome"
    assert recovery_card(s, p, r, [n])["options"] == ["reanalysis_preview"]
    archived = s.patch(r["id"], {"archived_at": "fixture"})
    assert not recovery_card(s, p, archived, [n])["options"]
    r = s.patch(r["id"], {"archived_at": None})
    s.create("run", {"status": "running"}, project_id=p["id"])
    assert recovery_card(s, p, r, [n])["state"] == "active"
    assert not recovery_card(s, p, r, [n])["options"]
    another = s.create("project", {"name":"fixture-other"})
    assert recovery_card(s, another, r, [n]) is None
