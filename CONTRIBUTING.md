# Contributing

Thanks for helping make agent rooms more inspectable and useful.

1. Create a focused branch from `main`.
2. Keep changes small enough to explain in one paragraph.
3. Add or update a deterministic test for behavior changes.
4. Run `python -m unittest discover -s tests -v` and `python room_runtime.py demo --out /tmp/room-demo`.
5. Open a pull request with the user problem, behavior change, and verification output.

For new agent integrations, preserve the room event stream, approval boundary, and verifier. A model adapter should not make the control surface less inspectable; include model, latency, and usage metadata without persisting credentials.
