# Small Software Room

An inspectable, human-controlled agent room for building a workflow-specific app. It is a tiny reference implementation of YC’s **A Cloud for Small Software** and **Multiplayer AI** ideas.

The first example is **Launch Room**: give it a product idea, audience, and constraints; it creates a launch experiment, records every event, verifies its artifacts, and pauses for human approval.

## Try it

```bash
python3 room_runtime.py demo --out demo-out
open demo-out/index.html
python3 room_runtime.py inspect demo-out
python3 -m unittest discover -s tests -v
```

The demo has no API key and no cloud dependency. That is intentional: the room protocol, event stream, approval boundary, and verification loop are useful before connecting a real model.

## What is here

- durable room state in `room.json`
- human redirect, approval, and cancellation controls
- explicit tool policy
- replayable event stream
- artifact verification
- experience records for a future personal/company memory adapter
- a standalone HTML inspection view

## Why it exists

Agents are becoming capable, but products still hide the work or give people a coarse prompt box. A room makes the agent’s actions, checkpoints, tools, artifacts, and corrections visible. The next step is a model adapter; the control surface should remain the same.

## X launch draft

> I built a tiny open-source “Small Software Room.” Give it one messy launch goal and it creates a hypothesis, research plan, landing page, distribution drafts, and success criteria—then pauses for human approval. Every event and verification check is inspectable.
>
> https://github.com/zephyr2800/small-software-room

## Roadmap

1. Model adapter with streamed tool calls.
2. Shared browser session for multiple humans.
3. Engram-compatible experience memory.
4. Secure deployment for private team rooms.
