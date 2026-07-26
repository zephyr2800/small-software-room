"""A tiny, inspectable runtime for human-controlled agent rooms.

The demo is deterministic on purpose: it makes the product surface testable
without requiring an API key. Replace ``build_launch_artifacts`` with a model
adapter when connecting a real agent.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Protocol


REQUIRED_ARTIFACTS = (
    "hypothesis.md",
    "research-plan.md",
    "landing-page.md",
    "distribution-drafts.md",
    "success-criteria.md",
)

SCHEMA_VERSION = 2
BUNDLE_VERSION = 1
INTEGRITY_VERSION = 1
LOCK_FILE = ".room.lock"
INTEGRITY_FILE = "integrity.json"

HUMAN_ACTOR = "human"
AGENT_ACTOR = "agent"
VERIFIER_ACTOR = "verifier"
ROOM_ACTOR = "room"
SYSTEM_ACTOR = "system"

EVENT_ACTORS: dict[str, frozenset[str]] = {
    "run.started": frozenset({HUMAN_ACTOR}),
    "plan.created": frozenset({AGENT_ACTOR}),
    "artifact.created": frozenset({AGENT_ACTOR}),
    "planner.completed": frozenset({AGENT_ACTOR}),
    "artifacts.generated": frozenset({AGENT_ACTOR}),
    "verification.passed": frozenset({VERIFIER_ACTOR}),
    "verification.failed": frozenset({VERIFIER_ACTOR}),
    "approval.requested": frozenset({AGENT_ACTOR}),
    "approval.granted": frozenset({HUMAN_ACTOR}),
    "approval.bypassed": frozenset({ROOM_ACTOR}),
    "human.redirected": frozenset({HUMAN_ACTOR}),
    "run.completed": frozenset({ROOM_ACTOR}),
    "run.cancelled": frozenset({HUMAN_ACTOR}),
    "room.migrated": frozenset({SYSTEM_ACTOR}),
    "policy.updated": frozenset({HUMAN_ACTOR}),
    "tool.claimed": frozenset({AGENT_ACTOR}),
}

CONTROL_ROLE_FIELDS = {
    "approval.granted": "approval_roles",
    "human.redirected": "redirect_roles",
    "run.cancelled": "cancellation_roles",
    "policy.updated": "approval_roles",
}


class RoomIntegrityError(ValueError):
    """The on-disk room bundle cannot be trusted."""


class LegacyRoomError(RuntimeError):
    """A legacy bundle needs an explicit migration before it can be loaded."""


class ConcurrentWriteError(RuntimeError):
    """A room was changed after this in-memory copy was loaded."""


class AuthorizationError(PermissionError):
    """An actor attempted an event or control action it is not authorized to make."""


class ToolPolicyError(AuthorizationError):
    """An event claimed a tool that the room policy does not permit."""


class RoomStateError(RuntimeError):
    """A requested control-plane transition is not valid for the current state."""


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RoomIntegrityError(f"Bundle contains non-serializable data: {exc}") from exc


def _pretty_json(value: Any) -> bytes:
    try:
        return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RoomIntegrityError(f"Bundle contains non-serializable data: {exc}") from exc


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_json(value: Any) -> str:
    return _sha256_bytes(_canonical_json(value))


def event_digest(event: "Event") -> str:
    return _sha256_json({
        "kind": event.kind,
        "actor": event.actor,
        "message": event.message,
        "data": event.data,
        "timestamp": event.timestamp,
        "sequence": event.sequence,
        "prev_hash": event.prev_hash,
    })


def _validate_tool_name(tool: Any) -> str:
    if not isinstance(tool, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]*", tool):
        raise ToolPolicyError(f"Invalid tool claim: {tool!r}")
    return tool


def _validate_allowed_tools(tools: Any) -> list[str]:
    if not isinstance(tools, list) or any(not isinstance(tool, str) for tool in tools):
        raise RoomIntegrityError("policy.allowed_tools must be a list of tool names")
    if len(set(tools)) != len(tools):
        raise RoomIntegrityError("policy.allowed_tools must not contain duplicates")
    return [_validate_tool_name(tool) for tool in tools]


def _validate_artifact_name(name: Any) -> str:
    if not isinstance(name, str) or not name or Path(name).name != name or name in {".", ".."}:
        raise RoomIntegrityError(f"Unsafe artifact name: {name!r}")
    return name


def _validate_json_value(value: Any, label: str = "value") -> None:
    try:
        _canonical_json(value)
    except RoomIntegrityError as exc:
        raise RoomIntegrityError(f"{label} is not JSON-serializable: {exc}") from exc


@contextlib.contextmanager
def _bundle_lock(out_dir: Path) -> Iterator[None]:
    """Serialize all room readers and writers through one advisory lock."""

    out_dir.mkdir(parents=True, exist_ok=True)
    lock_path = out_dir / LOCK_FILE
    try:
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        raise RoomIntegrityError(f"Unable to open room lock: {exc}") from exc
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "room"


@dataclass
class Event:
    kind: str
    actor: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=now)
    sequence: int = 0
    prev_hash: str = ""
    hash: str = ""


@dataclass
class Artifact:
    name: str
    content: str
    kind: str = "markdown"
    verified: bool = False


@dataclass
class RoomPolicy:
    allowed_tools: list[str] = field(default_factory=lambda: ["research", "draft"])
    require_approval: bool = True
    last_instruction: str = ""
    planner: str = "deterministic"
    redirect_roles: list[str] = field(default_factory=lambda: ["owner", "builder"])
    approval_roles: list[str] = field(default_factory=lambda: ["owner", "approver"])
    cancellation_roles: list[str] = field(default_factory=lambda: ["owner", "approver"])


@dataclass
class Room:
    goal: str
    audience: str
    constraints: list[str]
    room_id: str = field(default_factory=lambda: "room_" + uuid.uuid4().hex[:8])
    status: str = "created"
    policy: RoomPolicy = field(default_factory=RoomPolicy)
    events: list[Event] = field(default_factory=list)
    artifacts: list[Artifact] = field(default_factory=list)
    experiences: list[dict[str, str]] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION
    bundle_version: int = BUNDLE_VERSION
    revision: int = 0
    migration: dict[str, Any] = field(default_factory=dict)

    def emit(self, kind: str, actor: str, message: str, **data: Any) -> None:
        self._authorize_event(kind, actor, data.get("role"))
        if not isinstance(message, str) or not message:
            raise RoomIntegrityError("Event message must be a non-empty string")
        _validate_json_value(data, f"event {kind} data")
        self._validate_tool_claims(data)
        event = Event(
            kind=kind,
            actor=actor,
            message=message,
            data=data,
            sequence=len(self.events) + 1,
            prev_hash=self.events[-1].hash if self.events else "",
        )
        event.hash = event_digest(event)
        self.events.append(event)

    def add_artifact(self, name: str, content: str, kind: str = "markdown") -> None:
        _validate_artifact_name(name)
        if not isinstance(content, str):
            raise RoomIntegrityError(f"Artifact {name} content must be text")
        if any(artifact.name == name for artifact in self.artifacts):
            raise RoomIntegrityError(f"Duplicate artifact: {name}")
        self.artifacts.append(Artifact(name=name, content=content, kind=kind))
        self.emit("artifact.created", AGENT_ACTOR, f"Created {name}", artifact=name)

    def verify(self) -> list[str]:
        self._validate_events_and_tools()
        required = set(REQUIRED_ARTIFACTS)
        actual = {artifact.name for artifact in self.artifacts}
        checks: list[str] = []
        missing = sorted(required - actual)
        if missing:
            checks.append("Missing artifacts: " + ", ".join(missing))
        if not self.goal.strip():
            checks.append("Goal is empty")
        if not self.audience.strip():
            checks.append("Audience is empty")
        if any(not artifact.content.strip() for artifact in self.artifacts):
            checks.append("An artifact is empty")
        if not checks:
            for artifact in self.artifacts:
                artifact.verified = True
            self.emit("verification.passed", VERIFIER_ACTOR, "All required artifacts passed verification", checks=len(required))
        else:
            self.emit("verification.failed", VERIFIER_ACTOR, "; ".join(checks), failures=checks)
        return checks

    def request_approval(self, reason: str) -> None:
        if self.status != "running":
            raise RoomStateError(f"Room can request approval only while running: {self.status}")
        if not self.policy.require_approval:
            self.emit("approval.bypassed", ROOM_ACTOR, "Approval bypassed by room policy", reason=reason)
            self._complete("Completed without approval because require_approval is false")
            return
        self.status = "awaiting_approval"
        self.emit("approval.requested", AGENT_ACTOR, reason, room_id=self.room_id)

    def approve(self, actor: str = HUMAN_ACTOR, role: str = "owner") -> None:
        self._authorize_event("approval.granted", actor, role)
        if not self.policy.require_approval:
            raise RoomStateError("Approval is disabled by the room policy")
        if self.status != "awaiting_approval":
            raise RoomStateError(f"Room is not awaiting approval: {self.status}")
        failures = self.verify()
        if failures:
            raise RoomStateError("Cannot approve an unverified room: " + "; ".join(failures))
        self.status = "completed"
        self.experiences.append({
            "context": self.goal,
            "action": "Generated and reviewed a launch experiment",
            "outcome": "Approved by the human operator",
            "lesson": "Keep the launch experiment narrow and measurable",
        })
        self.emit("approval.granted", actor, "Human approved the launch experiment", role=role)
        self.emit("run.completed", ROOM_ACTOR, "Launch Room completed")

    def redirect(self, instruction: str, planner: "Planner | None" = None, actor: str = HUMAN_ACTOR, role: str = "owner") -> None:
        self._authorize_event("human.redirected", actor, role)
        if self.status not in {"awaiting_approval", "running"}:
            raise RoomStateError(f"Room cannot be redirected from status: {self.status}")
        if not isinstance(instruction, str) or not instruction.strip():
            raise RoomIntegrityError("Redirect instruction must be non-empty text")
        self.policy.last_instruction = instruction
        self.emit("human.redirected", actor, instruction, instruction=instruction, role=role)
        self.artifacts.clear()
        build_with_planner(self, planner or DeterministicPlanner())
        failures = self.verify()
        if failures:
            raise RoomStateError("Redirected room verification failed: " + "; ".join(failures))
        self.request_approval("Review the revised artifacts, then approve or redirect the room")

    def cancel(self, actor: str = HUMAN_ACTOR, role: str = "owner") -> None:
        self._authorize_event("run.cancelled", actor, role)
        if self.status == "completed":
            raise RoomStateError("Completed rooms cannot be cancelled")
        self.status = "cancelled"
        self.emit("run.cancelled", actor, "Human cancelled the room", role=role)

    def update_policy(
        self,
        *,
        allowed_tools: list[str] | None = None,
        require_approval: bool | None = None,
        actor: str = HUMAN_ACTOR,
        role: str = "owner",
    ) -> None:
        self._authorize_event("policy.updated", actor, role)
        if self.status in {"completed", "cancelled"}:
            raise RoomStateError(f"Room policy cannot change from status: {self.status}")
        next_policy = RoomPolicy(
            allowed_tools=list(self.policy.allowed_tools if allowed_tools is None else allowed_tools),
            require_approval=self.policy.require_approval if require_approval is None else require_approval,
            last_instruction=self.policy.last_instruction,
            planner=self.policy.planner,
            redirect_roles=list(self.policy.redirect_roles),
            approval_roles=list(self.policy.approval_roles),
            cancellation_roles=list(self.policy.cancellation_roles),
        )
        self._validate_policy(next_policy)
        if self.status == "awaiting_approval" and not next_policy.require_approval:
            raise RoomStateError("Cannot disable approval while a room is awaiting approval")
        self.policy = next_policy
        self.emit("policy.updated", actor, "Human updated the room policy", policy=asdict(next_policy), role=role)

    def claim_tool(self, tool: str, actor: str = AGENT_ACTOR, purpose: str = "") -> None:
        self._authorize_event("tool.claimed", actor)
        if self.status != "running":
            raise RoomStateError(f"Tools may only be claimed while running: {self.status}")
        self._assert_tool_allowed(tool)
        self.emit("tool.claimed", actor, f"Claimed authorized tool {tool}", tool=tool, purpose=purpose)

    def _complete(self, message: str) -> None:
        self.status = "completed"
        self.experiences.append({
            "context": self.goal,
            "action": "Generated and reviewed a launch experiment",
            "outcome": "Completed under the room policy",
            "lesson": "Keep the launch experiment narrow and measurable",
        })
        self.emit("run.completed", ROOM_ACTOR, message)

    def _assert_tool_allowed(self, tool: str) -> None:
        tool = _validate_tool_name(tool)
        if tool not in self.policy.allowed_tools:
            raise ToolPolicyError(f"Tool {tool!r} is not allowed by the room policy")

    def _validate_tool_claims(self, data: dict[str, Any]) -> None:
        if "tool" in data:
            self._assert_tool_allowed(data["tool"])
        if "tools" in data:
            tools = data["tools"]
            if not isinstance(tools, list):
                raise ToolPolicyError("Tool claims must be a list")
            for tool in tools:
                self._assert_tool_allowed(tool)

    def _authorize_event(self, kind: str, actor: str, role: str | None = None) -> None:
        role_field = CONTROL_ROLE_FIELDS.get(kind)
        if role_field is not None:
            allowed_roles = getattr(self.policy, role_field)
            if not isinstance(actor, str) or not actor.strip() or role not in allowed_roles:
                raise AuthorizationError(f"Actor {actor!r} with role {role!r} is not authorized for {kind}")
            return
        allowed = EVENT_ACTORS.get(kind)
        if allowed is None:
            raise AuthorizationError(f"Unknown event kind: {kind}")
        if actor not in allowed:
            raise AuthorizationError(f"Actor {actor!r} is not authorized for {kind}")

    def audit(self) -> list[str]:
        failures: list[str] = []
        previous_hash = ""
        for expected_sequence, event in enumerate(self.events, start=1):
            if event.sequence != expected_sequence:
                failures.append(f"Event sequence mismatch at position {expected_sequence}")
            if event.prev_hash != previous_hash:
                failures.append(f"Event {expected_sequence} has an invalid previous hash")
            if event.hash != event_digest(event):
                failures.append(f"Event {expected_sequence} has an invalid hash")
            previous_hash = event.hash
        return failures

    def _validate_policy(self, policy: RoomPolicy | None = None) -> None:
        current = policy or self.policy
        _validate_allowed_tools(current.allowed_tools)
        if not isinstance(current.require_approval, bool):
            raise RoomIntegrityError("policy.require_approval must be boolean")
        if not isinstance(current.last_instruction, str) or not isinstance(current.planner, str):
            raise RoomIntegrityError("policy text fields must be strings")
        for field_name in ("redirect_roles", "approval_roles", "cancellation_roles"):
            roles = getattr(current, field_name)
            if not isinstance(roles, list) or not roles or any(not isinstance(role, str) or not role.strip() for role in roles):
                raise RoomIntegrityError(f"policy.{field_name} must be a non-empty list of role names")
            if len(set(roles)) != len(roles):
                raise RoomIntegrityError(f"policy.{field_name} must not contain duplicates")

    def _validate_events_and_tools(self) -> None:
        self._validate_policy()
        for event in self.events:
            if not isinstance(event.kind, str) or not isinstance(event.actor, str) or not isinstance(event.message, str):
                raise RoomIntegrityError("Events must contain string kind, actor, and message")
            self._authorize_event(event.kind, event.actor, event.data.get("role"))
            if event.sequence < 1 or not event.hash:
                raise RoomIntegrityError(f"Event {event.kind} is missing its integrity chain fields")
            if not isinstance(event.data, dict):
                raise RoomIntegrityError(f"Event data must be an object: {event.kind}")
            _validate_json_value(event.data, f"event {event.kind} data")
            self._validate_tool_claims(event.data)

    def _validate_state(self, allow_legacy: bool = False) -> None:
        if not allow_legacy and (self.schema_version != SCHEMA_VERSION or self.bundle_version != BUNDLE_VERSION):
            raise RoomIntegrityError("Unsupported room schema or bundle version")
        if not isinstance(self.room_id, str) or not self.room_id:
            raise RoomIntegrityError("room_id must be non-empty text")
        if not isinstance(self.goal, str) or not isinstance(self.audience, str):
            raise RoomIntegrityError("goal and audience must be text")
        if not isinstance(self.constraints, list) or any(not isinstance(item, str) for item in self.constraints):
            raise RoomIntegrityError("constraints must be a list of text")
        if self.status not in {"created", "running", "awaiting_approval", "completed", "cancelled"}:
            raise RoomIntegrityError(f"Unknown room status: {self.status}")
        if not isinstance(self.revision, int) or self.revision < 0:
            raise RoomIntegrityError("revision must be a non-negative integer")
        if not isinstance(self.migration, dict):
            raise RoomIntegrityError("migration metadata must be an object")
        self._validate_policy()
        self._validate_events_and_tools()
        names: set[str] = set()
        for artifact in self.artifacts:
            _validate_artifact_name(artifact.name)
            if artifact.name in names:
                raise RoomIntegrityError(f"Duplicate artifact: {artifact.name}")
            names.add(artifact.name)
            if not isinstance(artifact.content, str) or not isinstance(artifact.kind, str) or not isinstance(artifact.verified, bool):
                raise RoomIntegrityError(f"Invalid artifact record: {artifact.name}")
        if any(not isinstance(experience, dict) for experience in self.experiences):
            raise RoomIntegrityError("experiences must be objects")
        if allow_legacy:
            return
        kinds = {event.kind for event in self.events}
        if self.status == "awaiting_approval" and "approval.requested" not in kinds:
            raise RoomIntegrityError("Awaiting approval without an approval.requested event")
        if self.status == "completed":
            if "run.completed" not in kinds:
                raise RoomIntegrityError("Completed room without a run.completed event")
            if self.policy.require_approval and "approval.granted" not in kinds:
                raise RoomIntegrityError("Completed room without authorized approval")
            if not self.policy.require_approval and not ({"approval.bypassed", "approval.granted"} & kinds):
                raise RoomIntegrityError("Completed room without an approval policy decision")
        if self.status == "cancelled" and "run.cancelled" not in kinds:
            raise RoomIntegrityError("Cancelled room without a run.cancelled event")
        if self.policy.require_approval and "approval.bypassed" in kinds:
            raise RoomIntegrityError("Approval bypass event conflicts with require_approval")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "bundle_version": self.bundle_version,
            "room_id": self.room_id,
            "goal": self.goal,
            "audience": self.audience,
            "constraints": self.constraints,
            "status": self.status,
            "revision": self.revision,
            "migration": self.migration,
            "policy": asdict(self.policy),
            "events": [asdict(event) for event in self.events],
            "artifacts": [asdict(artifact) for artifact in self.artifacts],
            "experiences": self.experiences,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, allow_legacy: bool = False) -> "Room":
        if not isinstance(data, dict):
            raise RoomIntegrityError("room.json must contain an object")
        schema_version = data.get("schema_version", 1)
        bundle_version = data.get("bundle_version", 1)
        if schema_version != SCHEMA_VERSION or bundle_version != BUNDLE_VERSION:
            if not allow_legacy:
                raise LegacyRoomError("Legacy or unsupported room schema; run the explicit migrate command")
        policy_data = data.get("policy", {})
        policy = RoomPolicy(
            allowed_tools=list(policy_data.get("allowed_tools", ["research", "draft"])),
            require_approval=bool(policy_data.get("require_approval", True)),
            last_instruction=str(policy_data.get("last_instruction", "")),
            planner=str(policy_data.get("planner", "deterministic")),
            redirect_roles=[str(item) for item in policy_data.get("redirect_roles", ["owner", "builder"])],
            approval_roles=[str(item) for item in policy_data.get("approval_roles", ["owner", "approver"])],
            cancellation_roles=[str(item) for item in policy_data.get("cancellation_roles", ["owner", "approver"])],
        )
        room = cls(
            goal=str(data["goal"]),
            audience=str(data["audience"]),
            constraints=[str(item) for item in data.get("constraints", [])],
            room_id=str(data["room_id"]),
            status=str(data.get("status", "created")),
            policy=policy,
            events=[Event(
                kind=str(event["kind"]),
                actor=str(event["actor"]),
                message=str(event["message"]),
                data=dict(event.get("data", {})),
                timestamp=str(event.get("timestamp", now())),
                sequence=int(event.get("sequence", 0)),
                prev_hash=str(event.get("prev_hash", "")),
                hash=str(event.get("hash", "")),
            ) for event in data.get("events", [])],
            artifacts=[Artifact(
                name=str(artifact["name"]),
                content=artifact["content"],
                kind=str(artifact.get("kind", "markdown")),
                verified=bool(artifact.get("verified", False)),
            ) for artifact in data.get("artifacts", [])],
            experiences=[dict(experience) for experience in data.get("experiences", [])],
            schema_version=int(schema_version),
            bundle_version=int(bundle_version),
            revision=int(data.get("revision", 0)),
            migration=dict(data.get("migration", {})),
        )
        if room.events and all(not event.hash for event in room.events):
            for sequence, event in enumerate(room.events, start=1):
                event.sequence = sequence
                event.prev_hash = room.events[sequence - 2].hash if sequence > 1 else ""
                event.hash = event_digest(event)
        room._validate_state(allow_legacy=allow_legacy)
        return room

    def save(self, out_dir: Path) -> str:
        return _save_room(self, Path(out_dir))


def _component_payloads(room_data: dict[str, Any]) -> dict[str, Any]:
    return {
        "metadata": {
            "schema_version": room_data["schema_version"],
            "bundle_version": room_data["bundle_version"],
            "room_id": room_data["room_id"],
            "goal": room_data["goal"],
            "audience": room_data["audience"],
            "constraints": room_data["constraints"],
            "status": room_data["status"],
            "revision": room_data["revision"],
            "migration": room_data.get("migration", {}),
        },
        "policy": room_data["policy"],
        "events": room_data["events"],
        "artifacts": room_data["artifacts"],
        "experiences": room_data.get("experiences", []),
    }


def _expected_bundle_files(room_data: dict[str, Any]) -> set[str]:
    names = {_validate_artifact_name(artifact["name"]) for artifact in room_data.get("artifacts", [])}
    return {"room.json", "index.html", *{f"artifacts/{name}" for name in names}}


def _manifest_for_stage(stage: Path, room_data: dict[str, Any]) -> dict[str, Any]:
    files: dict[str, str] = {}
    for relative in sorted(_expected_bundle_files(room_data)):
        path = stage / relative
        if not path.is_file() or path.is_symlink():
            raise RoomIntegrityError(f"Bundle file missing from staging area: {relative}")
        files[relative] = _sha256_bytes(path.read_bytes())
    components = {name: _sha256_json(value) for name, value in _component_payloads(room_data).items()}
    proof = {
        "format": "small-software-room.integrity",
        "integrity_version": INTEGRITY_VERSION,
        "schema_version": room_data["schema_version"],
        "bundle_version": room_data["bundle_version"],
        "room_id": room_data["room_id"],
        "revision": room_data["revision"],
        "files": files,
        "components": components,
    }
    return {**proof, "bundle_hash": _sha256_json(proof)}


def _fsync_directory(path: Path) -> None:
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_bytes_durable(path: Path, content: bytes) -> None:
    with path.open("wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _read_json_bytes(path: Path) -> tuple[dict[str, Any], bytes]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RoomIntegrityError(f"Cannot read JSON bundle file {path.name}: {exc}") from exc
    if not isinstance(value, dict):
        raise RoomIntegrityError(f"Bundle file {path.name} must contain an object")
    return value, raw


def _read_verified_bundle(out_dir: Path) -> tuple[Room, dict[str, Any]]:
    room_path = out_dir / "room.json"
    integrity_path = out_dir / INTEGRITY_FILE
    index_path = out_dir / "index.html"
    artifact_dir = out_dir / "artifacts"
    if not room_path.exists() or not integrity_path.exists() or not index_path.exists() or not artifact_dir.exists():
        raise RoomIntegrityError("Room bundle is incomplete; refusing to load it")
    if artifact_dir.is_symlink() or not artifact_dir.is_dir():
        raise RoomIntegrityError("Artifact directory is not a trusted directory")

    room_data, room_bytes = _read_json_bytes(room_path)
    manifest, _ = _read_json_bytes(integrity_path)
    required_manifest_keys = {
        "format", "integrity_version", "schema_version", "bundle_version",
        "room_id", "revision", "files", "components", "bundle_hash",
    }
    if set(manifest) != required_manifest_keys:
        raise RoomIntegrityError("Integrity manifest has an unexpected shape")
    if manifest["format"] != "small-software-room.integrity" or manifest["integrity_version"] != INTEGRITY_VERSION:
        raise RoomIntegrityError("Unsupported integrity manifest version")
    if manifest["files"].get("room.json") != _sha256_bytes(room_bytes):
        raise RoomIntegrityError("room.json hash mismatch")

    room = Room.from_dict(room_data)
    expected_files = _expected_bundle_files(room_data)
    files = manifest["files"]
    if not isinstance(files, dict) or set(files) != expected_files:
        raise RoomIntegrityError("Integrity manifest does not cover the complete bundle")
    actual_artifact_files: set[str] = set()
    for path in artifact_dir.rglob("*"):
        if path.is_symlink():
            raise RoomIntegrityError(f"Symlinked artifact file is not trusted: {path.name}")
        if path.is_file():
            actual_artifact_files.add(path.relative_to(out_dir).as_posix())
        elif path.is_dir() and path != artifact_dir:
            raise RoomIntegrityError("Nested artifact directories are not supported")
    if actual_artifact_files != {name for name in expected_files if name.startswith("artifacts/")}:
        raise RoomIntegrityError("Artifact files do not match the persisted artifact records")
    for relative in sorted(expected_files):
        path = out_dir / relative
        if path.is_symlink() or not path.is_file():
            raise RoomIntegrityError(f"Missing or unsafe bundle file: {relative}")
        if not isinstance(files[relative], str) or files[relative] != _sha256_bytes(path.read_bytes()):
            raise RoomIntegrityError(f"Bundle file hash mismatch: {relative}")

    components = _component_payloads(room_data)
    expected_components = {name: _sha256_json(value) for name, value in components.items()}
    if manifest["components"] != expected_components:
        raise RoomIntegrityError("Persisted room metadata, policy, event log, or artifacts were altered")
    proof = {key: manifest[key] for key in required_manifest_keys if key != "bundle_hash"}
    if manifest["bundle_hash"] != _sha256_json(proof):
        raise RoomIntegrityError("Integrity manifest bundle hash mismatch")
    if manifest["room_id"] != room.room_id or manifest["revision"] != room.revision:
        raise RoomIntegrityError("Integrity manifest identity or revision mismatch")
    for artifact in room.artifacts:
        artifact_path = out_dir / "artifacts" / artifact.name
        try:
            persisted_content = artifact_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RoomIntegrityError(f"Cannot read artifact file {artifact.name}: {exc}") from exc
        if persisted_content != artifact.content:
            raise RoomIntegrityError(f"Artifact record/file mismatch: {artifact.name}")
    if index_path.read_text(encoding="utf-8") != render_html(room):
        raise RoomIntegrityError("Inspector file does not match the persisted room state")
    allowed_root = {"room.json", "index.html", INTEGRITY_FILE, "artifacts", LOCK_FILE}
    for child in out_dir.iterdir():
        if child.name in allowed_root or child.name.startswith(".room-stage-"):
            continue
        raise RoomIntegrityError(f"Unexpected file in room bundle: {child.name}")
    return room, manifest


def _existing_revision(out_dir: Path) -> tuple[int | None, str | None]:
    room_path = out_dir / "room.json"
    if not room_path.exists():
        state_files = [child for child in out_dir.iterdir() if child.name not in {LOCK_FILE} and not child.name.startswith(".room-stage-")]
        if state_files:
            raise RoomIntegrityError("Room directory contains state without room.json")
        return None, None
    data, _ = _read_json_bytes(room_path)
    schema_version = data.get("schema_version", 1)
    if schema_version != SCHEMA_VERSION or data.get("bundle_version", 1) != BUNDLE_VERSION:
        raise LegacyRoomError("Legacy room bundle must be migrated explicitly before saving")
    room, manifest = _read_verified_bundle(out_dir)
    return room.revision, room.room_id


def _persist_room_locked(room: Room, out_dir: Path, *, allow_legacy_current: bool = False) -> str:
    room._validate_state()
    room_path = out_dir / "room.json"
    current_revision: int | None
    current_room_id: str | None
    if allow_legacy_current and room_path.exists():
        data, _ = _read_json_bytes(room_path)
        if data.get("schema_version", 1) == SCHEMA_VERSION and data.get("bundle_version", 1) == BUNDLE_VERSION:
            current_revision, current_room_id = _existing_revision(out_dir)
        else:
            current_revision, current_room_id = None, str(data.get("room_id", ""))
    else:
        current_revision, current_room_id = _existing_revision(out_dir)
    if current_room_id is not None and current_room_id != room.room_id:
        raise ConcurrentWriteError("Room identity changed while this room was being saved")
    if current_revision is None:
        if room.revision != 0:
            raise ConcurrentWriteError("Cannot save a nonzero revision over a missing room")
    elif room.revision != current_revision:
        raise ConcurrentWriteError(f"Stale room revision {room.revision}; persisted revision is {current_revision}")

    previous_revision = room.revision
    room.schema_version = SCHEMA_VERSION
    room.bundle_version = BUNDLE_VERSION
    room.revision = (current_revision or 0) + 1
    try:
        room._validate_state()
        stage = out_dir / f".room-stage-{uuid.uuid4().hex}"
        stage_artifacts = stage / "artifacts"
        stage_artifacts.mkdir(parents=True, exist_ok=False)
        room_data = room.to_dict()
        _write_bytes_durable(stage / "room.json", _pretty_json(room_data))
        for artifact in room.artifacts:
            _write_bytes_durable(stage_artifacts / _validate_artifact_name(artifact.name), artifact.content.encode("utf-8"))
        _write_bytes_durable(stage / "index.html", render_html(room).encode("utf-8"))
        manifest = _manifest_for_stage(stage, room_data)
        _write_bytes_durable(stage / INTEGRITY_FILE, _pretty_json(manifest))

        old_artifact_files: list[Path] = []
        old_artifact_dir = out_dir / "artifacts"
        if old_artifact_dir.exists() and old_artifact_dir.is_dir() and not old_artifact_dir.is_symlink():
            old_artifact_files = [path for path in old_artifact_dir.iterdir() if path.is_file() or path.is_symlink()]
        for relative in sorted(_expected_bundle_files(room_data)):
            target = out_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(stage / relative, target)
        artifact_target_dir = out_dir / "artifacts"
        if artifact_target_dir.exists() and artifact_target_dir.is_symlink():
            raise RoomIntegrityError("Artifact directory cannot be a symlink")
        artifact_target_dir.mkdir(parents=True, exist_ok=True)
        expected_artifacts = {artifact.name for artifact in room.artifacts}
        for stale in old_artifact_files:
            if stale.name not in expected_artifacts:
                stale.unlink()
        os.replace(stage / INTEGRITY_FILE, out_dir / INTEGRITY_FILE)
        _fsync_directory(out_dir / "artifacts")
        _fsync_directory(out_dir)
        shutil.rmtree(stage, ignore_errors=True)
        return manifest["bundle_hash"]
    except Exception:
        room.revision = previous_revision
        raise


def _save_room(room: Room, out_dir: Path) -> str:
    with _bundle_lock(out_dir):
        previous_revision = room.revision
        try:
            return _persist_room_locked(room, out_dir)
        except Exception:
            room.revision = previous_revision
            raise


def verify_bundle(path: Path) -> dict[str, Any]:
    """Verify every trusted file and logical component of a saved room bundle."""

    with _bundle_lock(Path(path)):
        _, manifest = _read_verified_bundle(Path(path))
        return copy.deepcopy(manifest)


def load_room(path: Path, *, migrate_legacy: bool = False) -> Room:
    path = Path(path)
    with _bundle_lock(path):
        room_path = path / "room.json"
        if not room_path.exists():
            raise FileNotFoundError(room_path)
        data, _ = _read_json_bytes(room_path)
        is_legacy = data.get("schema_version", 1) != SCHEMA_VERSION or data.get("bundle_version", 1) != BUNDLE_VERSION
    if is_legacy:
        if not migrate_legacy:
            raise LegacyRoomError("Legacy room bundle detected; call migrate_legacy_room or pass migrate_legacy=True")
        return migrate_legacy_room(path)
    with _bundle_lock(path):
        room, _ = _read_verified_bundle(path)
        return room


def migrate_legacy_room(path: Path) -> Room:
    """Explicitly convert a version-1 room into a durable version-2 bundle."""

    path = Path(path)
    with _bundle_lock(path):
        data, _ = _read_json_bytes(path / "room.json")
        if data.get("schema_version", 1) == SCHEMA_VERSION and data.get("bundle_version", 1) == BUNDLE_VERSION:
            room, _ = _read_verified_bundle(path)
            return room
        room = Room.from_dict(data, allow_legacy=True)
        room.schema_version = SCHEMA_VERSION
        room.bundle_version = BUNDLE_VERSION
        room.revision = 0
        room.migration = {"from_schema_version": 1, "to_schema_version": SCHEMA_VERSION}
        room.emit("room.migrated", SYSTEM_ACTOR, "Explicitly migrated legacy room bundle", from_schema_version=1, to_schema_version=SCHEMA_VERSION)
        room._validate_state()
        _persist_room_locked(room, path, allow_legacy_current=True)
        migrated, _ = _read_verified_bundle(path)
        return migrated


class Planner(Protocol):
    name: str

    def build(self, room: Room) -> list[Artifact]:
        ...


class DeterministicPlanner:
    name = "deterministic"

    def build(self, room: Room) -> list[Artifact]:
        constraints = "\n".join(f"- {item}" for item in room.constraints) or "- Keep the experiment small and measurable"
        direction = f"\n\n## Latest direction\n{room.policy.last_instruction}\n" if room.policy.last_instruction else ""
        return [
            Artifact("hypothesis.md", f"# Launch hypothesis\n\nIf we build **{room.goal}** for **{room.audience}**, they will take a measurable first action.{direction}\n\n## Constraints\n{constraints}\n"),
            Artifact("research-plan.md", f"# Research plan\n\n1. Find five people who match: **{room.audience}**.\n2. Ask what they do today and what makes it painful.\n3. Show the smallest version of **{room.goal}**.\n4. Record objections and willingness to try.\n\n## Evidence rule\nDo not call the hypothesis validated until three people complete the first action.{direction}\n"),
            Artifact("landing-page.md", f"# {room.goal.title()}\n\nA focused way for {room.audience.lower()} to make progress without adding another complicated system.\n\n## The promise\nGet from the current painful workflow to a measurable next step in one session.\n\n## Call to action\nJoin the first experiment and tell us what you would replace.{direction}\n"),
            Artifact("distribution-drafts.md", f"# Distribution drafts\n\n## X post 1 — problem\nWhat do {room.audience.lower()} do today when they need to solve: {room.goal}? I am testing a smaller, more controlled workflow. What is the most annoying part?\n\n## X post 2 — demo\nI gave an agent one messy launch goal. It produced a hypothesis, research plan, landing page, and verification trace—then stopped for approval.\n\n## X post 3 — invitation\nI am looking for five {room.audience.lower()} to try this launch experiment. The room is open source and every decision is inspectable.\n"),
            Artifact("success-criteria.md", "# Success criteria\n\n- 5 qualified people see the experiment\n- 3 complete the first action\n- 1 asks to use the workflow again\n- Every generated artifact passes a human review checkpoint\n"),
        ]


class OpenAICompatiblePlanner:
    """Generate structured room artifacts from an OpenAI-compatible endpoint."""

    name = "openai-compatible"

    def __init__(self, base_url: str, model: str, api_key: str | None = None, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout = timeout
        self.last_metadata: dict[str, Any] = {}

    def build(self, room: Room) -> list[Artifact]:
        endpoint = self.base_url if self.base_url.endswith("/chat/completions") else f"{self.base_url}/chat/completions"
        system = "Return only JSON with an artifacts array. Each artifact must have name, content, and kind. Do not include code or tool calls."
        user = json.dumps({"goal": room.goal, "audience": room.audience, "constraints": room.constraints, "latest_human_direction": room.policy.last_instruction, "required_artifacts": REQUIRED_ARTIFACTS})
        body = {"model": self.model, "temperature": 0, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = urllib.request.Request(endpoint, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Planner request failed: {exc}") from exc
        content = payload.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not isinstance(content, str):
            raise RuntimeError("Planner response did not contain text content")
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.IGNORECASE)
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Planner response was not valid JSON") from exc
        raw_artifacts = data.get("artifacts") if isinstance(data, dict) else None
        if not isinstance(raw_artifacts, list):
            raise RuntimeError("Planner response must contain an artifacts array")
        by_name = {item.get("name"): item for item in raw_artifacts if isinstance(item, dict)}
        missing = [name for name in REQUIRED_ARTIFACTS if name not in by_name]
        if missing:
            raise RuntimeError("Planner omitted required artifacts: " + ", ".join(missing))
        artifacts: list[Artifact] = []
        for name in REQUIRED_ARTIFACTS:
            item = by_name[name]
            if not isinstance(item.get("content"), str) or not item["content"].strip():
                raise RuntimeError(f"Planner returned empty content for {name}")
            artifacts.append(Artifact(name, item["content"], str(item.get("kind", "markdown"))))
        self.last_metadata = {"planner": self.name, "model": self.model, "latency_ms": round((time.perf_counter() - started) * 1000, 1), "usage": payload.get("usage", {})}
        return artifacts


def build_with_planner(room: Room, planner: Planner) -> None:
    room._validate_policy()
    room.status = "running"
    room.policy.planner = planner.name
    room.emit("run.started", HUMAN_ACTOR, f"Started a Launch Room for {room.goal}", goal=room.goal)
    room.emit("plan.created", AGENT_ACTOR, "Created a five-artifact launch experiment plan", planner=planner.name)
    for artifact in planner.build(room):
        room.add_artifact(artifact.name, artifact.content, artifact.kind)
    room.emit("planner.completed", AGENT_ACTOR, "Planner returned structured artifacts", **getattr(planner, "last_metadata", {}))
    room.emit("artifacts.generated", AGENT_ACTOR, "Draft artifacts generated within the room policy", tools=list(room.policy.allowed_tools))


def build_launch_artifacts(room: Room) -> None:
    build_with_planner(room, DeterministicPlanner())


def create_launch_room(goal: str, audience: str, constraints: list[str], planner: Planner | None = None) -> Room:
    room = Room(goal=goal, audience=audience, constraints=constraints)
    build_with_planner(room, planner or DeterministicPlanner())
    failures = room.verify()
    if failures:
        raise RuntimeError("Launch Room verification failed: " + "; ".join(failures))
    room.request_approval("Review the experiment artifacts, then approve or redirect the room")
    return room


def planner_from_args(args: argparse.Namespace) -> Planner:
    if args.planner == "deterministic":
        return DeterministicPlanner()
    return OpenAICompatiblePlanner(args.base_url, args.model, os.environ.get(args.api_key_env), args.timeout)


def render_html(room: Room) -> str:
    # Embed data as JSON, then render all user/model-controlled fields with
    # textContent. The inspector is a public artifact and must remain safe
    # when a goal or generated artifact contains HTML-looking text.
    payload = json.dumps(room.to_dict(), separators=(",", ":")).replace("</", "<\\/")
    template = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="description" content="An inspectable Launch Room run with human checkpoints and verification.">
<title>Launch Room</title>
<style>
:root{--bg:#0d1016;--panel:#141923;--panel-2:#181f2c;--line:#283143;--text:#e7edf5;--muted:#8995a8;--blue:#86a9df;--sage:#91c6aa;--sand:#d7b47b;--rose:#d28d92;--shadow:0 20px 60px rgba(0,0,0,.22);--ease:cubic-bezier(.23,1,.32,1)}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 80% -10%,#1c2b43 0,transparent 38%),var(--bg);color:var(--text);font:14px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace}button{font:inherit;color:inherit;cursor:pointer}.shell{max-width:1180px;margin:0 auto;padding:28px 24px 56px}.topbar{display:flex;justify-content:space-between;align-items:center;color:var(--muted);font-size:12px;letter-spacing:.08em;text-transform:uppercase}.brand{display:flex;align-items:center;gap:10px;color:var(--text);font-weight:700}.mark{width:28px;height:28px;border:1px solid var(--blue);border-radius:8px;display:grid;place-items:center;color:var(--blue);box-shadow:0 0 0 5px rgba(134,169,223,.08)}.hero{padding:76px 0 48px;max-width:800px}.eyebrow{color:var(--sage);font-size:11px;letter-spacing:.18em;text-transform:uppercase}.hero h1{font:600 clamp(42px,7vw,82px)/.95 system-ui,-apple-system,sans-serif;letter-spacing:-.065em;margin:16px 0 20px}.lede{color:var(--muted);font-size:16px;max-width:72ch;margin:0}.meta{display:flex;flex-wrap:wrap;gap:10px;margin-top:26px}.pill{border:1px solid var(--line);border-radius:999px;padding:7px 11px;color:var(--muted);background:rgba(20,25,35,.8)}.pill.status{color:var(--sage);border-color:rgba(145,198,170,.38)}.pill.status[data-status=awaiting_approval]{color:var(--sand);border-color:rgba(215,180,123,.4)}.workspace{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(320px,.85fr);gap:18px}.panel{background:linear-gradient(180deg,rgba(24,31,44,.92),rgba(20,25,35,.92));border:1px solid var(--line);border-radius:18px;box-shadow:var(--shadow);overflow:hidden}.panel-head{display:flex;justify-content:space-between;align-items:center;padding:17px 18px;border-bottom:1px solid var(--line)}.panel-title{font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}.filters{display:flex;gap:6px}.filter{border:1px solid transparent;background:transparent;color:var(--muted);border-radius:8px;padding:5px 8px;font-size:11px;transition:color 160ms ease-out,background 160ms ease-out,transform 160ms ease-out}.filter:hover{color:var(--text);background:var(--panel-2)}.filter:active{transform:scale(.97)}.filter.active{color:var(--text);background:#26334a;border-color:#3a4c6b}.list{padding:12px}.artifact-card,.event-card{border:1px solid transparent;border-radius:13px;padding:15px;margin-bottom:9px;animation:reveal 520ms var(--ease) both;animation-delay:var(--delay,0ms);transition:transform 180ms var(--ease),border-color 180ms ease,background 180ms ease}.artifact-card{background:rgba(13,16,22,.45)}.artifact-card:hover,.event-card:hover{transform:translateY(-2px);border-color:#3c4c65;background:rgba(34,44,61,.66)}.artifact-card[hidden]{display:none}.artifact-head{display:flex;align-items:center;justify-content:space-between;gap:12px}.artifact-name{font-weight:700;color:var(--text)}.check{color:var(--sage);font-size:12px}.artifact-card pre{white-space:pre-wrap;word-break:break-word;color:#a9b5c8;font:12px/1.65 ui-monospace,SFMono-Regular,Menlo,monospace;margin:13px 0 0;max-height:230px;overflow:auto}.event-card{display:grid;grid-template-columns:8px 1fr;gap:11px;padding:12px 14px}.event-dot{width:8px;height:8px;border-radius:50%;background:var(--blue);margin-top:6px;box-shadow:0 0 0 5px rgba(134,169,223,.1)}.event-kind{font-size:11px;color:var(--blue);letter-spacing:.08em;text-transform:uppercase}.event-message{color:var(--text);margin-top:3px}.event-meta{color:var(--muted);font-size:11px;margin-top:5px}.empty{padding:22px;color:var(--muted)}.footer{color:var(--muted);font-size:12px;margin-top:22px}.footer code{color:var(--blue)}@keyframes reveal{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:translateY(0)}}@media(max-width:820px){.workspace{grid-template-columns:1fr}.hero{padding-top:58px}}@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:1ms!important;animation-iteration-count:1!important;scroll-behavior:auto!important;transition-duration:1ms!important}}
</style></head><body><div class="shell"><div class="topbar"><div class="brand"><span class="mark">↗</span><span>small software / room</span></div><code id="room-id"></code></div>
<header class="hero"><div class="eyebrow">local · inspectable · human-in-the-loop</div><h1>Launch Room</h1><p class="lede" id="goal"></p><div class="meta"><span class="pill status" id="status"></span><span class="pill" id="artifact-count"></span><span class="pill" id="event-count"></span></div></header>
<main class="workspace"><section class="panel"><div class="panel-head"><h2 class="panel-title">artifacts / deliverables</h2><div class="filters"><button class="filter active" aria-pressed="true" data-filter="all">all</button><button class="filter" aria-pressed="false" data-filter="verified">verified</button><button class="filter" aria-pressed="false" data-filter="pending">pending</button></div></div><div class="list" id="artifacts" aria-live="polite"></div></section><section class="panel"><div class="panel-head"><h2 class="panel-title">event stream / trace</h2><span class="pill">replayable</span></div><div class="list" id="events"></div></section></main><p class="footer">The room stopped at the approval boundary. Run <code>room_runtime.py approve &lt;path&gt;</code> only after a human review.</p></div>
<script>
const room=__ROOM_DATA__;
const $=selector=>document.querySelector(selector);
$('#room-id').textContent=room.room_id;
$('#goal').textContent=room.goal+' · for '+room.audience;
$('#status').textContent=room.status.replaceAll('_',' ');$('#status').dataset.status=room.status;
$('#artifact-count').textContent=room.artifacts.length+' artifacts';$('#event-count').textContent=room.events.length+' events';
function renderArtifacts(filter='all'){
  const list=$('#artifacts');list.replaceChildren();
  const items=room.artifacts.filter(a=>filter==='all'||(filter==='verified'&&a.verified)||(filter==='pending'&&!a.verified));
  if(!items.length){const empty=document.createElement('div');empty.className='empty';empty.textContent='Nothing in this view yet.';list.append(empty);return;}
  items.forEach((artifact,index)=>{const card=document.createElement('article');card.className='artifact-card';card.style.setProperty('--delay',Math.min(index,8)*55+'ms');const head=document.createElement('div');head.className='artifact-head';const name=document.createElement('div');name.className='artifact-name';name.textContent=artifact.name;const check=document.createElement('div');check.className='check';check.textContent=artifact.verified?'✓ verified':'awaiting review';head.append(name,check);const content=document.createElement('pre');content.textContent=artifact.content;card.append(head,content);list.append(card);});
}
function renderEvents(){const list=$('#events');list.replaceChildren();room.events.slice().reverse().forEach((event,index)=>{const card=document.createElement('article');card.className='event-card';card.style.setProperty('--delay',Math.min(index,8)*45+'ms');const dot=document.createElement('div');dot.className='event-dot';const body=document.createElement('div');const kind=document.createElement('div');kind.className='event-kind';kind.textContent=event.kind;const message=document.createElement('div');message.className='event-message';message.textContent=event.message;const meta=document.createElement('div');meta.className='event-meta';meta.textContent=event.actor+' · '+new Date(event.timestamp).toLocaleString();body.append(kind,message,meta);card.append(dot,body);list.append(card);});}
renderArtifacts();renderEvents();document.querySelectorAll('[data-filter]').forEach(button=>button.addEventListener('click',()=>{document.querySelectorAll('[data-filter]').forEach(item=>{item.classList.remove('active');item.setAttribute('aria-pressed','false');});button.classList.add('active');button.setAttribute('aria-pressed','true');renderArtifacts(button.dataset.filter);}));
</script></body></html>"""
    return template.replace("__ROOM_DATA__", payload)


def main() -> None:
    parser = argparse.ArgumentParser(description="Small Software Room — controlled agent workflow runtime")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_planner_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--planner", choices=("deterministic", "openai-compatible"), default="deterministic")
        command.add_argument("--base-url", default=os.environ.get("ROOM_BASE_URL", "https://api.openai.com/v1"))
        command.add_argument("--model", default=os.environ.get("ROOM_MODEL", "gpt-4o-mini"))
        command.add_argument("--api-key-env", default="ROOM_API_KEY")
        command.add_argument("--timeout", type=float, default=60.0)

    demo = sub.add_parser("demo", help="run the deterministic Launch Room demo")
    demo.add_argument("--out", type=Path, default=Path("demo-out"))
    demo.add_argument("--goal", default="validate a focused launch experiment")
    demo.add_argument("--audience", default="solo founders and small creator teams")
    demo.add_argument("--constraint", action="append", default=[])
    demo.add_argument("--approve", action="store_true", help="explicitly approve after generating the room")
    add_planner_options(demo)
    create = sub.add_parser("create", help="create a room with a deterministic or model-backed planner")
    create.add_argument("--goal", required=True)
    create.add_argument("--audience", required=True)
    create.add_argument("--constraint", action="append", default=[])
    create.add_argument("--out", type=Path, required=True)
    create.add_argument("--approve", action="store_true")
    add_planner_options(create)
    inspect = sub.add_parser("inspect", help="inspect a saved room")
    inspect.add_argument("path", type=Path)
    redirect = sub.add_parser("redirect", help="record a human instruction on a saved room")
    redirect.add_argument("path", type=Path)
    redirect.add_argument("instruction")
    add_planner_options(redirect)
    approve = sub.add_parser("approve", help="record explicit human approval on a saved room")
    approve.add_argument("path", type=Path)
    cancel = sub.add_parser("cancel", help="cancel a saved room")
    cancel.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command in {"demo", "create"}:
        room = create_launch_room(args.goal, args.audience, args.constraint, planner_from_args(args))
        if args.approve:
            room.approve()
        room.save(args.out)
        print(f"Saved {room.room_id} ({room.status}) to {args.out}")
        print(f"Open {args.out / 'index.html'} to inspect the event stream.")
    elif args.command == "inspect":
        room = load_room(args.path)
        print(f"{room.room_id} — {room.status}")
        print(room.goal)
        print(f"{len(room.artifacts)} artifacts · {len(room.events)} events · {len(room.experiences)} experiences")
    elif args.command == "redirect":
        room = load_room(args.path)
        room.redirect(args.instruction, planner_from_args(args))
        room.save(args.path)
        print(f"Recorded redirect on {room.room_id}")
    elif args.command == "approve":
        room = load_room(args.path)
        room.approve()
        room.save(args.path)
        print(f"Approved {room.room_id} ({room.status})")
    else:
        room = load_room(args.path)
        room.cancel()
        room.save(args.path)
        print(f"Cancelled {room.room_id} ({room.status})")


if __name__ == "__main__":
    main()
