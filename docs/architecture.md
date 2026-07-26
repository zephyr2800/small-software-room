# Small Software Room architecture

Small Software Room is a deliberately small control protocol for an agent that builds a workflow-specific app. The demo is useful without a model because the boundary between planning, verification, and approval is explicit.

```mermaid
flowchart LR
  G[Goal + audience + constraints] --> P[Planner]
  P --> A[Inspectable artifacts]
  A --> V[Verifier]
  V --> H{Human decision}
  H -->|redirect| P
  H -->|approve| D[Completed room]
  H -->|cancel| X[Cancelled room]
  A --> E[Event stream]
  E --> I[HTML inspector]
```

## State contract

`room.json` is the source of truth. It contains the goal, current status, artifacts, event stream, tool policy, and experience records. Every control changes state by appending an event, so a future multiplayer client can subscribe without inventing a second protocol.

| Boundary | What is recorded | Why it matters |
| --- | --- | --- |
| Plan | goal, audience, constraints | makes the task inspectable |
| Build | artifact kind, content, status | shows what the agent actually made |
| Verify | checks and failures | separates “generated” from “ready” |
| Decide | redirect, approve, cancel | keeps authority with a person; approval re-verifies |

## Deliberate limits

The deterministic planner is the offline fallback. The OpenAI-compatible planner returns the same five artifact types as structured JSON and records model, latency, and usage metadata in `planner.completed`. A redirect can invoke the selected planner again, but every run still returns to the approval boundary. The room never executes generated code or tools directly; deployment and tool adapters remain explicit product integrations.
