import tempfile
import unittest
import json
from unittest.mock import patch
from pathlib import Path

from room_runtime import (
    AuthorizationError,
    ConcurrentWriteError,
    LegacyRoomError,
    Room,
    RoomIntegrityError,
    RoomPolicy,
    OpenAICompatiblePlanner,
    build_with_planner,
    create_launch_room,
    load_room,
    migrate_legacy_room,
    render_html,
)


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

    def test_event_stream_is_tamper_evident(self):
        room = create_launch_room("validate an idea", "builders", [])
        self.assertEqual(room.audit(), [])
        room.events[0].message = "rewritten after the fact"
        self.assertTrue(room.audit())

    def test_control_roles_are_explicit_and_recorded(self):
        room = create_launch_room("validate an idea", "builders", [])
        with self.assertRaises(PermissionError):
            room.approve(actor="reviewer-1", role="observer")
        room.approve(actor="reviewer-1", role="approver")
        approval = next(event for event in room.events if event.kind == "approval.granted")
        self.assertEqual(approval.actor, "reviewer-1")
        self.assertEqual(approval.data["role"], "approver")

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

    def test_model_planner_returns_verified_structured_artifacts_with_metadata(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self):
                artifacts = [
                    {"name": "hypothesis.md", "content": "# Hypothesis"},
                    {"name": "research-plan.md", "content": "# Research"},
                    {"name": "landing-page.md", "content": "# Landing"},
                    {"name": "distribution-drafts.md", "content": "# Distribution"},
                    {"name": "success-criteria.md", "content": "# Criteria"},
                ]
                return json.dumps({
                    "choices": [{"message": {"content": json.dumps({"artifacts": artifacts})}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50},
                }).encode("utf-8")

        planner = OpenAICompatiblePlanner("http://localhost:8000/v1", "local-model", "secret")
        with patch("room_runtime.urllib.request.urlopen", return_value=Response()) as request:
            room = create_launch_room("validate a workflow", "builders", [], planner)
        self.assertEqual(room.status, "awaiting_approval")
        self.assertEqual(room.policy.planner, "openai-compatible")
        planner_event = next(event for event in room.events if event.kind == "planner.completed")
        self.assertEqual(planner_event.data["model"], "local-model")
        self.assertEqual(planner_event.data["usage"]["total_tokens"], 50)
        self.assertEqual(request.call_args.args[0].full_url, "http://localhost:8000/v1/chat/completions")

    def test_persisted_metadata_and_artifacts_are_tamper_evident(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            room = create_launch_room("validate a launch", "builders", [])
            room.save(path)
            room_data = json.loads((path / "room.json").read_text(encoding="utf-8"))
            room_data["status"] = "completed"
            (path / "room.json").write_text(json.dumps(room_data), encoding="utf-8")
            with self.assertRaises(RoomIntegrityError):
                load_room(path)

            artifact_path = Path(directory) / "artifact-tamper"
            artifact_room = create_launch_room("validate a launch", "builders", [])
            artifact_room.save(artifact_path)
            artifact = artifact_path / "artifacts" / "hypothesis.md"
            artifact.write_text(artifact.read_text(encoding="utf-8") + "tampered\n", encoding="utf-8")
            with self.assertRaises(RoomIntegrityError):
                load_room(artifact_path)

    def test_stale_room_revision_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            room = create_launch_room("validate a launch", "builders", [])
            room.save(path)
            first = load_room(path)
            second = load_room(path)
            first.redirect("Use a smaller success criterion")
            first.save(path)
            second.redirect("Use a different success criterion")
            with self.assertRaises(ConcurrentWriteError):
                second.save(path)

    def test_legacy_migration_is_explicit_and_durable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            legacy = {
                "room_id": "legacy-room",
                "goal": "validate a launch",
                "audience": "builders",
                "constraints": [],
                "status": "created",
                "policy": {"allowed_tools": ["research"], "require_approval": True},
                "events": [],
                "artifacts": [],
                "experiences": [],
            }
            (path / "room.json").write_text(json.dumps(legacy), encoding="utf-8")
            with self.assertRaises(LegacyRoomError):
                load_room(path)
            migrated = migrate_legacy_room(path)
            self.assertEqual(migrated.schema_version, 2)
            self.assertTrue((path / "integrity.json").exists())
            self.assertEqual(load_room(path).migration["from_schema_version"], 1)

    def test_approval_policy_and_tool_claims_fail_closed(self):
        room = Room("test a launch", "builders", [], policy=RoomPolicy(require_approval=False))
        build_with_planner(room, type("Planner", (), {"name": "test", "build": lambda self, value: []})())
        with self.assertRaises(AuthorizationError):
            room.claim_tool("shell")
        room.request_approval("policy permits completion")
        self.assertEqual(room.status, "completed")
        self.assertTrue(any(event.kind == "approval.bypassed" for event in room.events))


if __name__ == "__main__":
    unittest.main()
