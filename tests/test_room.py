import tempfile
import unittest
from pathlib import Path

from room_runtime import create_launch_room


class RoomTests(unittest.TestCase):
    def test_launch_room_is_verified_and_waits_for_human(self):
        room = create_launch_room("validate an idea", "independent builders", ["no paid ads"])
        self.assertEqual(room.status, "awaiting_approval")
        self.assertEqual(len(room.artifacts), 5)
        self.assertTrue(all(artifact.verified for artifact in room.artifacts))
        self.assertTrue(any(event.kind == "approval.requested" for event in room.events))

    def test_redirect_and_approval_complete_the_run(self):
        room = create_launch_room("test a workflow", "small teams", [])
        room.redirect("Use a single measurable success criterion")
        room.approve()
        self.assertEqual(room.status, "completed")
        self.assertEqual(room.policy.last_instruction, "Use a single measurable success criterion")
        self.assertTrue(any(event.kind == "run.completed" for event in room.events))

    def test_save_creates_inspectable_bundle(self):
        room = create_launch_room("ship a demo", "open source builders", [])
        with tempfile.TemporaryDirectory() as directory:
            room.save(Path(directory))
            self.assertTrue((Path(directory) / "room.json").exists())
            self.assertTrue((Path(directory) / "index.html").exists())
            self.assertTrue((Path(directory) / "artifacts" / "hypothesis.md").exists())


if __name__ == "__main__":
    unittest.main()
