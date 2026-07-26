# Launch test: Small Software Room

## Who should try it

Solo founders, product builders, and small creator teams who want an agent to prepare a launch experiment without hiding the decisions or taking irreversible actions.

## Five-minute test

```bash
python3 room_runtime.py demo --out /tmp/room-user-test
# macOS: open /tmp/room-user-test/index.html
python3 room_runtime.py redirect /tmp/room-user-test "Make the first action measurable in one session"
python3 room_runtime.py approve /tmp/room-user-test
# Any platform: instead of `open`, run this as a separate command and visit http://localhost:8000
# python3 -m http.server 8000 --directory /tmp/room-user-test
```

Inspect the event stream and answer:

1. Could you tell what the agent did and what it did not do before approval?
2. Did the artifact/event reveal motion help you understand the run, or distract from it?
3. Where would you want a human approval checkpoint in your own workflow?
4. What artifact would make this useful enough to run twice a week?

Please open a GitHub issue with your workflow, the missing control, and whether you would trust a real model adapter to draft the artifact.

## Known limits

The included workflow is deterministic and does not call a model or deploy arbitrary code. That is the point of the first test: validate the room and control surface before adding autonomy.
