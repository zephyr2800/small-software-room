"""A tiny, inspectable runtime for human-controlled agent rooms.

The demo is deterministic on purpose: it makes the product surface testable
without requiring an API key. Replace ``build_launch_artifacts`` with a model
adapter when connecting a real agent.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol


REQUIRED_ARTIFACTS = (
    "hypothesis.md",
    "research-plan.md",
    "landing-page.md",
    "distribution-drafts.md",
    "success-criteria.md",
)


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


def event_digest(event: Event) -> str:
    payload = {
        "sequence": event.sequence,
        "kind": event.kind,
        "actor": event.actor,
        "message": event.message,
        "data": event.data,
        "timestamp": event.timestamp,
        "prev_hash": event.prev_hash,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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

    def emit(self, kind: str, actor: str, message: str, **data: Any) -> None:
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

    def authorize(self, action: str, role: str) -> None:
        role_sets = {
            "redirect": self.policy.redirect_roles,
            "approve": self.policy.approval_roles,
            "cancel": self.policy.cancellation_roles,
        }
        allowed = role_sets[action]
        if role not in allowed:
            raise PermissionError(f"Role {role!r} cannot {action}; allowed roles: {', '.join(allowed)}")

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

    def add_artifact(self, name: str, content: str, kind: str = "markdown") -> None:
        self.artifacts.append(Artifact(name=name, content=content, kind=kind))
        self.emit("artifact.created", "agent", f"Created {name}", artifact=name)

    def verify(self) -> list[str]:
        required = {"hypothesis.md", "research-plan.md", "landing-page.md", "distribution-drafts.md", "success-criteria.md"}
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
            self.emit("verification.passed", "verifier", "All required artifacts passed verification", checks=len(required))
        else:
            self.emit("verification.failed", "verifier", "; ".join(checks), failures=checks)
        return checks

    def request_approval(self, reason: str) -> None:
        self.status = "awaiting_approval"
        self.emit("approval.requested", "agent", reason, room_id=self.room_id)

    def approve(self, actor: str = "human", role: str = "owner") -> None:
        self.authorize("approve", role)
        if self.status != "awaiting_approval":
            raise RuntimeError(f"Room is not awaiting approval: {self.status}")
        failures = self.verify()
        if failures:
            raise RuntimeError("Cannot approve an unverified room: " + "; ".join(failures))
        self.status = "completed"
        self.experiences.append({
            "context": self.goal,
            "action": "Generated and reviewed a launch experiment",
            "outcome": "Approved by the human operator",
            "lesson": "Keep the launch experiment narrow and measurable",
        })
        self.emit("approval.granted", actor, "Human approved the launch experiment", role=role)
        self.emit("run.completed", "room", "Launch Room completed")

    def redirect(self, instruction: str, planner: "Planner | None" = None, actor: str = "human", role: str = "owner") -> None:
        self.authorize("redirect", role)
        if self.status not in {"awaiting_approval", "running"}:
            raise RuntimeError(f"Room cannot be redirected from status: {self.status}")
        self.policy.last_instruction = instruction
        self.emit("human.redirected", actor, instruction, instruction=instruction, role=role)
        self.artifacts.clear()
        build_with_planner(self, planner or DeterministicPlanner())
        failures = self.verify()
        if failures:
            raise RuntimeError("Redirected room verification failed: " + "; ".join(failures))
        self.request_approval("Review the revised artifacts, then approve or redirect the room")

    def cancel(self, actor: str = "human", role: str = "owner") -> None:
        self.authorize("cancel", role)
        if self.status == "completed":
            raise RuntimeError("Completed rooms cannot be cancelled")
        self.status = "cancelled"
        self.emit("run.cancelled", actor, "Human cancelled the room", role=role)

    def to_dict(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "goal": self.goal,
            "audience": self.audience,
            "constraints": self.constraints,
            "status": self.status,
            "policy": asdict(self.policy),
            "events": [asdict(event) for event in self.events],
            "artifacts": [asdict(artifact) for artifact in self.artifacts],
            "experiences": self.experiences,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Room":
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
        raw_events = data.get("events", [])
        legacy_unsealed = bool(raw_events) and all(not event.get("hash") for event in raw_events)
        events = [Event(**event) for event in raw_events]
        if legacy_unsealed:
            for sequence, event in enumerate(events, start=1):
                event.sequence = sequence
                event.prev_hash = events[sequence - 2].hash if sequence > 1 else ""
                event.hash = event_digest(event)
        return cls(
            goal=str(data["goal"]),
            audience=str(data["audience"]),
            constraints=[str(item) for item in data.get("constraints", [])],
            room_id=str(data["room_id"]),
            status=str(data.get("status", "created")),
            policy=policy,
            events=events,
            artifacts=[Artifact(**artifact) for artifact in data.get("artifacts", [])],
            experiences=[dict(experience) for experience in data.get("experiences", [])],
        )

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        artifact_dir = out_dir / "artifacts"
        artifact_dir.mkdir(exist_ok=True)
        for artifact in self.artifacts:
            (artifact_dir / artifact.name).write_text(artifact.content, encoding="utf-8")
        (out_dir / "room.json").write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        (out_dir / "index.html").write_text(render_html(self), encoding="utf-8")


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
    room.status = "running"
    room.policy.planner = planner.name
    room.emit("run.started", "human", f"Started a Launch Room for {room.goal}", goal=room.goal)
    room.emit("plan.created", "agent", "Created a five-artifact launch experiment plan", planner=planner.name)
    for artifact in planner.build(room):
        room.add_artifact(artifact.name, artifact.content, artifact.kind)
    room.emit("planner.completed", "agent", "Planner returned structured artifacts", **getattr(planner, "last_metadata", {}))
    room.emit("artifacts.generated", "agent", "Draft artifacts generated within the room policy", tools=room.policy.allowed_tools)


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


def load_room(path: Path, verify_integrity: bool = True) -> Room:
    room = Room.from_dict(json.loads((path / "room.json").read_text(encoding="utf-8")))
    if verify_integrity:
        failures = room.audit()
        if failures:
            raise RuntimeError("Room audit failed: " + "; ".join(failures))
    return room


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

    def add_control_options(command: argparse.ArgumentParser) -> None:
        command.add_argument("--actor", default="human", help="stable actor identifier recorded in the audit stream")
        command.add_argument("--role", default="owner", help="policy role used for this control action")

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
    add_control_options(redirect)
    approve = sub.add_parser("approve", help="record explicit human approval on a saved room")
    approve.add_argument("path", type=Path)
    add_control_options(approve)
    cancel = sub.add_parser("cancel", help="cancel a saved room")
    cancel.add_argument("path", type=Path)
    add_control_options(cancel)
    audit = sub.add_parser("audit", help="verify the tamper-evident event stream")
    audit.add_argument("path", type=Path)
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
        room.redirect(args.instruction, planner_from_args(args), args.actor, args.role)
        room.save(args.path)
        print(f"Recorded redirect on {room.room_id}")
    elif args.command == "approve":
        room = load_room(args.path)
        room.approve(args.actor, args.role)
        room.save(args.path)
        print(f"Approved {room.room_id} ({room.status})")
    elif args.command == "audit":
        room = load_room(args.path, verify_integrity=False)
        failures = room.audit()
        if failures:
            print("AUDIT FAILED")
            print("\n".join(failures))
            raise SystemExit(1)
        print(f"Audit passed: {len(room.events)} events in {room.room_id}")
    else:
        room = load_room(args.path)
        room.cancel(args.actor, args.role)
        room.save(args.path)
        print(f"Cancelled {room.room_id} ({room.status})")


if __name__ == "__main__":
    main()
