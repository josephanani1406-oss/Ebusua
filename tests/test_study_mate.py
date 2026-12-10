import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app import create_app


class StudyMateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temp_dir.name, "study-mate.sqlite3")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "study-mate-test-secret",
                "DATABASE": self.database,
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
        with patch.dict(os.environ, {"STUDY_MATE_API_KEY": ""}):
            response = self.client.post("/study-mate/lessons", data=values, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"not configured yet", response.data)
        connection = sqlite3.connect(self.database)
        count = connection.execute("SELECT COUNT(*) FROM study_lessons").fetchone()[0]
        connection.close()
        self.assertEqual(count, 0)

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


if __name__ == "__main__":
    unittest.main()
