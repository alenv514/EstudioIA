import json
import os
import re
import threading
from pathlib import Path
from typing import Callable

from flask import Flask, Response, jsonify, render_template, request, send_file

from app import ai_service, config_store, db, files_service, library_sync, paths, updater_service, version


def _parse_summary_payload(summary_row: dict | None) -> dict | None:
    if not summary_row:
        return None
    raw = summary_row.get("content_markdown", "")
    updated_at = summary_row.get("updated_at", "")
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and "overview" in parsed:
            formulas = parsed.get("formulas")
            return {
                "overview": str(parsed.get("overview", "")),
                "key_points": list(parsed.get("key_points", [])),
                "formulas": list(formulas) if isinstance(formulas, list) else [],
                "study_tips": list(parsed.get("study_tips", [])),
                "updated_at": updated_at,
            }
    except ValueError:
        pass
    return {
        "overview": raw,
        "key_points": [],
        "formulas": [],
        "study_tips": [],
        "updated_at": updated_at,
    }


def _serialize_topic_detail(detail: dict) -> dict:
    detail["summary"] = _parse_summary_payload(detail.get("summary"))
    return detail


def _with_fallback_meta(payload: dict, fallback_used: list[str]) -> dict:
    if fallback_used:
        payload["fallback_model"] = fallback_used[0]
    return payload


def _json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _safe_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _filter_sources_for_generation(detail: dict, data: dict) -> list[dict]:
    if "source_ids" not in data or data["source_ids"] is None:
        return detail["sources"]
    raw_ids = data["source_ids"]
    if not isinstance(raw_ids, list):
        raise ValueError("La selección de archivos es inválida.")
    selected = set()
    for val in raw_ids:
        try:
            selected.add(int(val))
        except (TypeError, ValueError):
            continue
    filtered = [s for s in detail["sources"] if s["id"] in selected]
    if not filtered:
        raise ValueError("Selecciona al menos un archivo o texto para generar.")
    return filtered


def create_app(
    ai_client_factory: Callable | None = None,
    nvidia_requester: Callable | None = None,
    update_requester: Callable | None = None,
    update_launcher: Callable[[Path], None] | None = None,
    update_install_dir: Path | None = None,
    shutdown_cb: Callable[[], None] | None = None,
) -> Flask:
    """Create and configure the local Flask application."""
    app = Flask(
        __name__,
        template_folder=str(paths.get_resource_path("templates")),
        static_folder=str(paths.get_resource_path("static")),
    )
    app.config["MAX_CONTENT_LENGTH"] = 35 * 1024 * 1024
    db.init_db()

    @app.errorhandler(413)
    def handle_payload_too_large(_exc):
        return jsonify({"error": "El tamaño total de los archivos supera el límite permitido (35 MB)."}), 413

    @app.get("/")
    def index():
        return render_template("index.html")

    def _settings_payload(cfg: config_store.AppConfig) -> dict:
        view = config_store.public_config_view(cfg)
        view["app_version"] = version.APP_VERSION
        view["can_self_update"] = updater_service.is_frozen_install() or update_install_dir is not None
        return view

    def _run_with_failover(cfg: config_store.AppConfig, run_fn, fallback_used: list[str]):
        try:
            return run_fn(cfg.provider, cfg.api_key, cfg.model_name, fallback_used)
        except ai_service.AIUserError as primary_err:
            backup = config_store.get_backup_target(cfg)
            if backup is None or not ai_service.should_failover_provider(primary_err):
                raise
            b_provider, b_key, b_model = backup
            b_label = "NVIDIA" if b_provider == "nvidia" else "Gemini"
            backup_fb: list[str] = []
            try:
                result = run_fn(b_provider, b_key, b_model, backup_fb)
            except ai_service.AIUserError as backup_err:
                raise ai_service.AIUserError(
                    f"{primary_err} (El respaldo automático con {b_label} tampoco pudo completar: {backup_err})"
                ) from backup_err
            chosen_model = backup_fb[-1] if backup_fb else b_model
            fallback_used.append(f"{b_label} ({chosen_model})")
            return result

    @app.get("/api/settings")
    def get_settings():
        cfg = config_store.load_config()
        return jsonify(_settings_payload(cfg))

    @app.post("/api/settings/test")
    def test_settings():
        data = _json_body()
        cfg = config_store.load_config()
        raw_key = str(data.get("api_key") or "").strip()
        requested_provider = str(data.get("provider") or "").strip().lower()
        if raw_key:
            candidate_key = raw_key
            provider = config_store.infer_provider(candidate_key, requested_provider)
        else:
            provider = requested_provider if requested_provider in config_store.VALID_PROVIDERS else cfg.provider
            candidate_key = cfg.key_for(provider)
        try:
            models = ai_service.validate_api_key_and_list_models(
                candidate_key,
                provider=provider,
                client_factory=ai_client_factory,
                nvidia_requester=nvidia_requester,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(
            {
                "ok": True,
                "provider": provider,
                "models": models,
                "recommended_model": ai_service.pick_default_model(models, provider=provider),
            }
        )

    @app.post("/api/settings")
    def save_settings():
        data = _json_body()
        cfg = config_store.load_config()
        new_key = str(data.get("api_key") or "").strip()
        requested_provider = str(data.get("provider") or "").strip().lower()
        if new_key:
            provider = config_store.infer_provider(new_key, requested_provider)
            effective_key = new_key
        else:
            provider = requested_provider if requested_provider in config_store.VALID_PROVIDERS else cfg.provider
            effective_key = cfg.key_for(provider)

        default_model = (
            ai_service.FALLBACK_NVIDIA_MODEL if provider == "nvidia" else ai_service.FALLBACK_FLASH_MODEL
        )
        saved_model = cfg.model_for(provider)
        model_name = str(data.get("model_name") or "").strip() or (saved_model if saved_model else default_model)
        library_dir = str(data["library_dir"]).strip() if "library_dir" in data else cfg.library_dir
        if "update_repo" in data:
            try:
                update_repo = updater_service.normalize_update_repo(str(data.get("update_repo") or ""))
            except updater_service.UpdateError as exc:
                return jsonify({"error": str(exc)}), 400
        else:
            update_repo = cfg.update_repo

        if not effective_key and cfg.api_key and requested_provider in config_store.VALID_PROVIDERS and requested_provider != cfg.provider:
            label = "NVIDIA" if provider == "nvidia" else "Gemini"
            return jsonify({"error": f"Pega tu clave de {label} para activar ese proveedor."}), 400
        if not effective_key and "library_dir" not in data and "update_repo" not in data:
            return jsonify({"error": "Ingresa tu clave de API para continuar."}), 400

        saved = config_store.save_config(
            effective_key,
            model_name,
            library_dir=library_dir,
            provider=provider,
            update_repo=update_repo,
        )
        return jsonify(_settings_payload(saved))

    @app.get("/api/update/check")
    def check_update():
        cfg = config_store.load_config()
        repo_param = request.args.get("repo")
        target_repo = cfg.update_repo if repo_param is None else str(repo_param)
        try:
            info = updater_service.check_for_update(target_repo, requester=update_requester)
        except updater_service.UpdateError as exc:
            return jsonify({"error": str(exc)}), 400
        info["can_self_update"] = updater_service.is_frozen_install() or update_install_dir is not None
        return jsonify(info)

    @app.post("/api/update/apply")
    def apply_update():
        cfg = config_store.load_config()
        data = _json_body()
        target_repo = str(data.get("repo") or cfg.update_repo)
        try:
            res = updater_service.install_update_and_schedule_restart(
                target_repo,
                install_dir=update_install_dir,
                requester=update_requester,
                launcher=update_launcher,
            )
        except updater_service.UpdateError as exc:
            return jsonify({"error": str(exc)}), 400

        if res.get("restarting"):
            if shutdown_cb is not None:
                shutdown_cb()
            else:
                threading.Timer(0.35, lambda: os._exit(0)).start()
        return jsonify(res)

    @app.post("/api/library/sync")
    def sync_library():
        result = library_sync.sync_library()
        return jsonify(result)

    @app.get("/api/topics")
    def list_topics():
        return jsonify({"topics": db.list_topics_with_stats()})

    @app.post("/api/topics")
    def create_topic():
        data = _json_body()
        title = str(data.get("title") or "").strip()
        description = str(data.get("description") or "").strip()
        if not title:
            return jsonify({"error": "Escribe un nombre para el tema o prueba."}), 400
        topic_id = db.create_topic(title, description)
        detail = db.get_topic_detail(topic_id)
        return jsonify({"id": topic_id, "topic": _serialize_topic_detail(detail)}), 201

    @app.get("/api/topics/<int:topic_id>")
    def get_topic(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        return jsonify({"topic": _serialize_topic_detail(detail)})

    @app.delete("/api/topics/<int:topic_id>")
    def delete_topic(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        paths_to_remove = db.delete_topic(topic_id)
        for stored_path in paths_to_remove:
            files_service.remove_stored_file(stored_path)
        return jsonify({"ok": True})

    @app.post("/api/topics/<int:topic_id>/sources/text")
    def add_text_source(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        try:
            processed = files_service.process_text_source(
                str(data.get("title", "")), str(data.get("content", ""))
            )
        except files_service.FileValidationError as exc:
            return jsonify({"error": str(exc)}), 400

        source_id = db.add_source(
            topic_id,
            processed.kind,
            processed.filename,
            processed.mime_type,
            processed.stored_path,
            processed.extracted_text,
            processed.page_count,
        )
        return jsonify({"id": source_id, "sources": db.list_sources(topic_id)}), 201

    @app.post("/api/topics/<int:topic_id>/sources/file")
    def add_file_source(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        uploaded = request.files.getlist("file")
        if not uploaded:
            return jsonify({"error": "No seleccionaste ningún archivo."}), 400

        uploads_dir = paths.get_uploads_dir()
        processed_items: list[files_service.ProcessedFile] = []
        try:
            for item in uploaded:
                raw_bytes = item.read()
                processed = files_service.process_uploaded_file(
                    item.filename or "archivo", raw_bytes, uploads_dir
                )
                processed_items.append(processed)
        except files_service.FileValidationError as exc:
            for p in processed_items:
                files_service.remove_stored_file(p.stored_path)
            return jsonify({"error": str(exc)}), 400

        created_ids: list[int] = []
        for processed in processed_items:
            sid = db.add_source(
                topic_id,
                processed.kind,
                processed.filename,
                processed.mime_type,
                processed.stored_path,
                processed.extracted_text,
                processed.page_count,
            )
            created_ids.append(sid)

        return jsonify({"ids": created_ids, "sources": db.list_sources(topic_id)}), 201

    @app.get("/api/sources/<int:source_id>/file")
    def preview_source_file(source_id: int):
        row = db.get_source(source_id)
        if not row or not row["stored_path"]:
            return jsonify({"error": "Archivo no disponible."}), 404
        file_path = Path(row["stored_path"])
        if not file_path.is_file():
            return jsonify({"error": "El archivo ya no existe en disco."}), 404
        return send_file(file_path, mimetype=row["mime_type"], download_name=row["filename"])

    @app.delete("/api/sources/<int:source_id>")
    def delete_source(source_id: int):
        stored_path = db.delete_source(source_id)
        if stored_path is None:
            return jsonify({"ok": True})
        files_service.remove_stored_file(stored_path)
        return jsonify({"ok": True})

    @app.post("/api/topics/<int:topic_id>/generate/summary")
    def generate_summary(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        try:
            selected_sources = _filter_sources_for_generation(detail, data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        cfg = config_store.load_config()
        fallback_used: list[str] = []
        try:
            summary_out = _run_with_failover(
                cfg,
                lambda p, k, m, fb: ai_service.generate_summary(
                    k,
                    m,
                    detail["title"],
                    selected_sources,
                    provider=p,
                    client_factory=ai_client_factory,
                    nvidia_requester=nvidia_requester,
                    fallback_used=fb,
                ),
                fallback_used,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400

        db.save_summary(topic_id, summary_out.model_dump_json())
        updated = _serialize_topic_detail(db.get_topic_detail(topic_id))
        return jsonify(_with_fallback_meta({"summary": updated["summary"]}, fallback_used))

    @app.post("/api/topics/<int:topic_id>/generate/flashcards")
    def generate_flashcards(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        try:
            selected_sources = _filter_sources_for_generation(detail, data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        count = _safe_int(data.get("count"), 12)
        cfg = config_store.load_config()
        fallback_used: list[str] = []
        try:
            cards = _run_with_failover(
                cfg,
                lambda p, k, m, fb: ai_service.generate_flashcards(
                    k,
                    m,
                    detail["title"],
                    selected_sources,
                    count=count,
                    provider=p,
                    client_factory=ai_client_factory,
                    nvidia_requester=nvidia_requester,
                    fallback_used=fb,
                ),
                fallback_used,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400

        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "El tema fue eliminado mientras se generaban las tarjetas."}), 404
        created_ids = db.save_flashcards(topic_id, [c.model_dump() for c in cards])
        refreshed = db.get_topic_detail(topic_id)
        created_set = set(created_ids)
        created_cards = [c for c in refreshed["flashcards"] if c["id"] in created_set]
        return jsonify(_with_fallback_meta({"flashcards": created_cards}, fallback_used))

    @app.post("/api/topics/<int:topic_id>/generate/quiz")
    def generate_quiz(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        try:
            selected_sources = _filter_sources_for_generation(detail, data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        count = _safe_int(data.get("count"), 10)
        include_short = bool(data.get("include_short", True))
        cfg = config_store.load_config()
        fallback_used: list[str] = []
        try:
            questions = _run_with_failover(
                cfg,
                lambda p, k, m, fb: ai_service.generate_quiz(
                    k,
                    m,
                    detail["title"],
                    selected_sources,
                    count=count,
                    include_short=include_short,
                    provider=p,
                    client_factory=ai_client_factory,
                    nvidia_requester=nvidia_requester,
                    fallback_used=fb,
                ),
                fallback_used,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400

        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "El tema fue eliminado mientras se generaba el quiz."}), 404
        created_ids = db.save_quiz_questions(topic_id, [q.model_dump() for q in questions])
        refreshed = db.get_topic_detail(topic_id)
        created_set = set(created_ids)
        created_questions = [q for q in refreshed["quiz_questions"] if q["id"] in created_set]
        return jsonify(_with_fallback_meta({"quiz_questions": created_questions}, fallback_used))

    @app.post("/api/flashcards/<int:card_id>/status")
    def update_flashcard_status(card_id: int):
        data = _json_body()
        status = str(data.get("status") or "").strip()
        try:
            updated = db.update_flashcard_status(card_id, status)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not updated:
            return jsonify({"error": "Tarjeta no encontrada."}), 404
        return jsonify({"ok": True, "status": status})

    @app.post("/api/quiz/<int:question_id>/answer")
    def answer_quiz_question(question_id: int):
        question = db.get_quiz_question(question_id)
        if question is None:
            return jsonify({"error": "Pregunta no encontrada."}), 404
        data = request.get_json(silent=True) or {}
        user_answer = str(data.get("answer") or "")

        fallback_used: list[str] = []
        if question["q_type"] == "mcq":
            is_correct = user_answer.strip().casefold() == question["correct_answer"].strip().casefold()
            feedback = (
                "¡Correcto!" if is_correct else f"La respuesta correcta es: {question['correct_answer']}."
            )
        else:
            cfg = config_store.load_config()
            try:
                eval_res = _run_with_failover(
                    cfg,
                    lambda p, k, m, fb: ai_service.evaluate_short_answer(
                        k,
                        m,
                        question["question"],
                        question["correct_answer"],
                        user_answer,
                        provider=p,
                        client_factory=ai_client_factory,
                        nvidia_requester=nvidia_requester,
                        fallback_used=fb,
                    ),
                    fallback_used,
                )
            except ai_service.AIUserError as exc:
                return jsonify({"error": str(exc)}), 400
            is_correct = eval_res.is_correct
            feedback = eval_res.feedback

        db.record_quiz_answer(question_id, is_correct)
        return jsonify(
            _with_fallback_meta(
                {
                    "is_correct": is_correct,
                    "correct_answer": question["correct_answer"],
                    "explanation": question["explanation"],
                    "feedback": feedback,
                    "source_hint": question["source_hint"],
                },
                fallback_used,
            )
        )

    @app.post("/api/topics/<int:topic_id>/attempts")
    def save_attempt(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        mode = str(data.get("mode") or "quiz")
        total = _safe_int(data.get("total_questions"), 0)
        correct = _safe_int(data.get("correct_count"), 0)
        attempt_id = db.record_quiz_attempt(topic_id, mode, total, correct)
        return jsonify({"id": attempt_id}), 201

    @app.get("/api/topics/<int:topic_id>/mistakes")
    def get_mistakes(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        return jsonify(db.get_review_mistakes(topic_id))

    @app.delete("/api/topics/<int:topic_id>/flashcards")
    def delete_topic_flashcards(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        db.clear_flashcards(topic_id)
        return jsonify({"ok": True})

    @app.delete("/api/topics/<int:topic_id>/quiz")
    def delete_topic_quiz(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        db.clear_quiz_questions(topic_id)
        return jsonify({"ok": True})

    @app.post("/api/topics/<int:topic_id>/generate/mindmap")
    def generate_mindmap(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        try:
            selected_sources = _filter_sources_for_generation(detail, data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        cfg = config_store.load_config()
        fallback_used: list[str] = []
        try:
            mm_out = _run_with_failover(
                cfg,
                lambda p, k, m, fb: ai_service.generate_mind_map(
                    k,
                    m,
                    detail["title"],
                    selected_sources,
                    provider=p,
                    client_factory=ai_client_factory,
                    nvidia_requester=nvidia_requester,
                    fallback_used=fb,
                ),
                fallback_used,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400

        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "El tema fue eliminado mientras se generaba el mapa mental."}), 404
        db.save_mind_map(topic_id, mm_out.model_dump())
        refreshed = db.get_topic_detail(topic_id)
        return jsonify(_with_fallback_meta({"mind_map": refreshed["mind_map"]}, fallback_used))

    @app.post("/api/topics/<int:topic_id>/generate/site")
    def generate_site(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        try:
            selected_sources = _filter_sources_for_generation(detail, data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        cfg = config_store.load_config()
        fallback_used: list[str] = []
        try:
            site_out = _run_with_failover(
                cfg,
                lambda p, k, m, fb: ai_service.generate_interactive_site(
                    k,
                    m,
                    detail["title"],
                    selected_sources,
                    provider=p,
                    client_factory=ai_client_factory,
                    nvidia_requester=nvidia_requester,
                    fallback_used=fb,
                ),
                fallback_used,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400

        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "El tema fue eliminado mientras se generaba el sitio."}), 404
        db.save_interactive_site(topic_id, site_out.title, site_out.html_content)
        refreshed = db.get_topic_detail(topic_id)
        return jsonify(_with_fallback_meta({"interactive_site": refreshed["interactive_site"]}, fallback_used))

    @app.get("/api/topics/<int:topic_id>/site/preview")
    def preview_site(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None or not detail.get("interactive_site"):
            return jsonify({"error": "Todavía no hay un sitio interactivo generado para este tema."}), 404
        site = detail["interactive_site"]
        return Response(
            site["html_content"],
            mimetype="text/html; charset=utf-8",
            headers={
                "Content-Security-Policy": "sandbox allow-scripts",
                "Cache-Control": "no-store",
            },
        )

    @app.get("/api/topics/<int:topic_id>/site/download")
    def download_site(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None or not detail.get("interactive_site"):
            return jsonify({"error": "Todavía no hay un sitio interactivo generado para este tema."}), 404
        site = detail["interactive_site"]
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", detail["title"]).strip("_") or "estudio"
        return Response(
            site["html_content"],
            mimetype="text/html; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="sitio_{slug}.html"'},
        )

    @app.post("/api/topics/<int:topic_id>/chat")
    def send_chat_message(topic_id: int):
        detail = db.get_topic_detail(topic_id)
        if detail is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        data = _json_body()
        clean_msg = str(data.get("message") or "").strip()
        if not clean_msg:
            return jsonify({"error": "Escribe una pregunta para conversar con la IA."}), 400
        try:
            selected_sources = _filter_sources_for_generation(detail, data)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        cfg = config_store.load_config()
        fallback_used: list[str] = []
        history = detail.get("chat_messages", [])[-8:]
        try:
            chat_out = _run_with_failover(
                cfg,
                lambda p, k, m, fb: ai_service.answer_topic_question(
                    k,
                    m,
                    detail["title"],
                    selected_sources,
                    clean_msg,
                    history=history,
                    provider=p,
                    client_factory=ai_client_factory,
                    nvidia_requester=nvidia_requester,
                    fallback_used=fb,
                ),
                fallback_used,
            )
        except ai_service.AIUserError as exc:
            return jsonify({"error": str(exc)}), 400

        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "El tema fue eliminado mientras se generaba la respuesta."}), 404
        user_msg = db.add_chat_message(topic_id, "user", clean_msg)
        assistant_msg = db.add_chat_message(topic_id, "assistant", chat_out.reply, chat_out.source_hint)
        refreshed = db.get_topic_detail(topic_id)
        return jsonify(
            _with_fallback_meta(
                {
                    "user_message": user_msg,
                    "assistant_message": assistant_msg,
                    "chat_messages": refreshed["chat_messages"],
                },
                fallback_used,
            )
        )

    @app.delete("/api/topics/<int:topic_id>/chat")
    def clear_topic_chat(topic_id: int):
        if db.get_topic_detail(topic_id) is None:
            return jsonify({"error": "Tema no encontrado."}), 404
        db.clear_chat_messages(topic_id)
        return jsonify({"ok": True})

    return app
