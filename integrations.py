import base64
import json
import os
import re
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlparse

from flask import current_app


class DeliveryError(Exception):
    pass


class PlacesSearchError(Exception):
    pass


def send_password_reset(channel: str, destination: str, reset_url: str) -> None:
    if channel == "email":
        _send_reset_email(destination, reset_url)
    elif channel == "sms":
        _send_reset_sms(destination, reset_url)
    else:
        raise DeliveryError("Unsupported password reset channel.")


def _send_reset_email(destination: str, reset_url: str) -> None:
    host = os.environ.get("SMTP_HOST", "").strip()
    sender = os.environ.get("SMTP_FROM", "").strip()
    if not host or not sender:
        raise DeliveryError("Password reset email delivery is not configured.")
    try:
        port = int(os.environ.get("SMTP_PORT", "587"))
        message = EmailMessage()
        message["Subject"] = "Reset your Ebusua password"
        message["From"] = sender
        message["To"] = destination
        message.set_content(
            "We received a request to reset your Ebusua password.\n\n"
            f"Choose a new password using this one-time link:\n{reset_url}\n\n"
            "The link expires in 30 minutes. If you did not request this, you can ignore this message."
        )
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.ehlo()
            server.starttls(context=ssl.create_default_context())
            server.ehlo()
            username = os.environ.get("SMTP_USERNAME", "").strip()
            password = os.environ.get("SMTP_PASSWORD", "")
            if username:
                server.login(username, password)
            server.send_message(message)
    except (OSError, smtplib.SMTPException, ValueError) as error:
        current_app.logger.error("Password reset email delivery failed: %s", type(error).__name__)
        raise DeliveryError("Password reset email delivery is temporarily unavailable.") from error


def _send_reset_sms(destination: str, reset_url: str) -> None:
    account_sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    from_number = os.environ.get("TWILIO_FROM_NUMBER", "").strip()
    if not account_sid or not auth_token or not from_number:
        raise DeliveryError("Password reset text-message delivery is not configured.")
    if not re.fullmatch(r"\+[1-9]\d{7,14}", destination):
        raise DeliveryError("The saved phone number must use international E.164 format.")

    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    body = urllib.parse.urlencode(
        {
            "To": destination,
            "From": from_number,
            "Body": f"Reset your Ebusua password using this one-time link (expires in 30 minutes): {reset_url}",
        }
    ).encode("utf-8")
    credentials = base64.b64encode(f"{account_sid}:{auth_token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Basic {credentials}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as response:
            if response.status < 200 or response.status >= 300:
                raise DeliveryError("Password reset text-message delivery failed.")
    except urllib.error.HTTPError as error:
        current_app.logger.error("Password reset SMS provider returned HTTP %s", error.code)
        raise DeliveryError("Password reset text-message delivery is temporarily unavailable.") from error
    except OSError as error:
        current_app.logger.error("Password reset SMS request failed: %s", type(error).__name__)
        raise DeliveryError("Password reset text-message delivery is temporarily unavailable.") from error


def search_google_places(query: str, location: str = "") -> list[dict[str, str]]:
    api_key = os.environ.get("GOOGLE_PLACES_API_KEY", "").strip()
    if not api_key:
        raise PlacesSearchError(
            "Google Maps shop search is not configured. Set GOOGLE_PLACES_API_KEY on the server."
        )
    if not query or len(query) > 100 or len(location) > 100:
        raise PlacesSearchError("Search terms and locations must be 1–100 characters.")

    text_query = f"{query} in {location}" if location else query
    payload = json.dumps({"textQuery": text_query, "pageSize": 8, "languageCode": "en"}).encode("utf-8")
    req = urllib.request.Request(
        "https://places.googleapis.com/v1/places:searchText",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Goog-Api-Key": api_key,
            "X-Goog-FieldMask": (
                "places.id,places.displayName,places.formattedAddress,"
                "places.nationalPhoneNumber,places.websiteUri,places.googleMapsUri,"
                "places.primaryTypeDisplayName"
            ),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as response:
            raw_response = response.read(512_001)
        if len(raw_response) > 512_000:
            raise PlacesSearchError("Google Maps returned an unexpectedly large response.")
        data = json.loads(raw_response.decode("utf-8"))
    except urllib.error.HTTPError as error:
        current_app.logger.error("Google Places returned HTTP %s", error.code)
        raise PlacesSearchError("Google Maps search is temporarily unavailable. Please try again.") from error
    except OSError as error:
        current_app.logger.error("Google Places request failed: %s", type(error).__name__)
        raise PlacesSearchError("Google Maps search is temporarily unavailable. Please try again.") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        current_app.logger.error("Google Places returned invalid JSON")
        raise PlacesSearchError("Google Maps returned an unreadable response. Please try again.") from error

    places = data.get("places", []) if isinstance(data, dict) else []
    results: list[dict[str, str]] = []
    if not isinstance(places, list):
        raise PlacesSearchError("Google Maps returned an unexpected response.")
    for place in places[:8]:
        if not isinstance(place, dict):
            continue
        place_id = place.get("id")
        display_name = place.get("displayName")
        name = display_name.get("text", "") if isinstance(display_name, dict) else ""
        address = place.get("formattedAddress", "")
        if not isinstance(place_id, str) or not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(address, str):
            address = ""
        directions_query = urllib.parse.urlencode(
            {
                "api": "1",
                "destination": address or name,
                "destination_place_id": place_id,
            }
        )
        phone = place.get("nationalPhoneNumber", "")
        if not isinstance(phone, str) or not re.fullmatch(r"\+?[0-9][0-9 ().-]{5,24}", phone.strip()):
            phone = ""
        website = _safe_http_url(place.get("websiteUri"))
        maps_url = _safe_google_maps_url(place.get("googleMapsUri"))
        category = place.get("primaryTypeDisplayName")
        if isinstance(category, dict):
            category = category.get("text", "")
        results.append(
            {
                "name": name.strip(),
                "address": address,
                "phone": phone.strip(),
                "phone_link": re.sub(r"[^+0-9]", "", phone),
                "website": website,
                "maps_url": maps_url,
                "directions_url": f"https://www.google.com/maps/dir/?{directions_query}",
                "category": category.strip() if isinstance(category, str) else "",
            }
        )
    return results


def _safe_http_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return value


def _safe_google_maps_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    parsed = urlparse(value)
    if parsed.scheme != "https" or parsed.hostname not in {"maps.google.com", "www.google.com"}:
        return ""
    return value
