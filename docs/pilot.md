# Small Software Room pilot brief

## Best first customer

Product, operations, and innovation teams that want model help inside a
workflow-specific workspace but need every artifact, correction, and approval
visible to a person before external action.

## What the pilot delivers

The team runs one private Launch Room workflow with a real goal, audience, and
constraints. The room produces structured artifacts, a replayable event stream,
verification results, actor/role decision records, and a tamper-evident room
bundle that can be reviewed in a browser.

## Two-week pilot

1. Choose one recurring workflow where a person currently assembles a brief or
   decision packet by hand.
2. Define the required artifacts, allowed tools, and approval roles.
3. Run deterministic planning first, then compare an OpenAI-compatible planner
   while keeping the same verifier and approval boundary.
4. Have two people redirect and approve separate runs; inspect the audit chain.
5. Measure time to a reviewable packet, redirect count, artifact acceptance,
   and any action a reviewer expected the room to block.

Success means the workflow reaches a useful review packet faster while the team
can explain exactly what the model did, what it did not do, and who approved it.

## Pilot scorecard

Measure time-to-reviewable-packet, redirect count, artifact acceptance rate,
verification failure rate, approval rate, replay fidelity, and blocked unsafe
actions. A successful pilot has no unexplained actor/role decision and no
integrity mismatch after export, reload, or concurrent-write tests.

## Trust boundary

The default runtime is local and does not execute generated code or tools. A
model planner receives the goal, audience, constraints, and human direction at
the configured endpoint; credentials are not persisted. The actor/role policy
is a local audit boundary and must be connected to an identity provider in a
hosted deployment.

## Commercial path

The open-source room is the control protocol. A paid engagement can package a
workflow-specific artifact contract, private deployment, identity integration,
and explicit tool adapters without weakening the approval boundary.

## Ready-to-post X copy

AI workflows need a room, not a prompt box.

Small Software Room gives a team structured artifacts, a replayable event trace,
verification, and hash-chained actor/role decisions—then stops for human
approval before external action. Run it locally or connect your model endpoint.

https://github.com/zephyr2800/small-software-room
