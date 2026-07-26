"""A tiny, inspectable runtime for human-controlled agent rooms.

The demo is deterministic on purpose: it makes the product surface testable
without requiring an API key. Replace ``build_launch_artifacts`` with a model
adapter when connecting a real agent.
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any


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
        self.events.append(Event(kind=kind, actor=actor, message=message, data=data))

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

    def approve(self) -> None:
        if self.status != "awaiting_approval":
            raise RuntimeError(f"Room is not awaiting approval: {self.status}")
        self.status = "completed"
        self.experiences.append({
            "context": self.goal,
            "action": "Generated and reviewed a launch experiment",
            "outcome": "Approved by the human operator",
            "lesson": "Keep the launch experiment narrow and measurable",
        })
        self.emit("approval.granted", "human", "Human approved the launch experiment")
        self.emit("run.completed", "room", "Launch Room completed")

    def redirect(self, instruction: str) -> None:
        if self.status not in {"awaiting_approval", "running"}:
            raise RuntimeError(f"Room cannot be redirected from status: {self.status}")
        self.policy.last_instruction = instruction
        self.emit("human.redirected", "human", instruction, instruction=instruction)

    def cancel(self) -> None:
        if self.status == "completed":
            raise RuntimeError("Completed rooms cannot be cancelled")
        self.status = "cancelled"
        self.emit("run.cancelled", "human", "Human cancelled the room")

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

    def save(self, out_dir: Path) -> None:
        out_dir.mkdir(parents=True, exist_ok=True)
        artifact_dir = out_dir / "artifacts"
        artifact_dir.mkdir(exist_ok=True)
        for artifact in self.artifacts:
            (artifact_dir / artifact.name).write_text(artifact.content, encoding="utf-8")
        (out_dir / "room.json").write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        (out_dir / "index.html").write_text(render_html(self), encoding="utf-8")


def build_launch_artifacts(room: Room) -> None:
    room.status = "running"
    room.emit("run.started", "human", f"Started a Launch Room for {room.goal}", goal=room.goal)
    room.emit("plan.created", "agent", "Created a five-artifact launch experiment plan")
    constraints = "\n".join(f"- {item}" for item in room.constraints) or "- Keep the experiment small and measurable"
    room.add_artifact("hypothesis.md", f"# Launch hypothesis\n\nIf we build **{room.goal}** for **{room.audience}**, they will take a measurable first action.\n\n## Constraints\n{constraints}\n")
    room.add_artifact("research-plan.md", f"# Research plan\n\n1. Find five people who match: **{room.audience}**.\n2. Ask what they do today and what makes it painful.\n3. Show the smallest version of **{room.goal}**.\n4. Record objections and willingness to try.\n\n## Evidence rule\nDo not call the hypothesis validated until three people complete the first action.\n")
    room.add_artifact("landing-page.md", f"# {room.goal.title()}\n\nA focused way for {room.audience.lower()} to make progress without adding another complicated system.\n\n## The promise\nGet from the current painful workflow to a measurable next step in one session.\n\n## Call to action\nJoin the first experiment and tell us what you would replace.\n")
    room.add_artifact("distribution-drafts.md", f"# Distribution drafts\n\n## X post 1 — problem\nWhat do {room.audience.lower()} do today when they need to solve: {room.goal}? I am testing a smaller, more controlled workflow. What is the most annoying part?\n\n## X post 2 — demo\nI gave an agent one messy launch goal. It produced a hypothesis, research plan, landing page, and verification trace—then stopped for approval.\n\n## X post 3 — invitation\nI am looking for five {room.audience.lower()} to try this launch experiment. The room is open source and every decision is inspectable.\n")
    room.add_artifact("success-criteria.md", "# Success criteria\n\n- 5 qualified people see the experiment\n- 3 complete the first action\n- 1 asks to use the workflow again\n- Every generated artifact passes a human review checkpoint\n")
    room.emit("tool.completed", "agent", "Draft tools completed within the room policy", tools=room.policy.allowed_tools)


def create_launch_room(goal: str, audience: str, constraints: list[str]) -> Room:
    room = Room(goal=goal, audience=audience, constraints=constraints)
    build_launch_artifacts(room)
    failures = room.verify()
    if failures:
        raise RuntimeError("Launch Room verification failed: " + "; ".join(failures))
    room.request_approval("Review the experiment artifacts, then approve or redirect the room")
    return room


def render_html(room: Room) -> str:
    payload = json.dumps(room.to_dict(), indent=2).replace("</", "<\\/")
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>Launch Room {escape(room.room_id)}</title>
<style>body{{font:16px system-ui;max-width:980px;margin:40px auto;padding:0 20px;color:#202124}}.pill{{padding:4px 10px;border-radius:999px;background:#e8f0fe}}.grid{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}article{{border:1px solid #ddd;border-radius:12px;padding:16px;white-space:pre-wrap}}code{{font-size:12px}}</style>
</head><body><h1>Launch Room</h1><p><span class="pill" id="status"></span> <code>{escape(room.room_id)}</code></p><p id="goal"></p><div class="grid"><section><h2>Artifacts</h2><div id="artifacts"></div></section><section><h2>Event stream</h2><div id="events"></div></section></div>
<script>const room={payload};document.querySelector('#status').textContent=room.status;document.querySelector('#goal').textContent=room.goal+' for '+room.audience;document.querySelector('#artifacts').innerHTML=room.artifacts.map(a=>`<article><h3>${{a.name}} ${{a.verified?'✓':''}}</h3>${{a.content}}</article>`).join('');document.querySelector('#events').innerHTML=room.events.map(e=>`<article><b>${{e.kind}}</b><br>${{e.message}}</article>`).join('');</script></body></html>"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Small Software Room — controlled agent workflow demo")
    sub = parser.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo", help="run the deterministic Launch Room demo")
    demo.add_argument("--out", type=Path, default=Path("demo-out"))
    demo.add_argument("--goal", default="validate a focused launch experiment")
    demo.add_argument("--audience", default="solo founders and small creator teams")
    demo.add_argument("--constraint", action="append", default=[])
    inspect = sub.add_parser("inspect", help="inspect a saved room")
    inspect.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "demo":
        room = create_launch_room(args.goal, args.audience, args.constraint)
        room.redirect("Keep the experiment concrete and make the first action easy to measure.")
        room.approve()
        room.save(args.out)
        print(f"Saved {room.room_id} ({room.status}) to {args.out}")
        print(f"Open {args.out / 'index.html'} to inspect the event stream.")
    else:
        data = json.loads((args.path / "room.json").read_text(encoding="utf-8"))
        print(f"{data['room_id']} — {data['status']}")
        print(data["goal"])
        print(f"{len(data['artifacts'])} artifacts · {len(data['events'])} events · {len(data['experiences'])} experiences")


if __name__ == "__main__":
    main()
