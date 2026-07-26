import tempfile
import unittest
from pathlib import Path

from room_runtime import create_launch_room, render_html


class RoomTests(unittest.TestCase):
    def test_launch_room_is_verified_and_waits_for_human(self):
        room = create_launch_room("validate an idea", "independent builders", ["no paid ads"])
        self.assertEqual(room.status, "awaiting_approval")
        self.assertEqual(len(room.artifacts), 5)
        self.assertTrue(all(artifact.verified for artifact in room.artifacts))
        self.assertTrue(any(event.kind == "approval.requested" for event in room.events))

    def test_redirect_and_approval_complete_the_run(self):
        room = create_launch_room("test a workflow", "small teams", [])
        before = [artifact.content for artifact in room.artifacts]
        room.redirect("Use a single measurable success criterion")
        self.assertNotEqual(before, [artifact.content for artifact in room.artifacts])
        self.assertEqual(room.status, "awaiting_approval")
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

    def test_inspector_renders_untrusted_content_as_text(self):
        room = create_launch_room("<img src=x onerror=alert(1)>", "builders", [])
        html = render_html(room)
        self.assertNotIn("innerHTML", html)
        self.assertIn("textContent", html)
        self.assertNotIn("</script><img", html)

    def test_approval_rechecks_artifacts(self):
        room = create_launch_room("validate an idea", "builders", [])
        room.artifacts[0].verified = False
        room.approve()
        self.assertTrue(all(artifact.verified for artifact in room.artifacts))

    def test_room_round_trips_before_explicit_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            room = create_launch_room("validate a launch", "builders", [])
            room.save(path)
            from room_runtime import load_room
            restored = load_room(path)
            self.assertEqual(restored.status, "awaiting_approval")
            restored.approve()
            self.assertEqual(restored.status, "completed")


if __name__ == "__main__":
    unittest.main()
