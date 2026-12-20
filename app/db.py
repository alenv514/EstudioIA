import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from app import paths

VALID_FLASHCARD_STATUSES = {"new", "mastered", "needs_review"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    target = db_path or paths.get_db_path()
    conn = sqlite3.connect(target, timeout=15.0)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(db_path: Path | None = None) -> None:
    """Create database tables if they do not already exist and migrate new columns safely."""
    with _session(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS topics (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                folder_name TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                stored_path TEXT,
                external_path TEXT,
                file_sig TEXT NOT NULL DEFAULT '',
                extracted_text TEXT NOT NULL DEFAULT '',
                page_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS summaries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL UNIQUE REFERENCES topics(id) ON DELETE CASCADE,
                content_markdown TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS flashcards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                front TEXT NOT NULL,
                back TEXT NOT NULL,
                source_hint TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'new',
                times_seen INTEGER NOT NULL DEFAULT 0,
                times_missed INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS quiz_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                q_type TEXT NOT NULL,
                question TEXT NOT NULL,
                options_json TEXT NOT NULL DEFAULT '[]',
                correct_answer TEXT NOT NULL,
                explanation TEXT NOT NULL DEFAULT '',
                source_hint TEXT NOT NULL DEFAULT '',
                last_correct INTEGER,
                times_wrong INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS quiz_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                mode TEXT NOT NULL,
                total_questions INTEGER NOT NULL,
                correct_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS mind_maps (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL UNIQUE REFERENCES topics(id) ON DELETE CASCADE,
                map_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS interactive_sites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL UNIQUE REFERENCES topics(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                html_content TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                source_hint TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        _ensure_column(conn, "topics", "folder_name", "TEXT")
        _ensure_column(conn, "sources", "external_path", "TEXT")
        _ensure_column(conn, "sources", "file_sig", "TEXT NOT NULL DEFAULT ''")


def create_topic(title: str, description: str = "", folder_name: str | None = None) -> int:
    """Insert a new study topic and return its ID."""
    clean_title = title.strip()
    if not clean_title:
        raise ValueError("El nombre del tema no puede estar vacío.")
    with _session() as conn:
        cur = conn.execute(
            "INSERT INTO topics (title, description, folder_name, created_at) VALUES (?, ?, ?, ?)",
            (clean_title, description.strip(), folder_name, _now_iso()),
        )
        return int(cur.lastrowid)


def find_topic_by_folder(folder_name: str) -> dict | None:
    """Find an existing topic linked to a folder name or matching title."""
    with _session() as conn:
        row = conn.execute(
            """
            SELECT * FROM topics
            WHERE folder_name = ? OR (folder_name IS NULL AND LOWER(title) = LOWER(?))
            LIMIT 1
            """,
            (folder_name, folder_name),
        ).fetchone()
        return dict(row) if row else None


def list_topics_with_stats() -> list[dict]:
    """Return all topics ordered newest-first alongside study progress counters."""
    with _session() as conn:
        rows = conn.execute(
            """
            SELECT
                t.id,
                t.title,
                t.description,
                t.created_at,
                (SELECT COUNT(*) FROM sources s WHERE s.topic_id = t.id) AS source_count,
                (SELECT COUNT(*) FROM flashcards f WHERE f.topic_id = t.id) AS flashcard_total,
                (SELECT COUNT(*) FROM flashcards f WHERE f.topic_id = t.id AND f.status = 'mastered') AS flashcard_mastered,
                (SELECT COUNT(*) FROM flashcards f WHERE f.topic_id = t.id AND f.status = 'needs_review') AS flashcard_needs_review,
                (SELECT COUNT(*) FROM quiz_questions q WHERE q.topic_id = t.id) AS quiz_total,
                (
                    (SELECT COUNT(*) FROM flashcards f WHERE f.topic_id = t.id AND f.status = 'needs_review')
                    + (SELECT COUNT(*) FROM quiz_questions q WHERE q.topic_id = t.id AND q.last_correct = 0)
                ) AS mistakes_count
            FROM topics t
            ORDER BY t.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def _decode_question_row(row: sqlite3.Row) -> dict:
    item = dict(row)
    try:
        item["options"] = json.loads(item.pop("options_json", "[]"))
    except ValueError:
        item["options"] = []
    return item


def get_topic_detail(topic_id: int) -> dict | None:
    """Return full topic state including sources, summary, cards, quiz, and attempts."""
    with _session() as conn:
        topic = conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
        if topic is None:
            return None
        sources = conn.execute(
            "SELECT * FROM sources WHERE topic_id = ? ORDER BY id DESC",
            (topic_id,),
        ).fetchall()
        summary_row = conn.execute(
            "SELECT content_markdown, updated_at FROM summaries WHERE topic_id = ?",
            (topic_id,),
        ).fetchone()
        cards = conn.execute(
            "SELECT * FROM flashcards WHERE topic_id = ? ORDER BY id ASC",
            (topic_id,),
        ).fetchall()
        questions = conn.execute(
            "SELECT * FROM quiz_questions WHERE topic_id = ? ORDER BY id ASC",
            (topic_id,),
        ).fetchall()
        attempts = conn.execute(
            "SELECT * FROM quiz_attempts WHERE topic_id = ? ORDER BY id DESC LIMIT 10",
            (topic_id,),
        ).fetchall()
        mind_map_row = conn.execute(
            "SELECT map_json, updated_at FROM mind_maps WHERE topic_id = ?",
            (topic_id,),
        ).fetchone()
        site_row = conn.execute(
            "SELECT title, html_content, updated_at FROM interactive_sites WHERE topic_id = ?",
            (topic_id,),
        ).fetchone()
        chat_rows = conn.execute(
            "SELECT * FROM chat_messages WHERE topic_id = ? ORDER BY id ASC",
            (topic_id,),
        ).fetchall()

        cards_list = [dict(c) for c in cards]
        questions_list = [_decode_question_row(q) for q in questions]
        mistakes_count = sum(1 for c in cards_list if c["status"] == "needs_review") + sum(
            1 for q in questions_list if q["last_correct"] == 0
        )

        mind_map = None
        if mind_map_row:
            try:
                mind_map = json.loads(mind_map_row["map_json"])
                mind_map["updated_at"] = mind_map_row["updated_at"]
            except ValueError:
                mind_map = None

        detail = dict(topic)
        detail["sources"] = [dict(s) for s in sources]
        detail["summary"] = dict(summary_row) if summary_row else None
        detail["flashcards"] = cards_list
        detail["quiz_questions"] = questions_list
        detail["recent_attempts"] = [dict(a) for a in attempts]
        detail["mind_map"] = mind_map
        detail["interactive_site"] = dict(site_row) if site_row else None
        detail["chat_messages"] = [dict(m) for m in chat_rows]
        detail["mistakes_count"] = mistakes_count
        return detail


def delete_topic(topic_id: int) -> list[str]:
    """Delete a topic and return internally managed upload paths to unlink."""
    with _session() as conn:
        rows = conn.execute(
            "SELECT stored_path FROM sources WHERE topic_id = ? AND stored_path IS NOT NULL AND external_path IS NULL",
            (topic_id,),
        ).fetchall()
        stored_paths = [r["stored_path"] for r in rows if r["stored_path"]]
        conn.execute("DELETE FROM topics WHERE id = ?", (topic_id,))
        return stored_paths


def add_source(
    topic_id: int,
    kind: str,
    filename: str,
    mime_type: str,
    stored_path: str | None,
    extracted_text: str,
    page_count: int = 0,
    external_path: str | None = None,
    file_sig: str = "",
) -> int:
    """Attach a processed text, PDF, or image source to a topic."""
    with _session() as conn:
        cur = conn.execute(
            """
            INSERT INTO sources
                (topic_id, kind, filename, mime_type, stored_path, external_path, file_sig, extracted_text, page_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                topic_id,
                kind,
                filename,
                mime_type,
                stored_path,
                external_path,
                file_sig,
                extracted_text,
                page_count,
                _now_iso(),
            ),
        )
        return int(cur.lastrowid)


def update_synced_source(source_id: int, extracted_text: str, page_count: int, file_sig: str) -> None:
    """Refresh extracted content and file signature for an updated synced source."""
    with _session() as conn:
        conn.execute(
            """
            UPDATE sources
            SET extracted_text = ?, page_count = ?, file_sig = ?
            WHERE id = ?
            """,
            (extracted_text, page_count, file_sig, source_id),
        )


def list_sources(topic_id: int) -> list[dict]:
    """List all uploaded sources for a topic."""
    with _session() as conn:
        rows = conn.execute(
            "SELECT * FROM sources WHERE topic_id = ? ORDER BY id DESC",
            (topic_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_source(source_id: int) -> dict | None:
    """Fetch a single source record by ID."""
    with _session() as conn:
        row = conn.execute(
            "SELECT * FROM sources WHERE id = ?",
            (source_id,),
        ).fetchone()
        return dict(row) if row else None


def delete_source(source_id: int) -> str | None:
    """Remove a source record and return its managed upload path (never external library files)."""
    with _session() as conn:
        row = conn.execute(
            "SELECT stored_path, external_path FROM sources WHERE id = ?",
            (source_id,),
        ).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        return None if row["external_path"] else row["stored_path"]


def save_summary(topic_id: int, content_markdown: str) -> None:
    """Insert or update the AI-generated summary for a topic."""
    with _session() as conn:
        conn.execute(
            """
            INSERT INTO summaries (topic_id, content_markdown, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(topic_id) DO UPDATE SET
                content_markdown = excluded.content_markdown,
                updated_at = excluded.updated_at
            """,
            (topic_id, content_markdown, _now_iso()),
        )


def save_flashcards(topic_id: int, cards: list[dict]) -> list[int]:
    """Append newly generated flashcards to a topic and return their IDs."""
    now = _now_iso()
    created_ids: list[int] = []
    with _session() as conn:
        for card in cards:
            cur = conn.execute(
                """
                INSERT INTO flashcards (topic_id, front, back, source_hint, status, updated_at)
                VALUES (?, ?, ?, ?, 'new', ?)
                """,
                (
                    topic_id,
                    card["front"].strip(),
                    card["back"].strip(),
                    card.get("source_hint", "").strip(),
                    now,
                ),
            )
            created_ids.append(int(cur.lastrowid))
        return created_ids


def update_flashcard_status(card_id: int, status: str) -> bool:
    """Update a flashcard review status and increment seen/missed counters."""
    if status not in VALID_FLASHCARD_STATUSES:
        raise ValueError(f"Estado inválido de tarjeta: {status}")
    seen_inc = 1 if status in {"mastered", "needs_review"} else 0
    missed_inc = 1 if status == "needs_review" else 0
    with _session() as conn:
        cur = conn.execute(
            """
            UPDATE flashcards
            SET status = ?,
                times_seen = times_seen + ?,
                times_missed = times_missed + ?,
                updated_at = ?
            WHERE id = ?
            """,
            (status, seen_inc, missed_inc, _now_iso(), card_id),
        )
        return cur.rowcount > 0


def save_quiz_questions(topic_id: int, questions: list[dict]) -> list[int]:
    """Append newly generated quiz questions to a topic and return their IDs."""
    now = _now_iso()
    created_ids: list[int] = []
    with _session() as conn:
        for item in questions:
            cur = conn.execute(
                """
                INSERT INTO quiz_questions
                    (topic_id, q_type, question, options_json, correct_answer, explanation, source_hint, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    topic_id,
                    item["q_type"],
                    item["question"].strip(),
                    json.dumps(item.get("options", []), ensure_ascii=False),
                    item["correct_answer"].strip(),
                    item.get("explanation", "").strip(),
                    item.get("source_hint", "").strip(),
                    now,
                ),
            )
            created_ids.append(int(cur.lastrowid))
        return created_ids


def get_quiz_question(question_id: int) -> dict | None:
    """Fetch a single quiz question by ID."""
    with _session() as conn:
        row = conn.execute(
            "SELECT * FROM quiz_questions WHERE id = ?",
            (question_id,),
        ).fetchone()
        return _decode_question_row(row) if row else None


def record_quiz_answer(question_id: int, is_correct: bool) -> bool:
    """Persist whether the latest answer was correct and accumulate miss counts."""
    wrong_inc = 0 if is_correct else 1
    with _session() as conn:
        cur = conn.execute(
            """
            UPDATE quiz_questions
            SET last_correct = ?,
                times_wrong = times_wrong + ?,
                updated_at = ?
            WHERE id = ?
            """,
            (1 if is_correct else 0, wrong_inc, _now_iso(), question_id),
        )
        return cur.rowcount > 0


def record_quiz_attempt(topic_id: int, mode: str, total_questions: int, correct_count: int) -> int:
    """Save a completed quiz or mistake-review session summary."""
    with _session() as conn:
        cur = conn.execute(
            """
            INSERT INTO quiz_attempts (topic_id, mode, total_questions, correct_count, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (topic_id, mode, total_questions, correct_count, _now_iso()),
        )
        return int(cur.lastrowid)


def get_review_mistakes(topic_id: int) -> dict:
    """Return flashcards marked for review and quiz questions last answered incorrectly."""
    with _session() as conn:
        cards = conn.execute(
            "SELECT * FROM flashcards WHERE topic_id = ? AND status = 'needs_review' ORDER BY updated_at DESC",
            (topic_id,),
        ).fetchall()
        questions = conn.execute(
            "SELECT * FROM quiz_questions WHERE topic_id = ? AND last_correct = 0 ORDER BY times_wrong DESC, id ASC",
            (topic_id,),
        ).fetchall()
        return {
            "flashcards": [dict(c) for c in cards],
            "quiz_questions": [_decode_question_row(q) for q in questions],
        }


def clear_flashcards(topic_id: int) -> None:
    """Remove all flashcards belonging to a topic."""
    with _session() as conn:
        conn.execute("DELETE FROM flashcards WHERE topic_id = ?", (topic_id,))


def clear_quiz_questions(topic_id: int) -> None:
    """Remove all quiz questions belonging to a topic."""
    with _session() as conn:
        conn.execute("DELETE FROM quiz_questions WHERE topic_id = ?", (topic_id,))


def save_mind_map(topic_id: int, map_data: dict) -> None:
    """Insert or update the AI-generated mind map JSON for a topic."""
    with _session() as conn:
        conn.execute(
            """
            INSERT INTO mind_maps (topic_id, map_json, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(topic_id) DO UPDATE SET
                map_json = excluded.map_json,
                updated_at = excluded.updated_at
            """,
            (topic_id, json.dumps(map_data, ensure_ascii=False), _now_iso()),
        )


def save_interactive_site(topic_id: int, title: str, html_content: str) -> None:
    """Insert or update the AI-generated interactive study page for a topic."""
    with _session() as conn:
        conn.execute(
            """
            INSERT INTO interactive_sites (topic_id, title, html_content, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(topic_id) DO UPDATE SET
                title = excluded.title,
                html_content = excluded.html_content,
                updated_at = excluded.updated_at
            """,
            (topic_id, title.strip() or "Sitio interactivo", html_content, _now_iso()),
        )


def add_chat_message(topic_id: int, role: str, content: str, source_hint: str = "") -> dict:
    """Persist a single user or assistant chat message for a study topic."""
    clean_role = role.strip().lower()
    if clean_role not in {"user", "assistant"}:
        raise ValueError("Rol de chat inválido.")
    now = _now_iso()
    with _session() as conn:
        cur = conn.execute(
            """
            INSERT INTO chat_messages (topic_id, role, content, source_hint, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (topic_id, clean_role, content.strip(), source_hint.strip(), now),
        )
        msg_id = int(cur.lastrowid)
    return {
        "id": msg_id,
        "topic_id": topic_id,
        "role": clean_role,
        "content": content.strip(),
        "source_hint": source_hint.strip(),
        "created_at": now,
    }


def clear_chat_messages(topic_id: int) -> None:
    """Delete all chat messages belonging to a topic."""
    with _session() as conn:
        conn.execute("DELETE FROM chat_messages WHERE topic_id = ?", (topic_id,))
