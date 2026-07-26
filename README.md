# Small Software Room

<p align="center"><img src="assets/mark.svg" width="96" alt="Small Software Room mark"></p>

<p align="center"><strong>Build a small, workflow-specific app with an agent while keeping every decision visible.</strong><br>Local-first · inspectable · human-in-the-loop</p>

<p align="center"><a href="https://github.com/zephyr2800/small-software-room/actions/workflows/ci.yml"><img src="https://github.com/zephyr2800/small-software-room/actions/workflows/ci.yml/badge.svg" alt="CI"></a> <img src="https://img.shields.io/badge/tests-5%20passing-91c6aa?style=flat-square" alt="5 tests passing"> <img src="https://img.shields.io/badge/local--first-86a9df?style=flat-square" alt="local first"></p>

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

The demo has no API key and no cloud dependency. The room protocol, event stream, approval boundary, and verification loop are useful before connecting a real model.

## What is here

- durable room state in `room.json`
- human redirect, approval, and cancellation controls
- explicit tool policy
- replayable event stream
- artifact verification
- experience records for a future personal/company memory adapter
- a standalone HTML inspection view
- staged artifact and event reveals with reduced-motion support

The protocol and state boundaries are documented in [`docs/architecture.md`](docs/architecture.md). The visual inspector is deliberately a product surface, not a debug dump: it shows what was made, what passed, and where a person must decide.

## Why it exists

Agents are becoming capable, but products still hide the work or give people a coarse prompt box. A room makes the agent’s actions, checkpoints, tools, artifacts, and corrections visible. The next step is a model adapter; the control surface should remain the same.

## X launch draft

> I built a tiny open-source “Small Software Room.” Give it one messy launch goal and it creates a hypothesis, research plan, landing page, distribution drafts, and success criteria—then actually stops at a human approval boundary. Every event and verification check is inspectable.
>
> https://github.com/zephyr2800/small-software-room

## Roadmap

1. Model adapter with streamed tool calls.
2. Shared browser session for multiple humans.
3. Engram-compatible experience memory.
4. Secure deployment for private team rooms.
