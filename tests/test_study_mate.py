import json
import os
import io
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from app import create_app
from study_mate import generate_tutor_reply


class StudyMateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temp_dir.name, "study-mate.sqlite3")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "study-mate-test-secret",
                "DATABASE": self.database,
                "UPLOAD_FOLDER": os.path.join(self.temp_dir.name, "uploads"),
            }
        )
        self.client = self.app.test_client()
        connection = sqlite3.connect(self.database)
        connection.execute(
            """
            INSERT INTO users
                (first_name, last_name, username, email, location, password_hash)
            VALUES ('Learner', 'One', 'learner1', 'learner1@example.test', 'Accra', 'hash')
            """
        )
        connection.execute(
            """
            INSERT INTO users
                (first_name, last_name, username, email, location, password_hash)
            VALUES ('Learner', 'Two', 'learner2', 'learner2@example.test', 'Accra', 'hash')
            """
        )
        connection.commit()
        connection.close()
        self.user_id = 1
        self.other_user_id = 2
        self._sign_in(self.client, self.user_id)

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def _sign_in(client, user_id):
        with client.session_transaction() as session:
            session["user_id"] = user_id
            session["_csrf_token"] = "test-csrf-token"

    @staticmethod
    def _csrf():
        return {"_csrf_token": "test-csrf-token"}

    def _start_lesson(self):
        values = {
            **self._csrf(),
            "subject": "mathematics",
            "level": "beginner",
            "learning_style": "examples",
            "title": "Fractions",
        }
        with patch("study_mate.generate_tutor_reply", return_value="Let's learn fractions step by step."):
            return self.client.post("/study-mate/lessons", data=values)

    def test_dashboard_requires_sign_in_and_lesson_is_private(self):
        anonymous = self.app.test_client()
        response = anonymous.get("/study-mate/")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/signin", response.location)

        response = self.client.get("/study-mate/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Learn Anything. Understand Everything. Grow Every Day.", response.data)

        response = self._start_lesson()
        self.assertEqual(response.status_code, 302)
        lesson_url = response.location
        self.assertEqual(self.client.get(lesson_url).status_code, 200)

        other_client = self.app.test_client()
        self._sign_in(other_client, self.other_user_id)
        self.assertEqual(other_client.get(lesson_url).status_code, 404)

    def test_unconfigured_ai_does_not_create_placeholder_lesson(self):
        values = {
            **self._csrf(),
            "subject": "science",
            "level": "adult",
            "learning_style": "step_by_step",
            "title": "The water cycle",
        }
        with patch.dict(os.environ, {"XAI_API_KEY": ""}):
            response = self.client.post("/study-mate/lessons", data=values, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"XAI_API_KEY", response.data)
        connection = sqlite3.connect(self.database)
        count = connection.execute("SELECT COUNT(*) FROM study_lessons").fetchone()[0]
        connection.close()
        self.assertEqual(count, 0)

    def test_tutor_uses_server_side_xai_key_and_sends_conversation_history(self):
        provider_response = {"choices": [{"message": {"content": "Fractions are parts of a whole."}}]}
        http_response = MagicMock()
        http_response.read.return_value = json.dumps(provider_response).encode("utf-8")
        context = MagicMock()
        context.__enter__.return_value = http_response
        lesson = {
            "subject": "mathematics",
            "level": "beginner",
            "learning_style": "examples",
            "title": "Fractions",
        }
        history = [{"role": "user", "content": "What is a fraction?"}]

        with patch.dict(os.environ, {"XAI_API_KEY": "server-only-test-key", "XAI_MODEL": "grok-test"}):
            with patch("study_mate.urllib.request.urlopen", return_value=context) as urlopen:
                answer = generate_tutor_reply(lesson, history, "Show me an example.")

        request = urlopen.call_args.args[0]
        headers = {key.lower(): value for key, value in request.headers.items()}
        payload = json.loads(request.data)
        self.assertEqual(answer, "Fractions are parts of a whole.")
        self.assertEqual(request.full_url, "https://api.x.ai/v1/chat/completions")
        self.assertEqual(headers["authorization"], "Bearer server-only-test-key")
        self.assertEqual(payload["model"], "grok-test")
        self.assertEqual(payload["messages"][-2], history[0])
        self.assertEqual(payload["messages"][-1], {"role": "user", "content": "Show me an example."})
        urlopen.assert_called_once()

    def test_dashboard_never_renders_the_xai_api_key(self):
        api_key = "private-dashboard-test-key"
        with patch.dict(os.environ, {"XAI_API_KEY": api_key}):
            response = self.client.get("/study-mate/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(api_key.encode(), response.data)
        self.assertIn(b"xAI", response.data)

    def test_focus_session_can_be_started_and_paused(self):
        self._start_lesson()
        connection = sqlite3.connect(self.database)
        lesson_id = connection.execute("SELECT id FROM study_lessons").fetchone()[0]
        connection.close()
        focus_url = f"/study-mate/lessons/{lesson_id}/focus"

        response = self.client.post(
            focus_url,
            data={**self._csrf(), "action": "start", "duration": "25"},
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database)
        focus_id, status = connection.execute(
            "SELECT id, status FROM study_focus_sessions"
        ).fetchone()
        connection.close()
        self.assertEqual(status, "running")

        response = self.client.post(
            focus_url,
            data={**self._csrf(), "action": "pause", "focus_id": str(focus_id)},
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database)
        status = connection.execute(
            "SELECT status FROM study_focus_sessions WHERE id = ?", (focus_id,)
        ).fetchone()[0]
        connection.close()
        self.assertEqual(status, "paused")

    def test_questions_and_tutor_responses_are_saved_to_the_lesson(self):
        lesson_values = {
            **self._csrf(),
            "subject": "english",
            "level": "beginner",
            "learning_style": "step_by_step",
            "title": "Simple sentences",
        }
        with patch(
            "study_mate.generate_tutor_reply",
            side_effect=["Let's start with a subject and an action.", "A sentence shares one complete idea."],
        ) as tutor:
            response = self.client.post("/study-mate/lessons", data=lesson_values)
            lesson_id = int(response.location.rsplit("/", 1)[-1])
            response = self.client.post(
                f"/study-mate/lessons/{lesson_id}",
                data={**self._csrf(), "action": "ask", "message": "What makes a sentence complete?"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(tutor.call_count, 2)
        connection = sqlite3.connect(self.database)
        messages = connection.execute(
            "SELECT role, content FROM study_messages WHERE lesson_id = ? ORDER BY id DESC LIMIT 2",
            (lesson_id,),
        ).fetchall()
        connection.close()
        self.assertEqual(
            messages,
            [
                ("teacher", "A sentence shares one complete idea."),
                ("learner", "What makes a sentence complete?"),
            ],
        )

    def test_community_creator_can_add_and_remove_members_only(self):
        response = self.client.post(
            "/communities",
            data={
                **self._csrf(),
                "name": "Learning Circle",
                "description": "A test community",
                "can_members_post": "1",
            },
        )
        slug = response.location.rstrip("/").rsplit("/", 1)[-1]
        members_url = f"/communities/{slug}/members"

        response = self.client.post(
            members_url,
            data={**self._csrf(), "action": "add", "username": "learner2"},
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database)
        self.assertIsNotNone(
            connection.execute(
                "SELECT 1 FROM community_members WHERE community_id = 1 AND user_id = ?",
                (self.other_user_id,),
            ).fetchone()
        )
        connection.close()

        other_client = self.app.test_client()
        self._sign_in(other_client, self.other_user_id)
        response = other_client.post(
            members_url,
            data={**self._csrf(), "action": "remove", "member_id": str(self.other_user_id)},
        )
        self.assertEqual(response.status_code, 403)

        response = self.client.post(
            members_url,
            data={**self._csrf(), "action": "remove", "member_id": str(self.other_user_id)},
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.post(
            members_url,
            data={**self._csrf(), "action": "remove", "member_id": str(self.user_id)},
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database)
        self.assertIsNone(
            connection.execute(
                "SELECT 1 FROM community_members WHERE community_id = 1 AND user_id = ?",
                (self.other_user_id,),
            ).fetchone()
        )
        self.assertIsNotNone(
            connection.execute(
                "SELECT 1 FROM community_members WHERE community_id = 1 AND user_id = ?",
                (self.user_id,),
            ).fetchone()
        )
        connection.close()

    def test_profile_picture_upload_is_available(self):
        image_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 12)
        response = self.client.post(
            "/profile",
            data={
                **self._csrf(),
                "location": "Accra",
                "bio": "Learning every day.",
                "avatar": (io.BytesIO(image_bytes), "profile.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 302)
        connection = sqlite3.connect(self.database)
        avatar_path = connection.execute(
            "SELECT avatar_path FROM users WHERE id = ?", (self.user_id,)
        ).fetchone()[0]
        connection.close()
        self.assertTrue(avatar_path.startswith("uploads/"))
        self.assertTrue(os.path.isfile(os.path.join(self.temp_dir.name, "uploads", os.path.basename(avatar_path))))


if __name__ == "__main__":
    unittest.main()
