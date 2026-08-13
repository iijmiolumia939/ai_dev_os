from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Any

from ai_dev_os.runtime_graph import RuntimeGraphPolicy

SCHEMA_VERSION = "ai-dev-os.graph-poc/v0"
DEFAULT_TEST_COMMAND = (
    sys.executable,
    "-m",
    "pytest",
    "-q",
    "tests/runtime_graph/test_runtime_graph_runtime.py",
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def canonical_digest(payload: dict[str, Any]) -> str:
    digestable = {key: value for key, value in payload.items() if key != "integrity_sha256"}
    encoded = json.dumps(digestable, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def idle_state() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": None,
        "job": "bounded-runtime-graph-health",
        "task": "Inspect the local AI_DEV_OS runtime graph and produce a bounded health artifact",
        "status": "IDLE",
        "active_node": None,
        "nodes": {"supervisor": "WAITING", "executor": "WAITING", "verifier": "WAITING"},
        "current_activity": "Waiting for a local job",
        "started_at": None,
        "finished_at": None,
        "retry_count": 0,
        "human_decision_required": False,
        "human_reason": None,
        "gates": {},
        "last_transition": None,
        "next_action": "Run the bounded demonstration job",
        "last_sequence": 0,
    }


class JsonFileStore:
    """Current state plus append-only history for one local demonstration run."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.state_path = self.root / "state.json"
        self.events_path = self.root / "events.jsonl"
        self.artifact_path = self.root / "artifact.json"
        self.result_path = self.root / "result.json"
        self._lock = threading.Lock()

    def reset(self, state: dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        previous_sequence = int(self.read_state().get("last_sequence", 0))
        state["last_sequence"] = previous_sequence
        for path in (self.artifact_path, self.result_path):
            if path.exists():
                path.unlink()
        self.write_json(self.state_path, state)

    def read_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return idle_state()
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def read_events(self, *, after: int = 0) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        events: list[dict[str, Any]] = []
        for line in self.events_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if int(event["sequence"]) > after:
                events.append(event)
        return events

    def commit_event(
        self,
        state: dict[str, Any],
        *,
        node: str,
        event_type: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            state["last_sequence"] = int(state["last_sequence"]) + 1
            event = {
                "schema_version": SCHEMA_VERSION,
                "run_id": state["run_id"],
                "sequence": state["last_sequence"],
                "occurred_at": utc_now(),
                "node": node,
                "event": event_type,
                "message": message,
                "details": details or {},
                "state": deepcopy(state),
            }
            self.write_json(self.state_path, state)
            self.root.mkdir(parents=True, exist_ok=True)
            with self.events_path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(event, sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            return event

    def write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(payload, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, path)
        finally:
            temporary_path = Path(temporary_name)
            if temporary_path.exists():
                temporary_path.unlink()


class GraphPocRunner:
    """Temporary three-node runner behind a persistent event/state boundary."""

    def __init__(
        self,
        repository: str | Path,
        store: JsonFileStore,
        *,
        test_command: tuple[str, ...] = DEFAULT_TEST_COMMAND,
    ) -> None:
        self.repository = Path(repository).resolve()
        self.store = store
        self.test_command = test_command
        self.state = idle_state()
        self._started = monotonic()

    def run(self) -> dict[str, Any]:
        self._started = monotonic()
        run_id = datetime.now(UTC).strftime("graph-poc-%Y%m%dT%H%M%S-%fZ")
        self.state = idle_state()
        self.state.update(
            {
                "run_id": run_id,
                "status": "RUNNING",
                "active_node": "supervisor",
                "nodes": {
                    "supervisor": "RUNNING",
                    "executor": "WAITING",
                    "verifier": "WAITING",
                },
                "current_activity": "Selecting the bounded local task",
                "started_at": utc_now(),
                "next_action": "Route the selected task to Executor",
            }
        )
        self.store.reset(self.state)

        try:
            self._emit("supervisor", "started", "Supervisor started")
            repository_facts = self._repository_facts()
            self._emit(
                "supervisor",
                "job_selected",
                "Selected bounded runtime-graph health inspection",
                repository=repository_facts,
            )
            self._transition(
                "supervisor",
                "executor",
                "job_selected",
                "Bounded read-mostly inspection is safe for local execution",
            )

            artifact = self._execute()
            passed = self._verify(artifact)
            if not passed:
                return self._complete("FAIL", "A deterministic verifier gate failed")
            return self._complete("PASS", "All deterministic verifier gates passed")
        except Exception as exc:
            self.state.update(
                {
                    "status": "BLOCKED",
                    "finished_at": utc_now(),
                    "human_decision_required": True,
                    "human_reason": f"Unexpected local runner failure: {type(exc).__name__}",
                    "next_action": "Inspect the bounded runner failure",
                    "current_activity": "Runner blocked",
                }
            )
            self._emit(
                self.state.get("active_node") or "supervisor",
                "blocked",
                "Runner stopped at a bounded human decision gate",
                error_type=type(exc).__name__,
            )
            result = self._result_payload("BLOCKED")
            self.store.write_json(self.store.result_path, result)
            return result

    def _repository_facts(self) -> dict[str, Any]:
        completed = subprocess.run(
            ["git", "rev-parse", "--show-toplevel", "HEAD"],
            cwd=self.repository,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        lines = completed.stdout.splitlines()
        return {"name": self.repository.name, "head": lines[-1], "local_only": True}

    def _execute(self) -> dict[str, Any]:
        self._activate("executor", "Inspecting the existing runtime graph")
        self._emit("executor", "started", "Executor started the real repository inspection")
        graph = RuntimeGraphPolicy().evaluate(self.repository, max_edges=24)
        self._emit(
            "executor",
            "activity",
            "Existing RuntimeGraphPolicy completed bounded discovery",
            runtime_count=graph.discovery.runtime_count,
            edge_count=graph.dependency_graph.edge_count,
        )

        self.state["current_activity"] = "Parsing local AI_DEV_OS Python sources"
        self._emit("executor", "activity", "Parsing local AI_DEV_OS Python sources")
        python_files = sorted((self.repository / "ai_dev_os").rglob("*.py"))
        syntax_errors: list[str] = []
        total_lines = 0
        for path in python_files:
            source = path.read_text(encoding="utf-8")
            total_lines += source.count("\n") + 1
            try:
                ast.parse(source, filename=str(path))
            except SyntaxError:
                syntax_errors.append(path.relative_to(self.repository).as_posix())

        artifact: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "artifact_type": "bounded-runtime-graph-health",
            "run_id": self.state["run_id"],
            "repository": self.repository.name,
            "inspected_at": utc_now(),
            "runtime_graph": {
                "runtime_count": graph.discovery.runtime_count,
                "edge_count": graph.dependency_graph.edge_count,
                "architecture_stability": graph.architecture_pressure.architecture_stability,
                "bounded_graph": graph.dependency_graph.bounded_graph_size,
                "summary_only": graph.summary_only_dependency_cognition,
            },
            "source_health": {
                "python_files_parsed": len(python_files),
                "python_lines_read": total_lines,
                "syntax_errors": syntax_errors,
            },
        }
        artifact["integrity_sha256"] = canonical_digest(artifact)
        self.store.write_json(self.store.artifact_path, artifact)
        self._emit(
            "executor",
            "artifact_written",
            "Bounded machine-readable health artifact written",
            artifact=self.store.artifact_path.name,
            files_parsed=len(python_files),
        )
        self.state["nodes"]["executor"] = "PASS"
        self._emit("executor", "completed", "Executor completed the real inspection")
        self._transition(
            "executor",
            "verifier",
            "artifact_ready",
            "The bounded health artifact is ready for deterministic verification",
        )
        return artifact

    def _verify(self, artifact: dict[str, Any]) -> bool:
        self._activate("verifier", "Checking the generated artifact")
        self._emit("verifier", "started", "Verifier started deterministic gates")

        gates = (
            ("artifact_exists", self.store.artifact_path.exists()),
            (
                "artifact_schema",
                artifact.get("schema_version") == SCHEMA_VERSION
                and artifact.get("artifact_type") == "bounded-runtime-graph-health",
            ),
            ("artifact_integrity", artifact.get("integrity_sha256") == canonical_digest(artifact)),
            ("source_syntax", not artifact["source_health"]["syntax_errors"]),
        )
        all_passed = True
        for name, passed in gates:
            self._gate(name, passed)
            all_passed = all_passed and passed

        self.state["current_activity"] = "Running the existing focused runtime-graph tests"
        self.state["gates"]["focused_tests"] = "RUNNING"
        self._emit(
            "verifier",
            "gate_started",
            "Running the existing focused runtime-graph tests",
            gate="focused_tests",
            command="python -m pytest -q tests/runtime_graph/test_runtime_graph_runtime.py",
        )
        completed = subprocess.run(
            list(self.test_command),
            cwd=self.repository,
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        tests_passed = completed.returncode == 0
        self.state["gates"]["focused_tests"] = "PASS" if tests_passed else "FAIL"
        output_tail = "\n".join((completed.stdout + completed.stderr).splitlines()[-3:])
        self._emit(
            "verifier",
            "gate_passed" if tests_passed else "gate_failed",
            f"Focused runtime-graph tests {'passed' if tests_passed else 'failed'}",
            gate="focused_tests",
            exit_code=completed.returncode,
            output_tail=output_tail,
        )
        all_passed = all_passed and tests_passed

        self.state["nodes"]["verifier"] = "PASS" if all_passed else "FAIL"
        self._emit(
            "verifier",
            "completed",
            f"Verifier completed with {'PASS' if all_passed else 'FAIL'}",
            result="PASS" if all_passed else "FAIL",
        )
        self._transition(
            "verifier",
            "supervisor" if all_passed else "executor",
            "verification_passed" if all_passed else "verification_failed",
            (
                "All deterministic gates passed"
                if all_passed
                else "A deterministic gate failed; bounded retry was not exercised in this run"
            ),
        )
        return all_passed

    def _gate(self, name: str, passed: bool) -> None:
        self.state["gates"][name] = "RUNNING"
        self._emit("verifier", "gate_started", f"Checking {name.replace('_', ' ')}", gate=name)
        self.state["gates"][name] = "PASS" if passed else "FAIL"
        self._emit(
            "verifier",
            "gate_passed" if passed else "gate_failed",
            f"{name.replace('_', ' ').title()} {'passed' if passed else 'failed'}",
            gate=name,
        )

    def _complete(self, status: str, reason: str) -> dict[str, Any]:
        self._activate("supervisor", "Recording the final machine-readable result")
        self.state.update(
            {
                "status": "COMPLETE" if status == "PASS" else "FAILED",
                "finished_at": utc_now(),
                "human_decision_required": status != "PASS",
                "human_reason": None if status == "PASS" else reason,
                "current_activity": reason,
                "next_action": None if status == "PASS" else "Inspect failed verifier gates",
            }
        )
        self.state["nodes"]["supervisor"] = "PASS" if status == "PASS" else "BLOCKED"
        result = self._result_payload(status)
        self.store.write_json(self.store.result_path, result)
        self._emit(
            "supervisor",
            "job_completed" if status == "PASS" else "job_failed",
            reason,
            result=status,
            result_file=self.store.result_path.name,
        )
        return result

    def _result_payload(self, status: str) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "job": self.state["job"],
            "milestone": None,
            "status": status,
            "quality": "DETERMINISTIC_POC",
            "human_decision_required": self.state["human_decision_required"],
            "next_action": self.state["next_action"],
            "next_milestone": None,
            "run_id": self.state["run_id"],
            "duration_seconds": round(monotonic() - self._started, 3),
            "gates": deepcopy(self.state["gates"]),
        }

    def _activate(self, node: str, activity: str) -> None:
        for name, status in self.state["nodes"].items():
            if name != node and status == "RUNNING":
                self.state["nodes"][name] = "WAITING"
        self.state["active_node"] = node
        self.state["nodes"][node] = "RUNNING"
        self.state["current_activity"] = activity

    def _transition(self, source: str, target: str, reason_code: str, reason: str) -> None:
        self.state["last_transition"] = {
            "source": source,
            "target": target,
            "reason_code": reason_code,
            "reason": reason,
        }
        self.state["next_action"] = f"{target.title()} continues the bounded job"
        self._emit(
            source,
            "route",
            f"{source.title()} routed to {target.title()}",
            target=target,
            reason_code=reason_code,
            reason=reason,
        )

    def _emit(self, node: str, event_type: str, message: str, **details: Any) -> None:
        self.state["current_activity"] = message
        self.store.commit_event(
            self.state,
            node=node,
            event_type=event_type,
            message=message,
            details=details,
        )
