# Changelog

## 0.1.0 — 2026-07-26

- Added the deterministic Launch Room workflow.
- Added durable room/event/artifact state.
- Added human redirect, approval, cancellation, and verification controls.
- Added a standalone HTML inspection view.
- Added an explicit approve/redirect/cancel CLI flow.
- Hardened the inspector against user/model-controlled HTML.
- Added staged reveals and reduced-motion support to the inspection view.
- Redirects now rebuild artifacts and approval re-runs verification.
- Added a safe, portable demo wrapper and accessibility state for filters.
- Added an OpenAI-compatible structured planner with model/latency/usage trace metadata while preserving human approval.
- Added hash-chained event auditing and explicit actor/role policy controls for human decisions.
