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

The current planner is deterministic and produces launch artifacts for one example workflow. A redirect records the instruction, rebuilds the artifacts, and returns the room to the approval boundary. It does not claim to be a general autonomous product builder. The next adapter can replace the planner while preserving the state file, event names, verifier, and approval boundary.
