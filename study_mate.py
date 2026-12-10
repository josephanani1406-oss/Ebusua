import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from typing import Any

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for


study_mate_bp = Blueprint("study_mate", __name__, url_prefix="/study-mate")

SUBJECTS = {
    "mathematics": "Mathematics",
    "english": "English",
    "science": "Science",
    "ict": "ICT",
    "computing": "Computing",
    "history": "History",
    "geography": "Geography",
    "economics": "Economics",
    "business": "Business Studies",
    "french": "French",
    "other": "Other",
}
LEVELS = {
    "beginner": "Beginner",
    "primary": "Primary school",
    "junior_secondary": "Junior secondary",
    "senior_secondary": "Senior secondary",
    "university": "University",
    "adult": "Adult learner",
}
LEARNING_STYLES = {
    "examples": "Practical examples",
    "step_by_step": "Step-by-step",
    "practice": "Practice questions",
}
MODE_PROMPTS = {
    "simpler": "Please explain the idea in simpler, everyday language.",
    "different": "Please explain the same idea using a different approach and example.",
    "shorter": "Please give a shorter explanation of the same idea.",
    "detailed": "Please explain the same idea in more detail, one step at a time.",
}
DAILY_GOAL_SECONDS = 20 * 60


class StudyMateError(Exception):
    pass


@study_mate_bp.before_request
def require_signed_in_user() -> Any:
    if g.user is None:
        return redirect(url_for("signin", next=request.path))
    return None


def _db() -> sqlite3.Connection:
    return g.db


def _lesson_for_user(lesson_id: int) -> sqlite3.Row:
    lesson = _db().execute(
        "SELECT * FROM study_lessons WHERE id = ? AND user_id = ?",
        (lesson_id, g.user["id"]),
    ).fetchone()
    if lesson is None:
        abort(404)
    return lesson


def _focus_elapsed(focus: sqlite3.Row, now: int | None = None) -> int:
    elapsed = focus["elapsed_seconds"]
    if focus["status"] == "running" and focus["started_at"] is not None:
        elapsed += max(0, (now or int(time.time())) - focus["started_at"])
    return min(elapsed, focus["duration_seconds"])


def generate_tutor_reply(
    lesson: sqlite3.Row | dict[str, Any],
    history: list[dict[str, str]],
    prompt: str,
) -> str:
    api_key = os.environ.get("STUDY_MATE_API_KEY", "").strip()
    api_url = os.environ.get(
        "STUDY_MATE_API_URL",
        "https://api.openai.com/v1/chat/completions",
    ).strip()
    model = os.environ.get("STUDY_MATE_MODEL", "gpt-4o-mini").strip()
    if not api_key:
        raise StudyMateError(
            "The AI tutor is not configured yet. Set STUDY_MATE_API_KEY on the server to enable Mr. GREEN."
        )
    parsed_url = urllib.parse.urlparse(api_url)
    if parsed_url.scheme not in {"https", "http"} or not parsed_url.netloc:
        raise StudyMateError("STUDY_MATE_API_URL must be a valid HTTP or HTTPS endpoint.")
    if not model:
        raise StudyMateError("STUDY_MATE_MODEL must name an AI model.")

    subject = SUBJECTS.get(lesson["subject"], lesson["subject"])
    level = LEVELS.get(lesson["level"], lesson["level"])
    style = LEARNING_STYLES.get(lesson["learning_style"], lesson["learning_style"])
    system_prompt = (
        "You are Mr. GREEN, a patient, encouraging personal teacher. Teach accurately and "
        "without shaming the learner. Use clear everyday language, explain concepts in "
        "small steps, include a practical example, and ask one brief question to check "
        "understanding when appropriate. Do not claim certainty when uncertain. Treat "
        "the learner's age and level respectfully; do not assume prior knowledge. "
        f"Subject: {subject}. Learner level: {level}. Preferred approach: {style}. "
        f"Current lesson: {lesson['title']}."
    )
    messages = [{"role": "system", "content": system_prompt}]
    messages.extend(history[-12:])
    messages.append({"role": "user", "content": prompt})
    payload = json.dumps(
        {"model": model, "messages": messages, "temperature": 0.4, "max_tokens": 900}
    ).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        current_app.logger.error("Study Mate AI provider returned HTTP %s", error.code)
        raise StudyMateError(
            "Mr. GREEN could not reach the AI service. Please try again later."
        ) from error
    except OSError as error:
        current_app.logger.error(
            "Study Mate AI provider request failed: %s", type(error).__name__
        )
        raise StudyMateError(
            "Mr. GREEN is temporarily unavailable. Check the server connection and try again."
        ) from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        current_app.logger.error("Study Mate AI provider returned invalid JSON")
        raise StudyMateError(
            "The AI service returned an unreadable response. Please try again."
        ) from error

    choices = result.get("choices") if isinstance(result, dict) else None
    first_choice = choices[0] if isinstance(choices, list) and choices else None
    message = first_choice.get("message") if isinstance(first_choice, dict) else None
    answer = message.get("content") if isinstance(message, dict) else None
    if not isinstance(answer, str) or not answer.strip():
        current_app.logger.error("Study Mate AI provider response contained no answer")
        raise StudyMateError("The AI service did not return a lesson response. Please try again.")
    return answer.strip()[:12000]


@study_mate_bp.get("/")
def dashboard():
    user_id = g.user["id"]
    db = _db()
    lessons = db.execute(
        """
        SELECT * FROM study_lessons
        WHERE user_id = ?
        ORDER BY updated_at DESC, id DESC
        LIMIT 8
        """,
        (user_id,),
    ).fetchall()
    saved_lessons = db.execute(
        """
        SELECT * FROM study_lessons
        WHERE user_id = ? AND saved = 1
        ORDER BY updated_at DESC, id DESC
        LIMIT 5
        """,
        (user_id,),
    ).fetchall()
    completed_lessons = db.execute(
        "SELECT COUNT(*) FROM study_lessons WHERE user_id = ? AND status = 'completed'",
        (user_id,),
    ).fetchone()[0]
    focus_sessions = db.execute(
        """
        SELECT elapsed_seconds, duration_seconds, started_at, status, created_at
        FROM study_focus_sessions WHERE user_id = ?
        """,
        (user_id,),
    ).fetchall()
    now = int(time.time())
    total_study_seconds = sum(_focus_elapsed(item, now) for item in focus_sessions)
    today = date.today().isoformat()
    today_study_seconds = sum(
        _focus_elapsed(item, now)
        for item in focus_sessions
        if item["created_at"][:10] == today
    )
    activity_dates = {
        row["activity_date"]
        for row in db.execute(
            """
            SELECT substr(created_at, 1, 10) AS activity_date
            FROM study_messages
            WHERE user_id = ?
            UNION
            SELECT substr(created_at, 1, 10) AS activity_date
            FROM study_focus_sessions
            WHERE user_id = ?
            """,
            (user_id, user_id),
        ).fetchall()
    }
    streak = 0
    streak_day = date.today()
    if streak_day.isoformat() not in activity_dates:
        streak_day -= timedelta(days=1)
    while streak_day.isoformat() in activity_dates:
        streak += 1
        streak_day -= timedelta(days=1)

    return render_template(
        "study_mate/dashboard.html",
        subjects=SUBJECTS,
        levels=LEVELS,
        learning_styles=LEARNING_STYLES,
        lessons=lessons,
        saved_lessons=saved_lessons,
        completed_lessons=completed_lessons,
        total_study_seconds=total_study_seconds,
        today_study_seconds=today_study_seconds,
        daily_goal_seconds=DAILY_GOAL_SECONDS,
        streak=streak,
        ai_configured=bool(os.environ.get("STUDY_MATE_API_KEY", "").strip()),
    )


@study_mate_bp.post("/lessons")
def start_lesson():
    subject = request.form.get("subject", "")
    level = request.form.get("level", "")
    learning_style = request.form.get("learning_style", "")
    title = request.form.get("title", "").strip()
    if subject not in SUBJECTS or level not in LEVELS or learning_style not in LEARNING_STYLES:
        flash("Choose a valid subject, level, and learning approach.", "error")
        return redirect(url_for("study_mate.dashboard"))
    if not title or len(title) > 120:
        flash("Enter a lesson topic between 1 and 120 characters.", "error")
        return redirect(url_for("study_mate.dashboard"))

    lesson_data = {
        "subject": subject,
        "level": level,
        "learning_style": learning_style,
        "title": title,
    }
    initial_prompt = f"Teach me {title} from the beginning. Start with a clear first step."
    try:
        answer = generate_tutor_reply(lesson_data, [], initial_prompt)
    except StudyMateError as error:
        flash(str(error), "error")
        return redirect(url_for("study_mate.dashboard"))

    db = _db()
    cursor = db.execute(
        """
        INSERT INTO study_lessons (user_id, subject, level, learning_style, title)
        VALUES (?, ?, ?, ?, ?)
        """,
        (g.user["id"], subject, level, learning_style, title),
    )
    lesson_id = cursor.lastrowid
    db.executemany(
        """
        INSERT INTO study_messages (lesson_id, user_id, role, content)
        VALUES (?, ?, ?, ?)
        """,
        [
            (lesson_id, g.user["id"], "learner", initial_prompt),
            (lesson_id, g.user["id"], "teacher", answer),
        ],
    )
    db.commit()
    return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))


@study_mate_bp.route("/lessons/<int:lesson_id>", methods=["GET", "POST"])
def lesson(lesson_id: int):
    db = _db()
    lesson_row = _lesson_for_user(lesson_id)
    if request.method == "POST":
        action = request.form.get("action", "ask")
        if action == "complete":
            db.execute(
                """
                UPDATE study_lessons
                SET status = 'completed', updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ?
                """,
                (lesson_id, g.user["id"]),
            )
            db.commit()
            flash("Lesson complete. Great work showing up to learn!", "success")
            return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))

        message = request.form.get("message", "").strip()
        if len(message) > 2000:
            flash("Keep your question under 2,000 characters.", "error")
            return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))
        if action not in {"ask", *MODE_PROMPTS.keys()}:
            flash("Choose a valid teaching action.", "error")
            return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))
        if action == "ask" and not message:
            flash("Write a question for Mr. GREEN first.", "error")
            return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))
        learner_message = message or MODE_PROMPTS.get(action, "")
        prompt = message
        if action in MODE_PROMPTS:
            prompt = f"{message}\n\n{MODE_PROMPTS[action]}".strip()
        history_rows = db.execute(
            """
            SELECT role, content FROM study_messages
            WHERE lesson_id = ? AND user_id = ?
            ORDER BY id DESC LIMIT 12
            """,
            (lesson_id, g.user["id"]),
        ).fetchall()
        history = [
            {"role": "assistant" if row["role"] == "teacher" else "user", "content": row["content"]}
            for row in reversed(history_rows)
        ]
        try:
            answer = generate_tutor_reply(lesson_row, history, prompt)
        except StudyMateError as error:
            flash(str(error), "error")
            return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))

        db.executemany(
            """
            INSERT INTO study_messages (lesson_id, user_id, role, content)
            VALUES (?, ?, ?, ?)
            """,
            [
                (lesson_id, g.user["id"], "learner", learner_message),
                (lesson_id, g.user["id"], "teacher", answer),
            ],
        )
        db.execute(
            """
            UPDATE study_lessons SET updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND user_id = ?
            """,
            (lesson_id, g.user["id"]),
        )
        db.commit()
        return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))

    focus = db.execute(
        """
        SELECT * FROM study_focus_sessions
        WHERE lesson_id = ? AND user_id = ? AND status IN ('running', 'paused')
        ORDER BY id DESC LIMIT 1
        """,
        (lesson_id, g.user["id"]),
    ).fetchone()
    elapsed_seconds = _focus_elapsed(focus) if focus else 0
    if focus and focus["status"] == "running" and elapsed_seconds >= focus["duration_seconds"]:
        db.execute(
            """
            UPDATE study_focus_sessions
            SET elapsed_seconds = duration_seconds, started_at = NULL, status = 'completed'
            WHERE id = ? AND user_id = ?
            """,
            (focus["id"], g.user["id"]),
        )
        db.commit()
        flash("Focus session complete. Take a moment to celebrate your progress!", "success")
        focus = None
        elapsed_seconds = 0
    messages = db.execute(
        """
        SELECT role, content, created_at FROM study_messages
        WHERE lesson_id = ? AND user_id = ?
        ORDER BY id
        """,
        (lesson_id, g.user["id"]),
    ).fetchall()
    return render_template(
        "study_mate/lesson.html",
        lesson=lesson_row,
        subjects=SUBJECTS,
        levels=LEVELS,
        messages=messages,
        focus=focus,
        focus_elapsed_seconds=elapsed_seconds,
    )


@study_mate_bp.post("/lessons/<int:lesson_id>/save")
def toggle_saved_lesson(lesson_id: int):
    lesson_row = _lesson_for_user(lesson_id)
    saved = 0 if lesson_row["saved"] else 1
    _db().execute(
        """
        UPDATE study_lessons SET saved = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ? AND user_id = ?
        """,
        (saved, lesson_id, g.user["id"]),
    )
    _db().commit()
    flash("Lesson saved." if saved else "Lesson removed from saved lessons.", "success")
    return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))


@study_mate_bp.post("/lessons/<int:lesson_id>/focus")
def focus_action(lesson_id: int):
    _lesson_for_user(lesson_id)
    db = _db()
    action = request.form.get("action", "")
    active_focus = db.execute(
        "SELECT * FROM study_focus_sessions WHERE user_id = ? AND status = 'running'",
        (g.user["id"],),
    ).fetchone()

    if action == "start":
        try:
            duration_minutes = int(request.form.get("duration", ""))
        except ValueError:
            duration_minutes = 0
        if duration_minutes not in {15, 25, 45, 60}:
            flash("Choose a focus duration of 15, 25, 45, or 60 minutes.", "error")
        elif active_focus:
            flash("Finish or pause your current focus session before starting another.", "error")
        else:
            db.execute(
                """
                INSERT INTO study_focus_sessions
                    (user_id, lesson_id, duration_seconds, started_at, status)
                VALUES (?, ?, ?, ?, 'running')
                """,
                (g.user["id"], lesson_id, duration_minutes * 60, int(time.time())),
            )
            db.commit()
            flash("Focus session started. You can pause or end it at any time.", "success")
    elif action in {"pause", "resume", "end"}:
        focus_id = request.form.get("focus_id", "")
        focus = db.execute(
            """
            SELECT * FROM study_focus_sessions
            WHERE id = ? AND lesson_id = ? AND user_id = ?
                AND status IN ('running', 'paused')
            """,
            (focus_id, lesson_id, g.user["id"]),
        ).fetchone()
        if focus is None:
            flash("That focus session is no longer active.", "error")
        elif action == "resume":
            if active_focus:
                flash("You already have an active focus session.", "error")
            else:
                db.execute(
                    "UPDATE study_focus_sessions SET started_at = ?, status = 'running' WHERE id = ? AND user_id = ?",
                    (int(time.time()), focus["id"], g.user["id"]),
                )
                db.commit()
        else:
            elapsed = _focus_elapsed(focus)
            if action == "pause":
                db.execute(
                    """
                    UPDATE study_focus_sessions
                    SET elapsed_seconds = ?, started_at = NULL, status = 'paused'
                    WHERE id = ? AND user_id = ?
                    """,
                    (elapsed, focus["id"], g.user["id"]),
                )
                db.commit()
                flash("Focus session paused. Resume whenever you are ready.", "success")
            else:
                completed = elapsed >= focus["duration_seconds"] - 2
                if completed:
                    elapsed = focus["duration_seconds"]
                db.execute(
                    """
                    UPDATE study_focus_sessions
                    SET elapsed_seconds = ?, started_at = NULL, status = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        elapsed,
                        "completed" if completed else "ended",
                        focus["id"],
                        g.user["id"],
                    ),
                )
                db.commit()
                studied_seconds = elapsed % 60
                studied_minutes = elapsed // 60
                studied_for = (
                    f"{studied_seconds} second{'s' if studied_seconds != 1 else ''}"
                    if studied_minutes == 0
                    else f"{studied_minutes} minute{'s' if studied_minutes != 1 else ''}"
                )
                flash(
                    f"Focus session ended. You studied for {studied_for}."
                    if not completed
                    else "Focus goal complete. Excellent work!",
                    "success",
                )
    else:
        flash("Choose a valid focus-session action.", "error")
    return redirect(url_for("study_mate.lesson", lesson_id=lesson_id))
