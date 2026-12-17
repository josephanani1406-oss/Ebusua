import hmac
import hashlib
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from flask import (
    Flask,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from dotenv import load_dotenv
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash

from integrations import DeliveryError, PlacesSearchError, search_google_places, send_password_reset
from study_mate import study_mate_bp


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
POST_CATEGORIES = {
    "announcement": "Announcement",
    "discussion": "Discussion",
    "event": "Community event",
    "business": "Business update",
    "general": "General",
}
LISTING_CATEGORIES = {
    "electronics": "Electronics",
    "fashion": "Fashion",
    "food": "Food and groceries",
    "home": "Home and furniture",
    "beauty": "Beauty and personal care",
    "services": "Professional services",
    "education": "Education and training",
    "vehicles": "Vehicles",
    "other": "Other",
}


def normalize_phone(value: str) -> str:
    return re.sub(r"[\s().-]", "", value)


def safe_next_url(target: str | None) -> str | None:
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    try:
        parsed = urlsplit(target)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    return target


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__, instance_path=str(ROOT / "instance"))
    render_hostname = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        DATABASE=os.environ.get("DATABASE", str(Path(app.instance_path) / "ebusua.sqlite3")),
        UPLOAD_FOLDER=os.environ.get("UPLOAD_FOLDER", str(ROOT / "static" / "uploads")),
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL", "").strip()
        or (f"https://{render_hostname}" if render_hostname else ""),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "").lower() == "true",
        MAX_CONTENT_LENGTH=9 * 1024 * 1024,
        MAX_IMAGE_SIZE=8 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)
    init_db(app)

    @app.before_request
    def protect_forms() -> None:
        if request.method == "POST":
            expected = session.get("_csrf_token", "")
            supplied = request.form.get("_csrf_token", "")
            if not expected or not hmac.compare_digest(expected, supplied):
                abort(400, description="Your form session expired. Please reload and try again.")

    def clear_auth_session() -> None:
        csrf_token = session.get("_csrf_token")
        session.clear()
        if csrf_token:
            session["_csrf_token"] = csrf_token

    @app.before_request
    def load_user() -> None:
        user_id = session.get("user_id")
        g.user = None
        if user_id is not None:
            g.user = get_db().execute(
                """
                SELECT id, username, first_name, last_name, location, avatar_path, bio
                FROM users WHERE id = ?
                """,
                (user_id,),
            ).fetchone()
            if g.user is None:
                clear_auth_session()

    @app.context_processor
    def inject_template_values() -> dict[str, Any]:
        def csrf_token() -> str:
            token = session.get("_csrf_token")
            if token is None:
                token = secrets.token_urlsafe(32)
                session["_csrf_token"] = token
            return token

        return {"csrf_token": csrf_token, "current_year": datetime.now(timezone.utc).year}

    @app.teardown_appcontext
    def close_db(_error: BaseException | None = None) -> None:
        connection = g.pop("db", None)
        if connection is not None:
            if _error is not None:
                connection.rollback()
            connection.close()

    @app.errorhandler(RequestEntityTooLarge)
    def handle_large_upload(_error: RequestEntityTooLarge):
        return render_template(
            "error.html",
            code=413,
            message=f"{_error.description} Please choose an image under 8 MB.",
        ), 413

    @app.get("/static/uploads/<path:filename>")
    def uploaded_file(filename: str):
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

    @app.get("/")
    def home():
        posts = get_db().execute(
            """
            SELECT posts.*, users.username, users.location,
                   (SELECT COUNT(*) FROM likes WHERE likes.post_id = posts.id) AS like_count
            FROM posts
            LEFT JOIN users ON users.id = posts.user_id
            ORDER BY posts.created_at DESC, posts.id DESC
            LIMIT 3
            """
        ).fetchall()
        listings = get_db().execute(
            """
            SELECT listings.*, users.username
            FROM listings
            LEFT JOIN users ON users.id = listings.user_id
            ORDER BY listings.created_at DESC, listings.id DESC
            LIMIT 3
            """
        ).fetchall()
        return render_template(
            "index.html",
            posts=posts,
            listings=listings,
            categories=LISTING_CATEGORIES,
        )

    @app.get("/guest")
    def guest():
        return redirect(url_for("feed"))

    @app.route("/signup", methods=["GET", "POST"])
    def signup():
        if g.user:
            return redirect(url_for("feed"))
        if request.method == "POST":
            first_name = request.form.get("first_name", "").strip()
            last_name = request.form.get("last_name", "").strip()
            username = request.form.get("username", "").strip()
            email = request.form.get("email", "").strip().lower()
            location = request.form.get("location", "").strip()
            phone = normalize_phone(request.form.get("phone", "").strip())
            date_of_birth = request.form.get("date_of_birth", "").strip()
            gender = request.form.get("gender", "").strip()
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")

            if not all((first_name, last_name, username, email, location, password)):
                flash("Please complete all required fields.", "error")
            elif not re.fullmatch(r"[A-Za-z0-9_.-]{3,30}", username):
                flash("Username must be 3–30 characters using letters, numbers, dots, dashes, or underscores.", "error")
            elif "@" not in email or "." not in email.rsplit("@", 1)[-1]:
                flash("Enter a valid email address.", "error")
            elif phone and not re.fullmatch(r"\+[1-9]\d{7,14}", phone):
                flash("Enter a phone number in international format, such as +233XXXXXXXXX.", "error")
            elif len(password) < 8:
                flash("Your password must be at least 8 characters long.", "error")
            elif password != confirm_password:
                flash("The passwords do not match.", "error")
            elif request.form.get("terms") != "on":
                flash("Please accept the terms to create an account.", "error")
            else:
                try:
                    cursor = get_db().execute(
                        """
                        INSERT INTO users
                            (first_name, last_name, username, email, phone, location,
                             date_of_birth, gender, password_hash)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            first_name,
                            last_name,
                            username,
                            email,
                            phone,
                            location,
                            date_of_birth,
                            gender,
                            generate_password_hash(password),
                        ),
                    )
                    get_db().commit()
                except sqlite3.IntegrityError:
                    get_db().rollback()
                    flash("That email address or username is already registered.", "error")
                else:
                    clear_auth_session()
                    session["user_id"] = cursor.lastrowid
                    flash("Welcome to Ebusua. Your account is ready!", "success")
                    return redirect(url_for("feed"))
        return render_template("signup.html")

    @app.route("/signin", methods=["GET", "POST"])
    def signin():
        if g.user:
            return redirect(url_for("feed"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = get_db().execute(
                "SELECT id, password_hash FROM users WHERE email = ?",
                (email,),
            ).fetchone()
            if user is None or not check_password_hash(user["password_hash"], password):
                flash("The email or password you entered is incorrect.", "error")
            else:
                clear_auth_session()
                session["user_id"] = user["id"]
                flash("You’re signed in.", "success")
                return redirect(safe_next_url(request.args.get("next")) or url_for("feed"))
        return render_template("signin.html")

    @app.route("/forgot-password", methods=["GET", "POST"])
    def forgot_password():
        if g.user:
            return redirect(url_for("feed"))
        if request.method == "POST":
            contact = request.form.get("contact", "").strip()
            if len(contact) <= 254:
                user = None
                channel = "email"
                if "@" in contact:
                    user = get_db().execute(
                        "SELECT id, email, phone FROM users WHERE email = ? COLLATE NOCASE",
                        (contact.lower(),),
                    ).fetchone()
                else:
                    channel = "sms"
                    phone = normalize_phone(contact)
                    if re.fullmatch(r"\+[1-9]\d{7,14}", phone):
                        matches = get_db().execute(
                            """
                            SELECT id, email, phone FROM users
                            WHERE replace(replace(replace(replace(replace(phone, ' ', ''), '-', ''), '(', ''), ')', ''), '.', '') = ?
                            LIMIT 2
                            """,
                            (phone,),
                        ).fetchall()
                        if len(matches) == 1:
                            user = matches[0]

                if user:
                    db = get_db()
                    now = datetime.now(timezone.utc)
                    latest_request = db.execute(
                        """
                        SELECT created_at FROM password_reset_tokens
                        WHERE user_id = ? ORDER BY id DESC LIMIT 1
                        """,
                        (user["id"],),
                    ).fetchone()
                    recently_requested = False
                    if latest_request:
                        try:
                            requested_at = datetime.fromisoformat(latest_request["created_at"])
                            if requested_at.tzinfo is None:
                                requested_at = requested_at.replace(tzinfo=timezone.utc)
                            recently_requested = now - requested_at < timedelta(seconds=60)
                        except ValueError:
                            current_app.logger.error("Password reset request timestamp was invalid")

                    if not recently_requested:
                        token = secrets.token_urlsafe(32)
                        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
                        now_text = now.isoformat()
                        expires_at = (now + timedelta(minutes=30)).isoformat()
                        try:
                            public_base = current_app.config["PUBLIC_BASE_URL"].rstrip("/")
                            parsed_base = urlsplit(public_base)
                            is_local_http = parsed_base.hostname in {"localhost", "127.0.0.1"}
                            if (
                                parsed_base.scheme not in {"https", "http"}
                                or not parsed_base.netloc
                                or parsed_base.username
                                or parsed_base.password
                                or parsed_base.query
                                or parsed_base.fragment
                                or (parsed_base.scheme != "https" and not is_local_http)
                            ):
                                raise DeliveryError(
                                    "Set PUBLIC_BASE_URL to the site's HTTPS origin before sending reset links."
                                )
                            reset_url = f"{public_base}{url_for('reset_password', token=token)}"
                            db.execute(
                                """
                                INSERT INTO password_reset_tokens
                                    (user_id, token_hash, created_at, expires_at)
                                VALUES (?, ?, ?, ?)
                                """,
                                (user["id"], token_hash, now_text, expires_at),
                            )
                            db.commit()
                            send_password_reset(channel, user["email"] if channel == "email" else user["phone"], reset_url)
                            db.execute(
                                """
                                UPDATE password_reset_tokens SET used_at = ?
                                WHERE user_id = ? AND token_hash != ? AND used_at IS NULL
                                """,
                                (datetime.now(timezone.utc).isoformat(), user["id"], token_hash),
                            )
                            db.commit()
                        except DeliveryError as error:
                            db.execute(
                                "DELETE FROM password_reset_tokens WHERE token_hash = ?",
                                (token_hash,),
                            )
                            db.commit()
                            current_app.logger.warning(
                                "Password reset delivery failed: %s", type(error).__name__
                            )
                        except sqlite3.Error:
                            db.rollback()
                            current_app.logger.exception("Could not save a password reset request")
            flash(
                "If an account matches that email or phone number, a reset link will be sent when delivery is configured. "
                "Check your inbox or messages, or contact support if nothing arrives.",
                "success",
            )
        return render_template("forgot_password.html")

    @app.route("/reset-password/<token>", methods=["GET", "POST"])
    def reset_password(token: str):
        response_status = 200
        token_hash = ""
        if re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
            token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        reset_record = None
        if token_hash:
            reset_record = get_db().execute(
                """
                SELECT id, user_id FROM password_reset_tokens
                WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?
                """,
                (token_hash, datetime.now(timezone.utc).isoformat()),
            ).fetchone()
        if request.method == "POST" and reset_record:
            password = request.form.get("password", "")
            confirm_password = request.form.get("confirm_password", "")
            if len(password) < 8:
                flash("Your password must be at least 8 characters long.", "error")
            elif password != confirm_password:
                flash("The passwords do not match.", "error")
            else:
                now_text = datetime.now(timezone.utc).isoformat()
                db = get_db()
                consumed = db.execute(
                    """
                    UPDATE password_reset_tokens SET used_at = ?
                    WHERE id = ? AND used_at IS NULL AND expires_at > ?
                    """,
                    (now_text, reset_record["id"], now_text),
                )
                if consumed.rowcount != 1:
                    db.rollback()
                    reset_record = None
                    response_status = 400
                else:
                    db.execute(
                        "UPDATE users SET password_hash = ? WHERE id = ?",
                        (generate_password_hash(password), reset_record["user_id"]),
                    )
                    db.execute(
                        """
                        UPDATE password_reset_tokens SET used_at = ?
                        WHERE user_id = ? AND used_at IS NULL
                        """,
                        (now_text, reset_record["user_id"]),
                    )
                    db.commit()
                    clear_auth_session()
                    flash("Your password has been reset. Sign in with your new password.", "success")
                    return redirect(url_for("signin"))
        elif not reset_record:
            response_status = 400
        response = app.make_response(
            render_template(
                "reset_password.html",
                token=token,
                token_valid=reset_record is not None,
            )
        )
        response.status_code = response_status
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/logout")
    def logout():
        clear_auth_session()
        flash("You have been signed out.", "success")
        return redirect(url_for("home"))

    @app.route("/feed", methods=["GET", "POST"])
    def feed():
        if request.method == "POST":
            if not g.user:
                flash("Sign in to publish a community post.", "error")
                return redirect(url_for("signin"))
            title = request.form.get("post_title", "").strip()
            content = request.form.get("post_content", "").strip()
            category = request.form.get("post_category", "general")
            if not title or not content:
                flash("Add a title and some details before publishing.", "error")
            elif len(title) > 120 or len(content) > 3000:
                flash("Keep the title under 120 characters and the post under 3,000 characters.", "error")
            elif category not in POST_CATEGORIES:
                flash("Choose a valid post category.", "error")
            else:
                try:
                    image_path = save_image(request.files.get("post_image"))
                except ValueError as error:
                    flash(str(error), "error")
                    image_path = None
                else:
                    get_db().execute(
                        """
                        INSERT INTO posts (user_id, title, content, category, image_path)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (g.user["id"], title, content, category, image_path or ""),
                    )
                    get_db().commit()
                    flash("Your post is now live.", "success")
                    return redirect(url_for("feed"))

        query = request.args.get("search", "").strip()
        sql = """
            SELECT posts.*, users.username, users.location,
                   (SELECT COUNT(*) FROM likes WHERE likes.post_id = posts.id) AS like_count
            FROM posts
            LEFT JOIN users ON users.id = posts.user_id
        """
        parameters: tuple[str, ...] = ()
        if query:
            sql += " WHERE posts.title LIKE ? OR posts.content LIKE ? OR users.username LIKE ? OR users.location LIKE ?"
            term = f"%{query}%"
            parameters = (term, term, term, term)
        sql += " ORDER BY posts.created_at DESC, posts.id DESC LIMIT 100"
        posts = get_db().execute(sql, parameters).fetchall()
        liked_ids: set[int] = set()
        if g.user:
            liked_ids = {
                row["post_id"]
                for row in get_db().execute(
                    "SELECT post_id FROM likes WHERE user_id = ?",
                    (g.user["id"],),
                ).fetchall()
            }
        return render_template(
            "feed.html",
            posts=posts,
            liked_ids=liked_ids,
            search=query,
            categories=POST_CATEGORIES,
        )

    @app.post("/posts/<int:post_id>/like")
    def toggle_like(post_id: int):
        if not g.user:
            flash("Sign in to like community posts.", "error")
            return redirect(url_for("signin"))
        db = get_db()
        post = db.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone()
        if post is None:
            abort(404)
        like = db.execute(
            "SELECT 1 FROM likes WHERE user_id = ? AND post_id = ?",
            (g.user["id"], post_id),
        ).fetchone()
        if like:
            db.execute("DELETE FROM likes WHERE user_id = ? AND post_id = ?", (g.user["id"], post_id))
        else:
            db.execute("INSERT INTO likes (user_id, post_id) VALUES (?, ?)", (g.user["id"], post_id))
        db.commit()
        return redirect(request.referrer or url_for("feed"))

    @app.route("/marketplace", methods=["GET", "POST"])
    def marketplace():
        if request.method == "POST":
            if not g.user:
                flash("Sign in to add a marketplace listing.", "error")
                return redirect(url_for("signin"))
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            category = request.form.get("category", "")
            location = request.form.get("location", "").strip()
            try:
                price = Decimal(request.form.get("price", "").strip())
            except InvalidOperation:
                price = Decimal("-1")
            if not title or not description or not location:
                flash("Complete the listing title, description, and location.", "error")
            elif len(title) > 120 or len(description) > 1500:
                flash("Keep the title under 120 characters and the description under 1,500 characters.", "error")
            elif category not in LISTING_CATEGORIES:
                flash("Choose a valid listing category.", "error")
            elif not price.is_finite() or price < 0 or price > Decimal("999999999"):
                flash("Enter a valid price of 0 or more.", "error")
            else:
                try:
                    image_path = save_image(request.files.get("listing_image"))
                except ValueError as error:
                    flash(str(error), "error")
                else:
                    price_cents = int((price * 100).quantize(Decimal("1")))
                    get_db().execute(
                        """
                        INSERT INTO listings
                            (user_id, title, description, category, location, price_cents, image_path)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (g.user["id"], title, description, category, location, price_cents, image_path or ""),
                    )
                    get_db().commit()
                    flash("Your listing has been added.", "success")
                    return redirect(url_for("marketplace"))

        search = request.args.get("search", "").strip()
        location_query = request.args.get("location", "").strip()
        places_query = request.args.get("places_query", "").strip()
        places_location = request.args.get("places_location", "").strip()
        if not places_location and g.user:
            places_location = g.user["location"]
        sql = """
            SELECT listings.*, users.username
            FROM listings
            LEFT JOIN users ON users.id = listings.user_id
            WHERE 1 = 1
        """
        parameters_list: list[str] = []
        if search:
            sql += " AND (listings.title LIKE ? OR listings.description LIKE ? OR listings.category LIKE ?)"
            term = f"%{search}%"
            parameters_list.extend((term, term, term))
        if location_query:
            sql += " AND listings.location LIKE ?"
            parameters_list.append(f"%{location_query}%")
        sql += " ORDER BY listings.created_at DESC, listings.id DESC LIMIT 100"
        listings = get_db().execute(sql, parameters_list).fetchall()
        places = []
        places_error = None
        if places_query:
            try:
                places = search_google_places(places_query, places_location)
            except PlacesSearchError as error:
                places_error = str(error)
        return render_template(
            "marketplace.html",
            listings=listings,
            categories=LISTING_CATEGORIES,
            search=search,
            location=location_query,
            places=places,
            places_error=places_error,
            places_query=places_query,
            places_location=places_location,
        )

    @app.get("/people")
    def people():
        query = request.args.get("search", "").strip()
        users = []
        if query:
            term = f"%{query}%"
            users = get_db().execute(
                """
                SELECT id, username, first_name, last_name, location, avatar_path, bio
                FROM users
                WHERE (username LIKE ? OR first_name LIKE ? OR last_name LIKE ? OR location LIKE ?)
                  AND (? IS NULL OR id != ?)
                ORDER BY username COLLATE NOCASE
                LIMIT 50
                """,
                (term, term, term, term, g.user["id"] if g.user else None, g.user["id"] if g.user else None),
            ).fetchall()
        return render_template("people.html", users=users, search=query)

    @app.get("/users/<username>")
    def user_profile(username: str):
        user = get_db().execute(
            """
            SELECT id, username, first_name, last_name, location, avatar_path, bio, created_at
            FROM users WHERE username = ? COLLATE NOCASE
            """,
            (username,),
        ).fetchone()
        if user is None:
            abort(404)
        is_contact = False
        can_message = False
        if g.user and g.user["id"] != user["id"]:
            is_contact = get_db().execute(
                "SELECT 1 FROM contacts WHERE owner_id = ? AND contact_id = ?",
                (g.user["id"], user["id"]),
            ).fetchone() is not None
            can_message = is_contact or get_db().execute(
                """
                SELECT 1 FROM messages
                WHERE (sender_id = ? AND recipient_id = ?) OR (sender_id = ? AND recipient_id = ?)
                LIMIT 1
                """,
                (g.user["id"], user["id"], user["id"], g.user["id"]),
            ).fetchone() is not None
        posts = get_db().execute(
            """
            SELECT title, content, category, image_path, created_at
            FROM posts WHERE user_id = ? ORDER BY id DESC LIMIT 5
            """,
            (user["id"],),
        ).fetchall()
        return render_template(
            "user_profile.html",
            profile=user,
            posts=posts,
            is_contact=is_contact,
            can_message=can_message,
        )

    @app.route("/profile", methods=["GET", "POST"])
    def edit_profile():
        if not g.user:
            flash("Sign in to edit your profile.", "error")
            return redirect(url_for("signin"))
        if request.method == "POST":
            bio = request.form.get("bio", "").strip()
            location = request.form.get("location", "").strip()
            phone = normalize_phone(request.form.get("phone", "").strip())
            existing_phone = get_db().execute(
                "SELECT phone FROM users WHERE id = ?",
                (g.user["id"],),
            ).fetchone()["phone"]
            if len(bio) > 400 or not location or len(location) > 100:
                flash("Use a location up to 100 characters and a bio up to 400 characters.", "error")
            elif phone and not re.fullmatch(r"\+[1-9]\d{7,14}", phone) and phone != normalize_phone(existing_phone):
                flash("Enter a phone number in international format, such as +233XXXXXXXXX.", "error")
            else:
                try:
                    avatar_path = save_image(request.files.get("avatar"))
                except ValueError as error:
                    flash(str(error), "error")
                else:
                    if avatar_path:
                        get_db().execute(
                            "UPDATE users SET bio = ?, location = ?, phone = ?, avatar_path = ? WHERE id = ?",
                            (bio, location, phone, avatar_path, g.user["id"]),
                        )
                    else:
                        get_db().execute(
                            "UPDATE users SET bio = ?, location = ?, phone = ? WHERE id = ?",
                            (bio, location, phone, g.user["id"]),
                        )
                    get_db().commit()
                    flash("Your profile has been updated.", "success")
                    return redirect(url_for("user_profile", username=g.user["username"]))
        profile = get_db().execute(
            "SELECT username, first_name, last_name, location, phone, avatar_path, bio FROM users WHERE id = ?",
            (g.user["id"],),
        ).fetchone()
        return render_template("profile_edit.html", profile=profile)

    @app.post("/contacts/<int:user_id>")
    def toggle_contact(user_id: int):
        if not g.user:
            flash("Sign in to add people to your contacts.", "error")
            return redirect(url_for("signin"))
        if user_id == g.user["id"]:
            abort(400, description="You cannot add yourself as a contact.")
        contact = get_db().execute("SELECT id, username FROM users WHERE id = ?", (user_id,)).fetchone()
        if contact is None:
            abort(404)
        db = get_db()
        existing = db.execute(
            "SELECT 1 FROM contacts WHERE owner_id = ? AND contact_id = ?",
            (g.user["id"], user_id),
        ).fetchone()
        if existing:
            db.execute("DELETE FROM contacts WHERE owner_id = ? AND contact_id = ?", (g.user["id"], user_id))
            flash(f"Removed @{contact['username']} from your contacts.", "success")
        else:
            db.execute(
                "INSERT INTO contacts (owner_id, contact_id) VALUES (?, ?)",
                (g.user["id"], user_id),
            )
            flash(f"Added @{contact['username']} to your contacts. You can message them now.", "success")
        db.commit()
        return redirect(url_for("user_profile", username=contact["username"]))

    @app.get("/messages")
    def messages():
        if not g.user:
            flash("Sign in to view your messages.", "error")
            return redirect(url_for("signin"))
        conversations = get_db().execute(
            """
            SELECT users.id, users.username, users.first_name, users.last_name,
                   users.avatar_path, MAX(messages.created_at) AS latest_message,
                   (SELECT content FROM messages AS recent
                    WHERE (recent.sender_id = users.id AND recent.recipient_id = ?)
                       OR (recent.sender_id = ? AND recent.recipient_id = users.id)
                    ORDER BY recent.id DESC LIMIT 1) AS last_content
            FROM messages
            JOIN users ON users.id = CASE
                WHEN messages.sender_id = ? THEN messages.recipient_id
                ELSE messages.sender_id
            END
            WHERE messages.sender_id = ? OR messages.recipient_id = ?
            GROUP BY users.id
            ORDER BY latest_message DESC
            """,
            (g.user["id"], g.user["id"], g.user["id"], g.user["id"], g.user["id"]),
        ).fetchall()
        contacts = get_db().execute(
            """
            SELECT users.id, users.username, users.first_name, users.last_name, users.avatar_path
            FROM contacts JOIN users ON users.id = contacts.contact_id
            WHERE contacts.owner_id = ? ORDER BY users.username COLLATE NOCASE
            """,
            (g.user["id"],),
        ).fetchall()
        return render_template("messages.html", conversations=conversations, contacts=contacts)

    @app.route("/messages/<username>", methods=["GET", "POST"])
    def direct_message(username: str):
        if not g.user:
            flash("Sign in to send a message.", "error")
            return redirect(url_for("signin"))
        partner = get_db().execute(
            """
            SELECT id, username, first_name, last_name, location, avatar_path
            FROM users WHERE username = ? COLLATE NOCASE
            """,
            (username,),
        ).fetchone()
        if partner is None:
            abort(404)
        if partner["id"] == g.user["id"]:
            abort(400, description="You cannot start a conversation with yourself.")
        has_contact_link = get_db().execute(
            "SELECT 1 FROM contacts WHERE owner_id = ? AND contact_id = ?",
            (g.user["id"], partner["id"]),
        ).fetchone() is not None
        has_conversation = get_db().execute(
            """
            SELECT 1 FROM messages
            WHERE (sender_id = ? AND recipient_id = ?) OR (sender_id = ? AND recipient_id = ?)
            LIMIT 1
            """,
            (g.user["id"], partner["id"], partner["id"], g.user["id"]),
        ).fetchone() is not None
        if not (has_contact_link or has_conversation):
            flash("Add this person as a contact before starting a conversation.", "error")
            return redirect(url_for("user_profile", username=partner["username"]))

        if request.method == "POST":
            content = request.form.get("content", "").strip()
            if len(content) > 2000:
                flash("Keep messages under 2,000 characters.", "error")
            else:
                try:
                    image_path = save_image(request.files.get("message_image"))
                except ValueError as error:
                    flash(str(error), "error")
                else:
                    if not content and not image_path:
                        flash("Write a message or attach an image.", "error")
                    else:
                        get_db().execute(
                            """
                            INSERT INTO messages (sender_id, recipient_id, content, image_path)
                            VALUES (?, ?, ?, ?)
                            """,
                            (g.user["id"], partner["id"], content, image_path or ""),
                        )
                        get_db().commit()
                        return redirect(url_for("direct_message", username=partner["username"]))

        conversation_messages = get_db().execute(
            """
            SELECT * FROM (
                SELECT messages.*, users.username
                FROM messages JOIN users ON users.id = messages.sender_id
                WHERE (messages.sender_id = ? AND messages.recipient_id = ?)
                   OR (messages.sender_id = ? AND messages.recipient_id = ?)
                ORDER BY messages.id DESC LIMIT 200
            ) ORDER BY id ASC
            """,
            (g.user["id"], partner["id"], partner["id"], g.user["id"]),
        ).fetchall()
        return render_template(
            "chat.html",
            partner=partner,
            messages=conversation_messages,
            message_image_field="message_image",
        )

    @app.route("/communities", methods=["GET", "POST"])
    def communities():
        if request.method == "POST":
            if not g.user:
                flash("Sign in to create a community.", "error")
                return redirect(url_for("signin"))
            name = request.form.get("name", "").strip()
            description = request.form.get("description", "").strip()
            if len(name) < 3 or len(name) > 60 or len(description) > 500:
                flash("Community names must be 3–60 characters; descriptions can be up to 500 characters.", "error")
            else:
                db = get_db()
                base_slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "community"
                slug = base_slug[:60]
                while db.execute("SELECT 1 FROM communities WHERE slug = ?", (slug,)).fetchone():
                    slug = f"{base_slug[:50]}-{secrets.token_hex(4)}"
                cursor = db.execute(
                    """
                    INSERT INTO communities (name, slug, description, creator_id, can_members_post)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        name,
                        slug,
                        description,
                        g.user["id"],
                        int(request.form.get("can_members_post", "1") == "1"),
                    ),
                )
                community_id = cursor.lastrowid
                db.execute(
                    "INSERT INTO community_members (community_id, user_id, role) VALUES (?, ?, 'admin')",
                    (community_id, g.user["id"]),
                )
                db.commit()
                flash("Your community is ready. You are its admin.", "success")
                return redirect(url_for("community_detail", slug=slug))

        query = request.args.get("search", "").strip()
        term = f"%{query}%"
        groups = get_db().execute(
            """
            SELECT communities.*, users.username AS creator_username,
                   COUNT(DISTINCT community_members.user_id) AS member_count
            FROM communities
            JOIN users ON users.id = communities.creator_id
            LEFT JOIN community_members ON community_members.community_id = communities.id
            WHERE (? = '' OR communities.name LIKE ? OR communities.description LIKE ?)
            GROUP BY communities.id
            ORDER BY communities.created_at DESC
            LIMIT 100
            """,
            (query, term, term),
        ).fetchall()
        return render_template("communities.html", communities=groups, search=query)

    @app.get("/communities/<slug>")
    def community_detail(slug: str):
        community = get_db().execute(
            """
            SELECT communities.*, users.username AS creator_username,
                   COUNT(DISTINCT community_members.user_id) AS member_count
            FROM communities
            JOIN users ON users.id = communities.creator_id
            LEFT JOIN community_members ON community_members.community_id = communities.id
            WHERE communities.slug = ?
            GROUP BY communities.id
            """,
            (slug,),
        ).fetchone()
        if community is None:
            abort(404)
        membership = None
        members = []
        if g.user:
            membership = get_db().execute(
                "SELECT role FROM community_members WHERE community_id = ? AND user_id = ?",
                (community["id"], g.user["id"]),
            ).fetchone()
            if community["creator_id"] == g.user["id"]:
                members = get_db().execute(
                    """
                    SELECT users.id, users.username, users.first_name, users.last_name,
                           users.avatar_path, community_members.role
                    FROM community_members
                    JOIN users ON users.id = community_members.user_id
                    WHERE community_members.community_id = ?
                    ORDER BY CASE community_members.role WHEN 'admin' THEN 0 ELSE 1 END,
                             users.username COLLATE NOCASE
                    """,
                    (community["id"],),
                ).fetchall()
        group_messages = []
        if membership:
            group_messages = get_db().execute(
                """
                SELECT community_messages.*, users.username, users.avatar_path
                FROM community_messages
                JOIN users ON users.id = community_messages.user_id
                WHERE community_messages.community_id = ?
                ORDER BY community_messages.id DESC LIMIT 150
                """,
                (community["id"],),
            ).fetchall()
            group_messages.reverse()
        return render_template(
            "community_detail.html",
            community=community,
            membership=membership,
            members=members,
            messages=group_messages,
        )

    @app.post("/communities/<slug>/join")
    def join_community(slug: str):
        if not g.user:
            flash("Sign in to join a community.", "error")
            return redirect(url_for("signin"))
        community = get_db().execute("SELECT id FROM communities WHERE slug = ?", (slug,)).fetchone()
        if community is None:
            abort(404)
        get_db().execute(
            """
            INSERT OR IGNORE INTO community_members (community_id, user_id, role)
            VALUES (?, ?, 'member')
            """,
            (community["id"], g.user["id"]),
        )
        get_db().commit()
        flash("You joined the community.", "success")
        return redirect(url_for("community_detail", slug=slug))

    @app.post("/communities/<slug>/members")
    def manage_community_members(slug: str):
        if not g.user:
            flash("Sign in to manage community members.", "error")
            return redirect(url_for("signin"))
        community = get_db().execute(
            "SELECT id, creator_id FROM communities WHERE slug = ?",
            (slug,),
        ).fetchone()
        if community is None:
            abort(404)
        if community["creator_id"] != g.user["id"]:
            abort(403)

        db = get_db()
        action = request.form.get("action", "")
        if action == "add":
            username = request.form.get("username", "").strip()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{3,30}", username):
                flash("Enter a valid Ebusua username (3–30 letters, numbers, dots, dashes, or underscores).", "error")
            else:
                user = db.execute(
                    "SELECT id FROM users WHERE username = ? COLLATE NOCASE",
                    (username,),
                ).fetchone()
                if user is None:
                    flash("No Ebusua user has that username.", "error")
                else:
                    cursor = db.execute(
                        """
                        INSERT OR IGNORE INTO community_members (community_id, user_id, role)
                        VALUES (?, ?, 'member')
                        """,
                        (community["id"], user["id"]),
                    )
                    db.commit()
                    flash(
                        f"@{username} added to the community."
                        if cursor.rowcount
                        else f"@{username} is already a community member.",
                        "success",
                    )
        elif action == "remove":
            try:
                member_id = int(request.form.get("member_id", ""))
            except ValueError:
                member_id = 0
            if member_id <= 0:
                flash("Choose a valid member to remove.", "error")
            elif member_id == community["creator_id"]:
                flash("The community creator cannot be removed.", "error")
            else:
                member = db.execute(
                    """
                    SELECT role FROM community_members
                    WHERE community_id = ? AND user_id = ?
                    """,
                    (community["id"], member_id),
                ).fetchone()
                if member is None:
                    flash("That user is not a member of this community.", "error")
                elif member["role"] != "member":
                    flash("Only community members can be removed here.", "error")
                else:
                    db.execute(
                        """
                        DELETE FROM community_members
                        WHERE community_id = ? AND user_id = ? AND role = 'member'
                        """,
                        (community["id"], member_id),
                    )
                    db.commit()
                    flash("Member removed from the community.", "success")
        else:
            flash("Choose whether to add or remove a member.", "error")
        return redirect(url_for("community_detail", slug=slug))

    @app.post("/communities/<slug>/settings")
    def update_community_settings(slug: str):
        if not g.user:
            flash("Sign in to manage your community.", "error")
            return redirect(url_for("signin"))
        community = get_db().execute(
            "SELECT id, creator_id FROM communities WHERE slug = ?",
            (slug,),
        ).fetchone()
        if community is None:
            abort(404)
        if community["creator_id"] != g.user["id"]:
            abort(403)
        allow_messages = int(request.form.get("can_members_post") == "1")
        get_db().execute(
            "UPDATE communities SET can_members_post = ? WHERE id = ?",
            (allow_messages, community["id"]),
        )
        get_db().commit()
        flash("Community chat permissions have been updated.", "success")
        return redirect(url_for("community_detail", slug=slug))

    @app.post("/communities/<slug>/messages")
    def post_community_message(slug: str):
        if not g.user:
            flash("Sign in to join the conversation.", "error")
            return redirect(url_for("signin"))
        community = get_db().execute(
            "SELECT id, creator_id, can_members_post FROM communities WHERE slug = ?",
            (slug,),
        ).fetchone()
        if community is None:
            abort(404)
        membership = get_db().execute(
            "SELECT role FROM community_members WHERE community_id = ? AND user_id = ?",
            (community["id"], g.user["id"]),
        ).fetchone()
        if membership is None:
            abort(403)
        if not community["can_members_post"] and community["creator_id"] != g.user["id"]:
            flash("Only the community admin can send messages right now.", "error")
            return redirect(url_for("community_detail", slug=slug))
        content = request.form.get("content", "").strip()
        if len(content) > 2000:
            flash("Keep messages under 2,000 characters.", "error")
        else:
            try:
                image_path = save_image(request.files.get("message_image"))
            except ValueError as error:
                flash(str(error), "error")
            else:
                if not content and not image_path:
                    flash("Write a message or attach an image.", "error")
                else:
                    get_db().execute(
                        """
                        INSERT INTO community_messages (community_id, user_id, content, image_path)
                        VALUES (?, ?, ?, ?)
                        """,
                        (community["id"], g.user["id"], content, image_path or ""),
                    )
                    get_db().commit()
                    return redirect(url_for("community_detail", slug=slug))
        return redirect(url_for("community_detail", slug=slug))

    app.register_blueprint(study_mate_bp)
    return app


def save_image(upload: Any) -> str | None:
    if upload is None or not upload.filename:
        return None
    upload.stream.seek(0, os.SEEK_END)
    size = upload.stream.tell()
    upload.stream.seek(0)
    if size > current_app.config["MAX_IMAGE_SIZE"]:
        raise ValueError("That image is too large. Please choose an image under 8 MB.")
    extension = Path(secure_filename(upload.filename)).suffix.lower()
    header = upload.stream.read(12)
    upload.stream.seek(0)
    valid_signatures = {
        ".jpg": header.startswith(b"\xff\xd8\xff"),
        ".jpeg": header.startswith(b"\xff\xd8\xff"),
        ".png": header.startswith(b"\x89PNG\r\n\x1a\n"),
        ".gif": header.startswith((b"GIF87a", b"GIF89a")),
        ".webp": header[:4] == b"RIFF" and header[8:12] == b"WEBP",
    }
    if extension not in valid_signatures or not valid_signatures[extension]:
        raise ValueError("Choose a valid JPG, PNG, GIF, or WEBP image.")
    upload_dir = Path(current_app.config["UPLOAD_FOLDER"])
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex}{extension}"
    upload.save(upload_dir / stored_name)
    return f"uploads/{stored_name}"


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        connection = sqlite3.connect(current_app.config["DATABASE"])
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        g.db = connection
    return g.db


def init_db(app: Flask) -> None:
    connection = sqlite3.connect(app.config["DATABASE"])
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            email TEXT NOT NULL COLLATE NOCASE UNIQUE,
            phone TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL,
            date_of_birth TEXT NOT NULL DEFAULT '',
            gender TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS password_reset_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            token_hash TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used_at TEXT
        );
        CREATE INDEX IF NOT EXISTS password_reset_tokens_user
            ON password_reset_tokens (user_id, id DESC);
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users (id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            category TEXT NOT NULL,
            image_path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS likes (
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            post_id INTEGER NOT NULL REFERENCES posts (id) ON DELETE CASCADE,
            PRIMARY KEY (user_id, post_id)
        );
        CREATE TABLE IF NOT EXISTS listings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users (id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            category TEXT NOT NULL,
            location TEXT NOT NULL,
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            image_path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS contacts (
            owner_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            contact_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (owner_id, contact_id),
            CHECK (owner_id != contact_id)
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            recipient_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            content TEXT NOT NULL DEFAULT '',
            image_path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (sender_id != recipient_id)
        );
        CREATE TABLE IF NOT EXISTS communities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            creator_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            can_members_post INTEGER NOT NULL DEFAULT 1 CHECK (can_members_post IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS community_members (
            community_id INTEGER NOT NULL REFERENCES communities (id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
            joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (community_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS community_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            community_id INTEGER NOT NULL REFERENCES communities (id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            content TEXT NOT NULL DEFAULT '',
            image_path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS study_lessons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            subject TEXT NOT NULL,
            level TEXT NOT NULL,
            learning_style TEXT NOT NULL,
            title TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_progress'
                CHECK (status IN ('in_progress', 'completed')),
            saved INTEGER NOT NULL DEFAULT 0 CHECK (saved IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS study_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lesson_id INTEGER NOT NULL REFERENCES study_lessons (id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            role TEXT NOT NULL CHECK (role IN ('learner', 'teacher')),
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS study_focus_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
            lesson_id INTEGER NOT NULL REFERENCES study_lessons (id) ON DELETE CASCADE,
            duration_seconds INTEGER NOT NULL CHECK (duration_seconds > 0),
            elapsed_seconds INTEGER NOT NULL DEFAULT 0 CHECK (elapsed_seconds >= 0),
            started_at INTEGER,
            status TEXT NOT NULL CHECK (status IN ('running', 'paused', 'completed', 'ended')),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE UNIQUE INDEX IF NOT EXISTS study_one_running_focus_per_user
            ON study_focus_sessions (user_id) WHERE status = 'running';
        CREATE INDEX IF NOT EXISTS study_lessons_user_updated
            ON study_lessons (user_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS study_messages_lesson_created
            ON study_messages (lesson_id, created_at, id);
        """
    )
    existing_columns = {
        "users": {"avatar_path": "TEXT NOT NULL DEFAULT ''", "bio": "TEXT NOT NULL DEFAULT ''"},
        "posts": {"image_path": "TEXT NOT NULL DEFAULT ''"},
        "listings": {"image_path": "TEXT NOT NULL DEFAULT ''"},
    }
    for table, columns in existing_columns.items():
        present = {
            row[1]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        for column, definition in columns.items():
            if column not in present:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    if connection.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0:
        connection.executemany(
            "INSERT INTO posts (title, content, category) VALUES (?, ?, ?)",
            [
                (
                    "Welcome to Ebusua",
                    "Share local news, ask questions, and help your neighbours discover what is happening nearby.",
                    "announcement",
                ),
                (
                    "What would make your neighbourhood better?",
                    "Tell the community about the improvements, events, or services you would like to see.",
                    "discussion",
                ),
            ],
        )
    if connection.execute("SELECT COUNT(*) FROM listings").fetchone()[0] == 0:
        connection.executemany(
            """
            INSERT INTO listings (title, description, category, location, price_cents)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                ("Handmade woven basket", "A locally crafted basket, made by hand in Accra.", "other", "Accra, Ghana", 8500),
                ("Laptop repair service", "Friendly local computer diagnostics and repair.", "services", "Kumasi, Ghana", 0),
                ("Fresh market produce", "Seasonal fruit and vegetables from local growers.", "food", "Cape Coast, Ghana", 2500),
            ],
        )
    connection.commit()
    connection.close()


app = create_app()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )
