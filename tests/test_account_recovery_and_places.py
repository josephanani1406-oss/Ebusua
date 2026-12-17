import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from werkzeug.security import check_password_hash, generate_password_hash

from app import create_app
from integrations import PlacesSearchError, search_google_places, send_password_reset


class AccountRecoveryAndPlacesTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.database = os.path.join(self.temp_dir.name, "ebusua.sqlite3")
        self.app = create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "external-feature-test-secret",
                "DATABASE": self.database,
                "UPLOAD_FOLDER": os.path.join(self.temp_dir.name, "uploads"),
                "PUBLIC_BASE_URL": "https://ebusua.example.test",
            }
        )
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "external-feature-csrf"
        connection = sqlite3.connect(self.database)
        connection.execute(
            """
            INSERT INTO users
                (first_name, last_name, username, email, phone, location, password_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Test",
                "Learner",
                "testlearner",
                "learner@example.test",
                "+233201234567",
                "Accra",
                generate_password_hash("old-password"),
            ),
        )
        connection.commit()
        connection.close()

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def csrf():
        return {"_csrf_token": "external-feature-csrf"}

    def test_uploaded_images_are_served_from_configured_storage(self):
        image_bytes = b"\x89PNG\r\n\x1a\npersistent-image"
        image_path = os.path.join(self.app.config["UPLOAD_FOLDER"], "persistent.png")
        with open(image_path, "wb") as image_file:
            image_file.write(image_bytes)

        response = self.client.get("/static/uploads/persistent.png")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, image_bytes)

    def test_signup_signin_and_logout_round_trip(self):
        response = self.client.post(
            "/signup",
            data={
                **self.csrf(),
                "first_name": "New",
                "last_name": "Member",
                "username": "newmember",
                "email": "newmember@example.test",
                "location": "Accra",
                "password": "valid-password-123",
                "confirm_password": "valid-password-123",
                "terms": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/feed"))
        self.assertEqual(self.client.get("/feed").status_code, 200)

        response = self.client.post("/logout", data=self.csrf())
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/"))

        self.assertEqual(self.client.get("/signin").status_code, 200)
        response = self.client.post(
            "/signin",
            data={
                **self.csrf(),
                "email": "newmember@example.test",
                "password": "valid-password-123",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/feed"))

    def test_signin_honours_only_safe_local_next_urls(self):
        response = self.client.post(
            "/signin?next=%2Fstudy-mate%2F",
            data={
                **self.csrf(),
                "email": "learner@example.test",
                "password": "old-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/study-mate/"))

        with self.client.session_transaction() as session:
            session.clear()
            session["_csrf_token"] = "external-feature-csrf"
        response = self.client.post(
            "/signin?next=https%3A%2F%2Fattacker.example",
            data={
                **self.csrf(),
                "email": "learner@example.test",
                "password": "old-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/feed"))

    def test_password_reset_email_uses_configured_starttls_smtp(self):
        smtp_context = MagicMock()
        smtp_server = smtp_context.__enter__.return_value
        with patch.dict(
            os.environ,
            {
                "SMTP_HOST": "smtp.example.test",
                "SMTP_PORT": "587",
                "SMTP_FROM": "Ebusua <no-reply@example.test>",
                "SMTP_USERNAME": "mailer",
                "SMTP_PASSWORD": "test-password",
            },
        ):
            with patch("integrations.smtplib.SMTP", return_value=smtp_context) as smtp:
                send_password_reset(
                    "email",
                    "member@example.test",
                    "https://ebusua.example.test/reset-password/one-time-token",
                )

        smtp.assert_called_once_with("smtp.example.test", 587, timeout=15)
        smtp_server.starttls.assert_called_once()
        smtp_server.login.assert_called_once_with("mailer", "test-password")
        message = smtp_server.send_message.call_args.args[0]
        self.assertEqual(message["To"], "member@example.test")
        self.assertIn("one-time-token", message.get_content())
        self.assertIn("30 minutes", message.get_content())

    def test_email_reset_link_is_one_time_and_updates_password(self):
        with patch("app.send_password_reset") as send:
            response = self.client.post(
                "/forgot-password",
                data={**self.csrf(), "contact": "learner@example.test"},
            )
        self.assertEqual(response.status_code, 200)
        send.assert_called_once()
        channel, destination, reset_url = send.call_args.args
        self.assertEqual((channel, destination), ("email", "learner@example.test"))
        self.assertTrue(reset_url.startswith("https://ebusua.example.test/reset-password/"))
        token = reset_url.rsplit("/", 1)[-1]
        reset_path = f"/reset-password/{token}"
        self.assertEqual(self.client.get(reset_path).status_code, 200)

        response = self.client.post(
            reset_path,
            data={
                **self.csrf(),
                "password": "new-learner-password",
                "confirm_password": "new-learner-password",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(reset_path).status_code, 400)

        connection = sqlite3.connect(self.database)
        password_hash = connection.execute(
            "SELECT password_hash FROM users WHERE id = 1"
        ).fetchone()[0]
        connection.close()
        self.assertTrue(check_password_hash(password_hash, "new-learner-password"))

    def test_phone_reset_uses_normalized_saved_number_and_sms_channel(self):
        with patch("app.send_password_reset") as send:
            response = self.client.post(
                "/forgot-password",
                data={**self.csrf(), "contact": "+233 (20) 123-4567"},
            )
        self.assertEqual(response.status_code, 200)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[:2], ("sms", "+233201234567"))

    def test_unknown_account_gets_generic_response_without_delivery(self):
        with patch("app.send_password_reset") as send:
            response = self.client.post(
                "/forgot-password",
                data={**self.csrf(), "contact": "missing@example.test"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"If an account matches", response.data)
        send.assert_not_called()

    def test_expired_reset_token_is_rejected_without_caching(self):
        token = "A" * 40
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc)
        connection = sqlite3.connect(self.database)
        connection.execute(
            """
            INSERT INTO password_reset_tokens (user_id, token_hash, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                1,
                token_hash,
                (now - timedelta(hours=1)).isoformat(),
                (now - timedelta(minutes=30)).isoformat(),
            ),
        )
        connection.commit()
        connection.close()

        response = self.client.get(f"/reset-password/{token}")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertIn(b"expired", response.data)

    def test_google_places_search_sends_server_key_and_sanitizes_provider_links(self):
        provider_response = {
            "places": [
                {
                    "id": "place-123",
                    "displayName": {"text": "Green Market"},
                    "formattedAddress": "Accra, Ghana",
                    "nationalPhoneNumber": "+233 20 123 4567",
                    "websiteUri": "javascript:alert(1)",
                    "googleMapsUri": "https://www.google.com/maps/place/Green+Market",
                    "primaryTypeDisplayName": {"text": "Market"},
                }
            ]
        }
        http_response = MagicMock()
        http_response.read.return_value = json.dumps(provider_response).encode("utf-8")
        context = MagicMock()
        context.__enter__.return_value = http_response
        with patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": "server-only-test-key"}):
            with patch("integrations.urllib.request.urlopen", return_value=context) as urlopen:
                places = search_google_places("market", "Accra")

        request = urlopen.call_args[0][0]
        headers = {key.lower(): value for key, value in request.headers.items()}
        self.assertEqual(headers["x-goog-api-key"], "server-only-test-key")
        self.assertIn("places.displayName", headers["x-goog-fieldmask"])
        self.assertEqual(request.method, "POST")
        self.assertEqual(places[0]["name"], "Green Market")
        self.assertEqual(places[0]["phone_link"], "+233201234567")
        self.assertEqual(places[0]["website"], "")
        self.assertTrue(places[0]["directions_url"].startswith("https://www.google.com/maps/dir/"))
        self.assertTrue(places[0]["maps_url"].startswith("https://www.google.com/maps/"))

    def test_google_places_missing_key_fails_explicitly(self):
        with patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": ""}):
            with self.assertRaisesRegex(PlacesSearchError, "not configured"):
                search_google_places("market", "Accra")

    def test_marketplace_renders_google_results_without_persisting_them(self):
        place = {
            "name": "Green Market",
            "address": "Accra, Ghana",
            "phone": "+233 20 123 4567",
            "phone_link": "+233201234567",
            "website": "",
            "maps_url": "https://www.google.com/maps/place/Green+Market",
            "directions_url": "https://www.google.com/maps/dir/?api=1",
            "category": "Market",
        }
        connection = sqlite3.connect(self.database)
        initial_listing_count = connection.execute(
            "SELECT COUNT(*) FROM listings"
        ).fetchone()[0]
        connection.close()

        with patch("app.search_google_places", return_value=[place]) as search:
            response = self.client.get(
                "/marketplace?places_query=market&places_location=Accra"
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Green Market", response.data)
        self.assertIn(b"Google Maps", response.data)
        search.assert_called_once_with("market", "Accra")

        connection = sqlite3.connect(self.database)
        listing_count = connection.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        connection.close()
        self.assertEqual(listing_count, initial_listing_count)


if __name__ == "__main__":
    unittest.main()
