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
| Decide | redirect, approve, cancel | keeps authority with a person; approval re-verifies and records actor/role |

## Deliberate limits

The deterministic planner is the offline fallback. The OpenAI-compatible planner returns the same five artifact types as structured JSON and records model, latency, and usage metadata in `planner.completed`. A redirect can invoke the selected planner again, but every run still returns to the approval boundary. The room never executes generated code or tools directly; deployment and tool adapters remain explicit product integrations.

## Audit and decision policy

Every event has a sequence number, previous-event hash, and SHA-256 digest over
its immutable fields. `room_runtime.py audit PATH` verifies the chain, and normal
inspect/redirect/approve/cancel operations refuse to operate on a failed chain.
Older unsealed rooms are sealed when first loaded so they can enter the same
protocol without losing their timestamps or event data.

Decision controls carry an actor identifier and role. By default, owners and
builders may redirect, while owners and approvers may approve or cancel. These
are policy records and local enforcement, not identity-provider authentication;
a hosted deployment must authenticate the actor before invoking the runtime.
