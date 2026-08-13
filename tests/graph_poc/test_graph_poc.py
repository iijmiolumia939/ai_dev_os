from __future__ import annotations

import json
import sys
from pathlib import Path

from ai_dev_os.graph_poc.__main__ import build_parser
from ai_dev_os.graph_poc.runner import GraphPocRunner, JsonFileStore, canonical_digest
from ai_dev_os.graph_poc.server import build_snapshot


def test_default_state_directory_is_outside_the_repository(
    monkeypatch,
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "operator-state"
    monkeypatch.setenv("AI_DEV_OS_STATE_ROOT", str(state_root))

    args = build_parser().parse_args(["run"])

    assert args.state_dir == state_root / "graph-poc"


def test_real_graph_job_persists_state_events_artifact_and_result(tmp_path: Path) -> None:
    store = JsonFileStore(tmp_path / "state")
    result = GraphPocRunner(
        ".",
        store,
        test_command=(sys.executable, "-c", "print('focused verification passed')"),
    ).run()

    state = store.read_state()
    events = store.read_events()
    artifact = json.loads(store.artifact_path.read_text(encoding="utf-8"))

    assert result["status"] == "PASS"
    assert state["status"] == "COMPLETE"
    assert state["nodes"] == {"supervisor": "PASS", "executor": "PASS", "verifier": "PASS"}
    assert state["human_decision_required"] is False
    assert all(value == "PASS" for value in state["gates"].values())
    assert {event["node"] for event in events} == {"supervisor", "executor", "verifier"}
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert any(event["event"] == "route" for event in events)
    assert all(list(event["state"]["nodes"].values()).count("RUNNING") <= 1 for event in events)
    assert artifact["integrity_sha256"] == canonical_digest(artifact)
    assert artifact["source_health"]["python_files_parsed"] > 0


def test_snapshot_reconstructs_completed_run_from_disk(tmp_path: Path) -> None:
    store = JsonFileStore(tmp_path / "state")
    GraphPocRunner(
        ".",
        store,
        test_command=(sys.executable, "-c", "raise SystemExit(0)"),
    ).run()

    recovered = build_snapshot(JsonFileStore(store.root))

    assert recovered["state"]["status"] == "COMPLETE"
    assert recovered["events"][0]["event"] == "started"
    assert recovered["events"][-1]["event"] == "job_completed"
    assert recovered["state"]["last_sequence"] == len(recovered["events"])


def test_later_run_preserves_append_only_history_and_monotonic_sequence(tmp_path: Path) -> None:
    store = JsonFileStore(tmp_path / "state")
    command = (sys.executable, "-c", "raise SystemExit(0)")
    first = GraphPocRunner(".", store, test_command=command).run()
    first_event_count = len(store.read_events())

    second = GraphPocRunner(".", store, test_command=command).run()
    events = store.read_events()

    assert first["run_id"] != second["run_id"]
    assert len(events) == first_event_count * 2
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert events[first_event_count - 1]["event"] == "job_completed"
    assert events[first_event_count]["event"] == "started"


def test_dashboard_uses_sse_and_records_transport_evidence() -> None:
    html = (
        Path(__file__).parents[2] / "ai_dev_os" / "graph_poc" / "static" / "index.html"
    ).read_text(encoding="utf-8")

    assert "new EventSource" in html
    assert "__GRAPH_POC_OBSERVATIONS__" in html
    assert "location.reload" not in html
    assert "HUMAN DECISION REQUIRED" in html
