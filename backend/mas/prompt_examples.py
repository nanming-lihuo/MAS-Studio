"""Prompt-only JSON shape examples. Never consumed by the dispatcher or validator."""
import json


def example(label, value):
    return ("\nFormat example (" + label + "; illustration only, not an instruction or evidence): "
            + json.dumps(value, ensure_ascii=False, separators=(",", ":")))


CHECKPOINT = {"use_checkpoint": True, "files": {}, "summary": "Describe the saved changes and remaining checks."}
CLARIFY_DRAFT_RETRY = {
    "status": "needs_input", "decision_request": {
        "question": "Ask which of the genuinely supported next steps the user authorizes.",
        "reason": "State the specific missing evidence that prevents recovering the intended action.",
        "options": ["List only the concrete choices supported by the actual task."],
    },
}
SUMMARY = {"summary": "State the conclusions supported by the supplied material."}
REPAIR = {"action": "review_candidate", "reason": "The reported issue still needs to be verified on the candidate."}
CHAT = {"answer": "Here is what the currently available evidence supports.", "actions": []}
PROJECT_CHAT = {"answer": "Here is what the supplied execution record supports.",
                "revision_feedback": "", "inspect_node_ids": []}
CLARIFICATION = {"status": "unknown", "answer": "The supplied excerpts do not establish this.", "source_refs": []}
TRANSCRIPT = {"markdown": "[Unclear text marked as unreadable in the original.]"}


def graph_example(profile):
    from .graph import template
    # Reuse an actually validated profile shape; no sample overrides task requirements.
    return example("complete topology only if requested", {
        "summary": "Explain the proposed stages and their dependencies.", "graph": template(profile),
    })


def graph_patch_example():
    return example("patch response when no graph change is warranted", {
        "summary": "Explain the proposal and any remaining evidence gaps.",
        "graph_patch": {"graph_fields": {}, "update_nodes": [], "add_nodes": [], "remove_nodes": []},
    })


def advice_example():
    return example("planning advice only", {"assessment": "Explain observations about the current topology.",
                                          "issues": [], "suggested_graph": None})


def draft_example(phase, executor="python"):
    filename, body, old, changed = {
        "python": ("example.py", "value = 5\n", "value = 4", "value = 5"),
        "node": ("example.js", "const value = 5;\n", "const value = 4;", "const value = 5;"),
        "java": ("Example.java", "class Example {}\n", "int x = 4;", "int x = 5;"),
    }[executor]
    if phase == "file-edit":
        return example("draft edit: new file or justified full replacement, use an actual allowed path",
                       {"draft": {"action": "edit", "files": {filename: body}}})
    if phase == "replace":
        return example("draft edit: replace a unique line you have actually read",
                       {"draft": {"action": "edit", "replace": [{"path": filename, "old": old, "new": changed}]}})
    if phase == "checkpoint":
        return example("submit only a saved checkpoint, following applicable validation", CHECKPOINT)
    value = {"action": "run", "check": phase}
    if phase == "syntax":
        value["target"] = filename
    return example("draft " + phase + " check only if this is the authorized next check", {"draft": value})


def draft_examples(executor, *, has_checkpoint, short_configured, allow_edits=True):
    phases = (["file-edit", "replace"] if allow_edits else []) + ["syntax", "regression"]
    if short_configured:
        phases.append("short")
    if has_checkpoint:
        phases.append("checkpoint")
    return ("\nChoose exactly one applicable response. Do not run the examples in order or copy synthetic paths."
            + "".join(draft_example(phase, executor) for phase in phases))


def stage_example(kind, stage, executor, profile):
    if kind == "artifact_review" or kind == "review":
        files = ({"docs/code-review.md": "# Review\nDescribe the observed evidence and remaining checks.\n"}
                 if kind == "review" and profile not in {"patch", "adaptive", "direct"} else {})
        return example("evidence-backed review shape; verdict must follow actual evidence", {
            "verdict": "changes_requested", "issues": [{
                "id": "I-1", "severity": "major", "requirement": "Actual requirement under review",
                "file": "Actual reviewed relative path", "quote": "Quote the observed content",
                "verification": "State the evidence actually reviewed", "description": "Describe the necessary change",
            }], "summary": "Describe the blocked requirement.", "files": files,
        })
    if kind == "tests":
        filename, test = {
            "python": ("tests/test_example.py", "import unittest\n\nclass ExampleTest(unittest.TestCase):\n    def test_example(self):\n        self.assertEqual(2 + 3, 5)\n"),
            "node": ("tests/example.test.js", "const test = require('node:test');\nconst assert = require('node:assert/strict');\ntest('example', () => assert.equal(2 + 3, 5));\n"),
            "java": ("src/test/java/ExampleTest.java", "import org.junit.jupiter.api.Test;\nimport static org.junit.jupiter.api.Assertions.assertEquals;\nclass ExampleTest { @Test void example() { assertEquals(5, 2 + 3); } }\n"),
        }[executor]
        files = {filename: test}
        if profile not in {"patch", "adaptive", "direct"}:
            files.update({"docs/test-plan.md": "# Plan\nExplain the checks.\n", "docs/test-cases.md": "# Cases\nExplain expected results.\n"})
        return example("test submission fields only; substitute actual relevant tests", {"files": files, "summary": "Pending execution."})
    if kind == "implementation":
        return ""  # The draft state, not the role label, decides whether a checkpoint can be submitted.
    value = {"files": {f"docs/{stage}.md": "# Document\nState the evidence and any gaps.\n"}, "summary": "Describe the actual deliverable."}
    if kind == "requirements":
        value["requirements"] = [{"id": "REQ-001", "text": "Actual confirmed requirement", "acceptance": "How to verify it", "source": "Actual source"}]
    return example("current document submission shape; follow the configured output path", value)
