# Small Software Room

<p align="center"><img src="assets/mark.svg" width="96" alt="Small Software Room mark"></p>

<p align="center"><strong>Build a small, workflow-specific app with an agent while keeping every decision visible.</strong><br>Local-first · inspectable · human-in-the-loop</p>

<p align="center"><a href="https://github.com/zephyr2800/small-software-room/actions/workflows/ci.yml"><img src="https://github.com/zephyr2800/small-software-room/actions/workflows/ci.yml/badge.svg" alt="CI"></a> <img src="https://img.shields.io/badge/tests-6%20passing-91c6aa?style=flat-square" alt="6 tests passing"> <img src="https://img.shields.io/badge/local--first-86a9df?style=flat-square" alt="local first"></p>

An inspectable, human-controlled agent room for building a workflow-specific app. It is a tiny reference implementation of YC’s **A Cloud for Small Software** and **Multiplayer AI** ideas.

The first example is **Launch Room**: give it a product idea, audience, and constraints; it creates a launch experiment, records every event, verifies its artifacts, and pauses for human approval.

```mermaid
flowchart LR
  Goal --> Build[Build artifacts] --> Verify --> Decide{Human decision}
  Decide -->|redirect| Build
  Decide -->|approve| Done[Ship-ready room]
```

## Try it

```bash
python3 room_runtime.py demo --out demo-out
open demo-out/index.html
python3 room_runtime.py inspect demo-out
python3 -m unittest discover -s tests -v
```

The demo intentionally stops at `awaiting_approval`. After reading the artifacts, record the human decision explicitly:

```bash
python3 room_runtime.py redirect demo-out "Make the first action measurable in one session"
python3 room_runtime.py approve demo-out
```

`redirect` rebuilds the artifacts with the instruction recorded in the room. `approve` runs the verifier again before it can mark the room complete.

Controls accept `--actor` and `--role`, so a team can record who redirected,
approved, or cancelled a room and apply the policy’s allowed role lists:

```bash
python3 room_runtime.py approve demo-out --actor alice --role approver
python3 room_runtime.py audit demo-out
```

The event stream is hash-chained and every mutating command checks it before
changing the room. This makes accidental or post-hoc edits visible. The role
check is an auditable policy boundary; production deployments should connect it
to their identity provider rather than treating a CLI role flag as
authentication.

The demo has no API key and no cloud dependency. The room protocol, event stream, approval boundary, and verification loop are useful before connecting a real model.

## Run a real planner

The same approval-controlled room can call an OpenAI-compatible model endpoint. The planner is constrained to return the five declared artifacts as JSON; the room verifies them and still stops for a human decision:

```bash
export ROOM_API_KEY=your-key
python3 room_runtime.py create \
  --goal "turn support tickets into a weekly product feedback loop" \
  --audience "product teams" \
  --constraint "do not expose customer data" \
  --planner openai-compatible \
  --model gpt-4o-mini \
  --out product-room
open product-room/index.html
```

Set `ROOM_BASE_URL` for a self-hosted `/v1/chat/completions` endpoint. The room records planner model, latency, and usage metadata in the event stream; API keys are never persisted.

## What is here

- durable room state in `room.json`
- human redirect, approval, and cancellation controls
- explicit tool policy
- replayable event stream
- tamper-evident, hash-chained event stream
- auditable actor and role controls for redirect, approval, and cancellation
- artifact verification
- experience records for a personal/company memory adapter
- a standalone HTML inspection view
- staged artifact and event reveals with reduced-motion support

The protocol and state boundaries are documented in [`docs/architecture.md`](docs/architecture.md). The visual inspector is deliberately a product surface, not a debug dump: it shows what was made, what passed, and where a person must decide.

For a concrete buyer/pilot workflow, see [`docs/pilot.md`](docs/pilot.md).

## Why it exists

Agents are becoming capable, but products still hide the work or give people a coarse prompt box. A room makes the agent’s actions, checkpoints, tools, artifacts, and corrections visible. The product boundary is the room protocol: model adapters can improve planning while the control surface, verifier, event stream, and human approval boundary remain the same.

## X launch draft

> Small Software Room is an approval-controlled workspace for model-backed product workflows. Teams give it a goal, audience, and constraints; it returns structured artifacts, records model/usage trace data, verifies the run, and stops for a human decision before external action. Self-host it or run the deterministic planner locally.
>
> https://github.com/zephyr2800/small-software-room

## Roadmap

1. Explicit tool adapters with streamed, replayable calls.
2. Shared browser session for multiple humans.
3. Engram-compatible experience memory.
4. Secure deployment for private team rooms.
