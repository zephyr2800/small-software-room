# Security policy

The deterministic local planner does not contact external services. The optional model planner sends the room goal, audience, constraints, and latest human direction to the configured endpoint; keep sensitive customer data out of prompts. Generated content is validated as declared artifacts, never executed as code, and the room always requires explicit human approval.

Please do not disclose security issues in a public issue. Open a private GitHub security advisory or contact the repository owner through GitHub with reproduction steps and impact.

The room’s event chain detects edits to persisted room history, but it does not
provide cryptographic identity for the actor string supplied to the CLI. A
deployment that needs access control must authenticate users externally and
map verified identities to the room’s policy roles.
