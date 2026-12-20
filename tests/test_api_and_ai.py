import io
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from werkzeug.serving import make_server

from app import ai_service, config_store, db, server


class FakeModelsAPI:
    def __init__(self, responses=None, model_ids=None, error=None, error_by_model=None):
        self.responses = list(responses or [])
        self.model_ids = model_ids or ["models/gemini-2.5-flash", "models/gemini-2.5-pro"]
        self.error = error
        self.error_by_model = dict(error_by_model or {})
        self.calls = []

    def list(self):
        if self.error:
            raise self.error
        return [
            SimpleNamespace(name=mid, supported_actions=["generateContent"])
            for mid in self.model_ids
        ]

    def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.error:
            raise self.error
        if model in self.error_by_model:
            raise self.error_by_model[model]
        payload = self.responses.pop(0)
        return SimpleNamespace(text=json.dumps(payload))


class FakeFilesAPI:
    def __init__(self, error=None):
        self.error = error
        self.uploads = []
        self.deleted = []

    def upload(self, *, file, config=None):
        if self.error:
            raise self.error
        self.uploads.append({"is_stream": isinstance(file, io.IOBase), "config": config})
        return SimpleNamespace(name=f"files/mock-{len(self.uploads)}")

    def delete(self, *, name):
        self.deleted.append(name)


class FakeGenAIClient:
    def __init__(self, models_api, files_api=None):
        self.models = models_api
        self.files = files_api or FakeFilesAPI()


class AIServiceAndFlaskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.prev_data_dir = os.environ.get("ESTUDIO_IA_DATA_DIR")
        os.environ["ESTUDIO_IA_DATA_DIR"] = self.temp_dir.name
        db.init_db()

    def tearDown(self) -> None:
        if self.prev_data_dir is None:
            os.environ.pop("ESTUDIO_IA_DATA_DIR", None)
        else:
            os.environ["ESTUDIO_IA_DATA_DIR"] = self.prev_data_dir
        self.temp_dir.cleanup()

    def test_validate_key_discovers_flash_models_first(self) -> None:
        fake_models = FakeModelsAPI(
            model_ids=["models/gemini-2.5-pro", "models/gemini-2.5-flash-lite", "models/gemini-2.5-flash"]
        )
        models = ai_service.validate_api_key_and_list_models(
            "AIzaFakeKey123",
            client_factory=lambda _key: FakeGenAIClient(fake_models),
        )
        self.assertEqual(models[0], "gemini-2.5-flash")
        self.assertIn("gemini-2.5-flash-lite", models)

    def test_missing_api_key_raises_user_friendly_error(self) -> None:
        with self.assertRaises(ai_service.AIUserError) as ctx:
            ai_service.generate_summary("", "gemini-2.5-flash", "Biología", [])
        self.assertIn("clave", str(ctx.exception).lower())

    def test_rate_limit_429_maps_to_friendly_ai_error(self) -> None:
        fake_models = FakeModelsAPI(error=RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"))
        with self.assertRaises(ai_service.AIUserError) as ctx:
            ai_service.generate_summary(
                "AIzaFake",
                "gemini-2.5-flash",
                "Biología",
                [{"kind": "text", "filename": "temario.txt", "extracted_text": "ADN y ARN", "stored_path": None, "mime_type": "text/plain"}],
                client_factory=lambda _key: FakeGenAIClient(fake_models),
            )
        self.assertIn("límite", str(ctx.exception).lower())

    def test_flask_end_to_end_study_and_mistakes_flow(self) -> None:
        summary_payload = {
            "overview": "Estudia replicación, transcripción y traducción del ADN.",
            "key_points": ["ADN tiene timina", "ARN tiene uracilo"],
            "study_tips": ["Dibuja el flujo ADN -> ARN -> Proteína"],
        }
        cards_payload = {
            "cards": [
                {"front": "¿Azúcar del ARN?", "back": "Ribosa", "source_hint": "Temario Biología"},
                {"front": "¿Dónde ocurre la glucólisis?", "back": "Citoplasma", "source_hint": "Temario Biología"},
            ]
        }
        quiz_payload = {
            "questions": [
                {
                    "q_type": "mcq",
                    "question": "¿Qué base reemplaza a la timina en el ARN?",
                    "options": ["Adenina", "Uracilo", "Guanina", "Citosina"],
                    "correct_answer": "Uracilo",
                    "explanation": "El ARN usa uracilo en lugar de timina.",
                    "source_hint": "Temario Biología",
                },
                {
                    "q_type": "short",
                    "question": "Define reactivo limitante.",
                    "options": [],
                    "correct_answer": "El reactivo que se consume primero y limita la cantidad de producto.",
                    "explanation": "Determina el rendimiento máximo.",
                    "source_hint": "Temario Química",
                },
            ]
        }
        eval_payload = {"is_correct": True, "feedback": "Respuesta correcta y clara."}

        fake_models = FakeModelsAPI(
            responses=[summary_payload, cards_payload, quiz_payload, eval_payload]
        )
        config_store.save_config("AIzaTestKey1234", "gemini-2.5-flash")

        flask_app = server.create_app(ai_client_factory=lambda _key: FakeGenAIClient(fake_models))
        client = flask_app.test_client()

        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("EstudioIA", home.get_data(as_text=True))

        res_topic = client.post("/api/topics", json={"title": "Admisión UTA Salud", "description": "Biología y Química"})
        self.assertEqual(res_topic.status_code, 201)
        topic_id = res_topic.get_json()["id"]

        img = Image.new("RGB", (24, 24), color=(255, 255, 255))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")
        img_buf.seek(0)
        res_upload = client.post(
            f"/api/topics/{topic_id}/sources/file",
            data={"file": (img_buf, "temario_uta.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res_upload.status_code, 201)

        res_sum = client.post(f"/api/topics/{topic_id}/generate/summary")
        self.assertEqual(res_sum.status_code, 200)
        self.assertEqual(res_sum.get_json()["summary"]["key_points"][0], "ADN tiene timina")

        res_cards = client.post(f"/api/topics/{topic_id}/generate/flashcards", json={"count": 2})
        self.assertEqual(res_cards.status_code, 200)
        cards = res_cards.get_json()["flashcards"]
        self.assertEqual(len(cards), 2)

        client.post(f"/api/flashcards/{cards[0]['id']}/status", json={"status": "needs_review"})
        client.post(f"/api/flashcards/{cards[1]['id']}/status", json={"status": "mastered"})

        res_quiz = client.post(f"/api/topics/{topic_id}/generate/quiz", json={"count": 2})
        self.assertEqual(res_quiz.status_code, 200)
        questions = res_quiz.get_json()["quiz_questions"]

        ans_mcq = client.post(f"/api/quiz/{questions[0]['id']}/answer", json={"answer": "Adenina"})
        self.assertEqual(ans_mcq.status_code, 200)
        self.assertFalse(ans_mcq.get_json()["is_correct"])

        ans_short = client.post(
            f"/api/quiz/{questions[1]['id']}/answer",
            json={"answer": "Es el que se acaba primero en la reacción."},
        )
        self.assertEqual(ans_short.status_code, 200)
        self.assertTrue(ans_short.get_json()["is_correct"])

        mistakes = client.get(f"/api/topics/{topic_id}/mistakes").get_json()
        self.assertEqual([c["id"] for c in mistakes["flashcards"]], [cards[0]["id"]])
        self.assertEqual([q["id"] for q in mistakes["quiz_questions"]], [questions[0]["id"]])

        # Confirm multimodal image part was sent to Gemini
        self.assertTrue(len(fake_models.calls) >= 3)

        # Clear flashcards and quiz questions cleanly
        self.assertEqual(client.delete(f"/api/topics/{topic_id}/flashcards").status_code, 200)
        self.assertEqual(client.delete(f"/api/topics/{topic_id}/quiz").status_code, 200)
        after_clear = client.get(f"/api/topics/{topic_id}").get_json()["topic"]
        self.assertEqual(after_clear["flashcards"], [])
        self.assertEqual(after_clear["quiz_questions"], [])

    def test_corrupt_pdf_upload_returns_400_without_crashing(self) -> None:
        flask_app = server.create_app()
        client = flask_app.test_client()
        topic_id = client.post("/api/topics", json={"title": "Prueba"}).get_json()["id"]

        res = client.post(
            f"/api/topics/{topic_id}/sources/file",
            data={"file": (io.BytesIO(b"corrupto"), "roto.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("error", res.get_json())

    def test_ephemeral_local_http_server_serves_ui(self) -> None:
        flask_app = server.create_app()
        srv = make_server("127.0.0.1", 0, flask_app, threaded=True)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                body = resp.read().decode("utf-8")
                self.assertIn("EstudioIA", body)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_multi_file_upload_rolls_back_db_and_disk_on_partial_failure(self) -> None:
        flask_app = server.create_app()
        client = flask_app.test_client()
        topic_id = client.post("/api/topics", json={"title": "Rollback"}).get_json()["id"]

        img = Image.new("RGB", (16, 16), color=(255, 255, 255))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")
        img_buf.seek(0)

        res = client.post(
            f"/api/topics/{topic_id}/sources/file",
            data={
                "file": [
                    (img_buf, "buena.png"),
                    (io.BytesIO(b"not-a-pdf"), "mala.pdf"),
                ]
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 400)
        detail = client.get(f"/api/topics/{topic_id}").get_json()["topic"]
        self.assertEqual(detail["sources"], [])
        uploads_dir = Path(self.temp_dir.name) / "uploads"
        self.assertEqual(list(uploads_dir.iterdir()) if uploads_dir.exists() else [], [])

    def test_large_file_uses_binary_stream_upload_and_translates_upload_errors(self) -> None:
        large_file = Path(self.temp_dir.name) / "Biología_Admisión.pdf"
        large_file.write_bytes(b"%PDF-1.4")

        fake_models = FakeModelsAPI(
            responses=[{"overview": "OK", "key_points": ["P1"], "study_tips": ["T1"]}]
        )
        fake_files = FakeFilesAPI()
        prev_limit = ai_service.INLINE_FILE_LIMIT_BYTES
        ai_service.INLINE_FILE_LIMIT_BYTES = 2
        try:
            out = ai_service.generate_summary(
                "AIzaFake",
                "gemini-2.5-flash",
                "Biología",
                [
                    {
                        "kind": "pdf",
                        "filename": "Biología_Admisión.pdf",
                        "mime_type": "application/pdf",
                        "stored_path": str(large_file),
                        "extracted_text": "",
                    }
                ],
                client_factory=lambda _k: FakeGenAIClient(fake_models, fake_files),
            )
            self.assertEqual(out.overview, "OK")
            self.assertEqual(len(fake_files.uploads), 1)
            self.assertTrue(fake_files.uploads[0]["is_stream"])
            self.assertEqual(fake_files.uploads[0]["config"]["mime_type"], "application/pdf")
            self.assertEqual(fake_files.deleted, ["files/mock-1"])

            failing_files = FakeFilesAPI(error=RuntimeError("429 RESOURCE_EXHAUSTED"))
            with self.assertRaises(ai_service.AIUserError) as ctx:
                ai_service.generate_summary(
                    "AIzaFake",
                    "gemini-2.5-flash",
                    "Biología",
                    [
                        {
                            "kind": "pdf",
                            "filename": "Biología_Admisión.pdf",
                            "mime_type": "application/pdf",
                            "stored_path": str(large_file),
                            "extracted_text": "",
                        }
                    ],
                    client_factory=lambda _k: FakeGenAIClient(fake_models, failing_files),
                )
            self.assertIn("límite", str(ctx.exception).lower())
        finally:
            ai_service.INLINE_FILE_LIMIT_BYTES = prev_limit

    def test_http_error_paths_and_mastering_mistakes_via_endpoints(self) -> None:
        bad_key_client = FakeGenAIClient(FakeModelsAPI(error=RuntimeError("401 UNAUTHENTICATED")))
        flask_app = server.create_app(ai_client_factory=lambda _k: bad_key_client)
        client = flask_app.test_client()

        test_key_res = client.post("/api/settings/test", json={"api_key": "bad-key"})
        self.assertEqual(test_key_res.status_code, 400)
        self.assertIn("válida", test_key_res.get_json()["error"].lower())

        topic_id = client.post("/api/topics", json={"title": "Química"}).get_json()["id"]
        no_key_gen = client.post(f"/api/topics/{topic_id}/generate/summary")
        self.assertEqual(no_key_gen.status_code, 400)

        q_ids = db.save_quiz_questions(
            topic_id,
            [
                {
                    "q_type": "mcq",
                    "question": "pH neutro?",
                    "options": ["1", "7", "10", "14"],
                    "correct_answer": "7",
                    "explanation": "7 es neutro.",
                    "source_hint": "Química",
                }
            ],
        )
        client.post(f"/api/quiz/{q_ids[0]}/answer", json={"answer": "1"})
        self.assertEqual(len(client.get(f"/api/topics/{topic_id}/mistakes").get_json()["quiz_questions"]), 1)

        client.post(f"/api/quiz/{q_ids[0]}/answer", json={"answer": "7"})
        self.assertEqual(client.get(f"/api/topics/{topic_id}/mistakes").get_json()["quiz_questions"], [])

        attempt_res = client.post(
            f"/api/topics/{topic_id}/attempts",
            json={"mode": "mistakes", "total_questions": 1, "correct_count": 1},
        )
        self.assertEqual(attempt_res.status_code, 201)

        flask_app.config["MAX_CONTENT_LENGTH"] = 32
        too_big = client.post(
            f"/api/topics/{topic_id}/sources/file",
            data={"file": (io.BytesIO(b"x" * 128), "grande.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(too_big.status_code, 413)
        self.assertIn("límite", too_big.get_json()["error"].lower())

    def test_library_sync_endpoint_and_selective_source_ids_generation(self) -> None:
        lib_dir = Path(self.temp_dir.name) / "Materiales"
        subj = lib_dir / "Biología"
        subj.mkdir(parents=True)
        (subj / "unidad1.txt").write_text("Célula eucariota y procariota.", encoding="utf-8")
        (subj / "unidad2.txt").write_text("Fotosíntesis y ciclo de Calvin.", encoding="utf-8")

        prev_lib = os.environ.get("ESTUDIO_IA_LIBRARY_DIR")
        os.environ["ESTUDIO_IA_LIBRARY_DIR"] = str(lib_dir)
        try:
            fake_models = FakeModelsAPI(
                responses=[{"overview": "Solo U1", "key_points": ["Eucariota"], "study_tips": ["Repasa"]}]
            )
            config_store.save_config("AIzaFakeKey1234", "gemini-2.5-flash")
            flask_app = server.create_app(ai_client_factory=lambda _k: FakeGenAIClient(fake_models))
            client = flask_app.test_client()

            sync_res = client.post("/api/library/sync")
            self.assertEqual(sync_res.status_code, 200)
            self.assertEqual(sync_res.get_json()["added"], 2)

            topics = client.get("/api/topics").get_json()["topics"]
            self.assertEqual(len(topics), 1)
            topic_id = topics[0]["id"]
            sources = client.get(f"/api/topics/{topic_id}").get_json()["topic"]["sources"]
            u1_source = next(s for s in sources if s["filename"] == "unidad1.txt")

            # Empty source_ids selection rejected with 400
            empty_sel = client.post(
                f"/api/topics/{topic_id}/generate/summary",
                json={"source_ids": []},
            )
            self.assertEqual(empty_sel.status_code, 400)

            # Selecting only unidad1.txt sends only unidad1.txt to Gemini
            gen_res = client.post(
                f"/api/topics/{topic_id}/generate/summary",
                json={"source_ids": [u1_source["id"]]},
            )
            self.assertEqual(gen_res.status_code, 200)
            sent_text = " ".join(str(part) for part in fake_models.calls[0]["contents"])
            self.assertIn("unidad1.txt", sent_text)
            self.assertNotIn("unidad2.txt", sent_text)
        finally:
            if prev_lib is None:
                os.environ.pop("ESTUDIO_IA_LIBRARY_DIR", None)
            else:
                os.environ["ESTUDIO_IA_LIBRARY_DIR"] = prev_lib

    def test_generate_mindmap_and_interactive_site_endpoints(self) -> None:
        mindmap_payload = {
            "center_topic": "Química BGU",
            "center_summary": "pH, biomoléculas y estequiometría",
            "branches": [
                {
                    "title": "pH y fluidos",
                    "summary": "Ácidos y bases",
                    "nodes": [
                        {
                            "title": "Escala de pH",
                            "detail": "Menor a 7 ácido, 7 neutro, mayor a 7 básico.",
                            "keywords": ["Ácido", "Base", "Neutralización"],
                        }
                    ],
                }
            ],
        }
        site_payload = {
            "title": "Sitio Interactivo de Química",
            "html_content": "```html\n<!DOCTYPE html><html><body><main>pH fisiológico</main></body></html>\n```",
        }
        fake_models = FakeModelsAPI(responses=[mindmap_payload, site_payload])
        config_store.save_config("AIzaFakeKey1234", "gemini-2.5-flash")
        flask_app = server.create_app(ai_client_factory=lambda _k: FakeGenAIClient(fake_models))
        client = flask_app.test_client()

        topic_id = client.post("/api/topics", json={"title": "Química BGU"}).get_json()["id"]
        client.post(
            f"/api/topics/{topic_id}/sources/text",
            json={"title": "Temario", "content": "pH fisiológico y neutralización."},
        )

        # Download before generating returns 404
        missing_dl = client.get(f"/api/topics/{topic_id}/site/download")
        self.assertEqual(missing_dl.status_code, 404)
        missing_prev = client.get(f"/api/topics/{topic_id}/site/preview")
        self.assertEqual(missing_prev.status_code, 404)

        mm_res = client.post(f"/api/topics/{topic_id}/generate/mindmap", json={})
        self.assertEqual(mm_res.status_code, 200)
        self.assertEqual(mm_res.get_json()["mind_map"]["center_topic"], "Química BGU")

        site_res = client.post(f"/api/topics/{topic_id}/generate/site", json={})
        self.assertEqual(site_res.status_code, 200)
        site_data = site_res.get_json()["interactive_site"]
        self.assertEqual(site_data["title"], "Sitio Interactivo de Química")
        self.assertTrue(site_data["html_content"].startswith("<!DOCTYPE html>"))
        self.assertNotIn("```", site_data["html_content"])

        with client.get(f"/api/topics/{topic_id}/site/preview") as prev_res:
            self.assertEqual(prev_res.status_code, 200)
            self.assertIn("sandbox allow-scripts", prev_res.headers.get("Content-Security-Policy", ""))
            self.assertIn("no-store", prev_res.headers.get("Cache-Control", ""))
            self.assertIn("pH fisiológico", prev_res.get_data(as_text=True))

        dl_res = client.get(f"/api/topics/{topic_id}/site/download")
        self.assertEqual(dl_res.status_code, 200)
        self.assertIn("attachment", dl_res.headers.get("Content-Disposition", "").lower())
        self.assertIn("pH fisiológico", dl_res.get_data(as_text=True))

        with client.get("/") as home_res:
            home_html = home_res.get_data(as_text=True)
        for token in (
            'id="mindmap-card"',
            'id="btn-mm-fullscreen"',
            'id="btn-mm-expand"',
            'id="btn-mm-collapse"',
            'id="site-card"',
            'id="btn-site-fullscreen"',
            'id="btn-site-reload"',
        ):
            self.assertIn(token, home_html)
        with client.get("/static/styles.css") as css_res:
            css_text = css_res.get_data(as_text=True)
        self.assertIn("minmax(0, 1fr)", css_text)
        self.assertIn(".panel-fullscreen", css_text)
        self.assertIn("max-height: calc(100vh - 32px);", css_text)

    def test_desktop_api_has_no_public_window_reference_for_pywebview_reflection(self) -> None:
        import main

        api_obj = main.DesktopApi()
        public_attrs = [name for name in dir(api_obj) if not name.startswith("_")]
        self.assertEqual(sorted(public_attrs), ["pick_folder", "save_html_file"])

    def test_nvidia_provider_validates_models_generates_study_materials_and_handles_safety_503(self) -> None:
        calls = []

        captured_calls = []

        def fake_nvidia_requester(method, url, headers=None, json_body=None, timeout=60):
            captured_calls.append({"method": method, "url": url, "json_body": json_body})
            calls.append({"method": method, "url": url, "json": json_body})
            if method == "GET" and url.endswith("/models"):
                return SimpleNamespace(
                    status_code=200,
                    ok=True,
                    text="",
                    json=lambda: {
                        "data": [
                            {"id": "nvidia/nv-embedqa-mistral-7b-v2"},
                            {"id": "nvidia/nemotron-3.5-lightning-30b-a3b"},
                            {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b"},
                        ]
                    },
                )
            msg = json_body["messages"][-1]["content"]
            if isinstance(msg, list):
                return SimpleNamespace(
                    status_code=503,
                    ok=False,
                    text='{"error":{"message":"content safety screening is temporarily unavailable"}}',
                    json=lambda: {"error": {"message": "content safety screening is temporarily unavailable"}},
                )
            return SimpleNamespace(
                status_code=200,
                ok=True,
                text="",
                json=lambda: {
                    "choices": [
                        {
                            "message": {
                                "content": "```json\n"
                                + json.dumps(
                                    {
                                        "overview": "Resumen de ácidos y bases con NVIDIA.",
                                        "key_points": ["pH < 7 es ácido"],
                                        "study_tips": ["Repasa neutralización"],
                                    }
                                )
                                + "\n```"
                            }
                        }
                    ]
                },
            )

        flask_app = server.create_app(nvidia_requester=fake_nvidia_requester)
        client = flask_app.test_client()

        test_res = client.post(
            "/api/settings/test",
            json={"provider": "nvidia", "api_key": "nvapi-fake-1234"},
        )
        self.assertEqual(test_res.status_code, 200)
        models = test_res.get_json()["models"]
        self.assertEqual(models[0], "nvidia/nemotron-3.5-super-vl-120b-a12b")
        self.assertNotIn("nvidia/nv-embedqa-mistral-7b-v2", models)

        save_res = client.post(
            "/api/settings",
            json={
                "provider": "nvidia",
                "api_key": "nvapi-fake-1234",
                "model_name": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            },
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertEqual(save_res.get_json()["provider"], "nvidia")

        topic_id = client.post("/api/topics", json={"title": "Química"}).get_json()["id"]
        client.post(
            f"/api/topics/{topic_id}/sources/text",
            json={"title": "Notas", "content": "Los ácidos tienen pH menor a 7."},
        )

        sum_res = client.post(f"/api/topics/{topic_id}/generate/summary", json={})
        self.assertEqual(sum_res.status_code, 200)
        self.assertEqual(sum_res.get_json()["summary"]["overview"], "Resumen de ácidos y bases con NVIDIA.")
        chat_calls = [c for c in captured_calls if c["url"].endswith("/chat/completions")]
        self.assertEqual(chat_calls[0]["json_body"].get("chat_template_kwargs"), {"enable_thinking": False})
        user_prompt = chat_calls[0]["json_body"]["messages"][1]["content"]
        self.assertIn('"overview"', user_prompt)
        self.assertNotIn('"properties"', user_prompt)

        img = Image.new("RGB", (16, 16), color=(255, 255, 255))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")
        img_buf.seek(0)
        client.post(
            f"/api/topics/{topic_id}/sources/file",
            data={"file": (img_buf, "captura.png")},
            content_type="multipart/form-data",
        )
        img_err = client.post(f"/api/topics/{topic_id}/generate/summary", json={})
        self.assertEqual(img_err.status_code, 400)
        self.assertIn("imágenes", img_err.get_json()["error"].lower())

    def test_gemini_rotates_automatically_to_next_model_on_rate_limit_and_reports_fallback(self) -> None:
        fake_models = FakeModelsAPI(
            model_ids=["models/gemini-2.5-flash", "models/gemini-2.5-flash-lite", "models/gemini-2.5-pro"],
            error_by_model={"gemini-2.5-flash": RuntimeError("429 RESOURCE_EXHAUSTED")},
            responses=[
                {
                    "overview": "Resumen generado con modelo de respaldo.",
                    "key_points": ["Punto 1"],
                    "study_tips": ["Tip 1"],
                }
            ],
        )
        flask_app = server.create_app(ai_client_factory=lambda _k: FakeGenAIClient(fake_models))
        client = flask_app.test_client()

        client.post(
            "/api/settings",
            json={"provider": "gemini", "api_key": "AIzaFakeKey123", "model_name": "gemini-2.5-flash"},
        )
        topic_id = client.post("/api/topics", json={"title": "Biología"}).get_json()["id"]
        client.post(f"/api/topics/{topic_id}/sources/text", json={"title": "Notas", "content": "ADN y ARN."})

        res = client.post(f"/api/topics/{topic_id}/generate/summary", json={})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["summary"]["overview"], "Resumen generado con modelo de respaldo.")
        self.assertEqual(body.get("fallback_model"), "gemini-2.5-flash-lite")
        self.assertEqual([c["model"] for c in fake_models.calls], ["gemini-2.5-flash", "gemini-2.5-flash-lite"])
        self.assertEqual(config_store.load_config().model_name, "gemini-2.5-flash")

    def test_nvidia_rotates_automatically_on_retryable_failure_and_stops_on_401(self) -> None:
        chat_models_tried = []
        mode = {"auth_fail": False}

        def fake_nvidia_requester(method, url, headers=None, json_body=None, timeout=60):
            if url.endswith("/models"):
                chat_models_tried.append("LIST_MODELS")
                return SimpleNamespace(
                    status_code=200,
                    ok=True,
                    text="",
                    json=lambda: {
                        "data": [
                            {"id": "nvidia/nemotron-3.5-super-vl-120b-a12b"},
                            {"id": "nvidia/nemotron-3.5-lightning-30b-a3b"},
                        ]
                    },
                )
            model = json_body["model"]
            chat_models_tried.append(model)
            if mode["auth_fail"]:
                return SimpleNamespace(status_code=401, ok=False, text="Unauthorized", json=dict)
            if model == "nvidia/nemotron-3.5-super-vl-120b-a12b":
                return SimpleNamespace(status_code=429, ok=False, text="Too Many Requests", json=dict)
            content = (
                {"is_correct": True, "feedback": "Bien explicado con respaldo."}
                if "Evalúa si el estudiante" in json_body["messages"][1]["content"]
                else {"overview": "Resumen automático con Lightning.", "key_points": ["K1"], "study_tips": ["T1"]}
            )
            return SimpleNamespace(
                status_code=200,
                ok=True,
                text="",
                json=lambda c=content: {"choices": [{"message": {"content": json.dumps(c)}}]},
            )

        flask_app = server.create_app(nvidia_requester=fake_nvidia_requester)
        client = flask_app.test_client()
        client.post(
            "/api/settings",
            json={
                "provider": "nvidia",
                "api_key": "nvapi-fake-1234",
                "model_name": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            },
        )
        topic_id = client.post("/api/topics", json={"title": "Química"}).get_json()["id"]
        client.post(f"/api/topics/{topic_id}/sources/text", json={"title": "pH", "content": "pH neutro es 7."})

        res = client.post(f"/api/topics/{topic_id}/generate/summary", json={})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["summary"]["overview"], "Resumen automático con Lightning.")
        self.assertEqual(body.get("fallback_model"), "nvidia/nemotron-3.5-lightning-30b-a3b")
        self.assertEqual(
            chat_models_tried,
            [
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "LIST_MODELS",
                "nvidia/nemotron-3.5-lightning-30b-a3b",
            ],
        )

        fb = []
        eval_res = ai_service.evaluate_short_answer(
            "nvapi-fake-1234",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "¿Qué pH es neutro?",
            "pH 7",
            "7",
            provider="nvidia",
            nvidia_requester=fake_nvidia_requester,
            fallback_used=fb,
        )
        self.assertTrue(eval_res.is_correct)
        self.assertEqual(fb, ["nvidia/nemotron-3.5-lightning-30b-a3b"])

        chat_models_tried.clear()
        mode["auth_fail"] = True
        with self.assertRaises(ai_service.AIUserError):
            ai_service.generate_summary(
                "nvapi-bad",
                "nvidia/nemotron-3.5-super-vl-120b-a12b",
                "Química",
                [{"kind": "text", "filename": "t.txt", "extracted_text": "pH"}],
                provider="nvidia",
                nvidia_requester=fake_nvidia_requester,
            )
        self.assertEqual(chat_models_tried, ["nvidia/nemotron-3.5-super-vl-120b-a12b"])

    def test_json_parser_recovers_unescaped_latex_fractions_and_symbols(self) -> None:
        malformed_json = (
            '{"overview": "Concentración $M = \\frac{n}{V}$ con $\\text{pH} = -\\log[\\text{H}^+]$ '
            'y reacción $A \\rightarrow B$ usando $\\beta \\cdot \\sqrt{x}$ y \\neq.",\n'
            '"key_points": ["Usa $$\\frac{C_1 V_1}{C_2}$$ paso a paso"],\n'
            '"formulas": [{"name": "Molaridad", "formula_latex": "$$M = \\frac{n}{V}$$", '
            '"variables": ["$n$: moles", "$V$: volumen"], '
            '"how_to_use": "Divide $n$ entre $V$ en litros.", '
            '"example": "$$M = \\frac{2}{0.5} = 4$$"}],\n'
            '"study_tips": ["Comprueba unidades."]}'
        )
        # Simulate literal single-backslash LaTeX emitted inside JSON string values
        raw_model_text = malformed_json.replace("\\\\", "\\")
        parsed = ai_service._parse_json_with_schema(raw_model_text, ai_service.StudySummaryOutput)
        self.assertIn(r"\frac{n}{V}", parsed.overview)
        self.assertIn(r"\text{pH}", parsed.overview)
        self.assertIn(r"\log", parsed.overview)
        self.assertIn(r"\rightarrow", parsed.overview)
        self.assertIn(r"\beta", parsed.overview)
        self.assertIn(r"\sqrt{x}", parsed.overview)
        self.assertEqual(parsed.formulas[0].name, "Molaridad")
        self.assertEqual(parsed.formulas[0].formula_latex, r"$$M = \frac{n}{V}$$")

    def test_summary_formulas_roundtrip_and_backward_compatibility(self) -> None:
        fake_models = FakeModelsAPI(
            responses=[
                {
                    "overview": "Resumen de pH.",
                    "key_points": ["El agua pura tiene pH 7."],
                    "formulas": [
                        {
                            "name": "Definición de pH",
                            "formula_latex": r"$$\text{pH} = -\log[\text{H}^+]$$",
                            "variables": [r"$[\text{H}^+]$: concentración molar de protones (mol/L)"],
                            "how_to_use": "Sustituye la concentración en mol/L y calcula el logaritmo negativo.",
                            "example": r"Si $[\text{H}^+] = 10^{-3}$, entonces $\text{pH} = 3$.",
                        }
                    ],
                    "study_tips": ["Recuerda que a menor pH, mayor acidez."],
                }
            ]
        )
        flask_app = server.create_app(ai_client_factory=lambda _k: FakeGenAIClient(fake_models))
        client = flask_app.test_client()
        client.post("/api/settings", json={"api_key": "AIzaFake", "model_name": "gemini-2.5-flash"})
        topic_id = client.post("/api/topics", json={"title": "Ácidos y Bases"}).get_json()["id"]
        client.post(f"/api/topics/{topic_id}/sources/text", json={"title": "pH", "content": "pH = -log[H+]"})

        res = client.post(f"/api/topics/{topic_id}/generate/summary", json={})
        self.assertEqual(res.status_code, 200)
        summary = res.get_json()["summary"]
        self.assertEqual(len(summary["formulas"]), 1)
        self.assertEqual(summary["formulas"][0]["name"], "Definición de pH")
        self.assertEqual(summary["formulas"][0]["formula_latex"], r"$$\text{pH} = -\log[\text{H}^+]$$")

        legacy_topic_id = db.create_topic("Legado", "")
        db.save_summary(legacy_topic_id, json.dumps({"overview": "Viejo", "key_points": ["K"], "study_tips": ["T"]}))
        legacy_detail = client.get(f"/api/topics/{legacy_topic_id}").get_json()["topic"]
        self.assertEqual(legacy_detail["summary"]["formulas"], [])

    def test_katex_vendor_assets_are_linked_and_served_offline(self) -> None:
        flask_app = server.create_app()
        client = flask_app.test_client()
        html = client.get("/").get_data(as_text=True)
        self.assertIn("/static/vendor/katex/katex.min.css", html)
        self.assertIn("/static/vendor/katex/katex.min.js", html)
        self.assertIn("/static/vendor/katex/auto-render.min.js", html)

        for asset_path in (
            "/static/vendor/katex/katex.min.css",
            "/static/vendor/katex/katex.min.js",
            "/static/vendor/katex/auto-render.min.js",
        ):
            resp = client.get(asset_path)
            self.assertEqual(resp.status_code, 200, msg=f"Missing offline asset {asset_path}")
            resp.close()

    def test_gemini_quota_exhaustion_fails_over_automatically_to_saved_nvidia_and_keeps_both_keys(self) -> None:
        fake_models = FakeModelsAPI(
            error=RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded"),
            model_ids=["models/gemini-2.5-flash", "models/gemini-2.5-flash-lite"],
        )
        nvidia_calls = []

        def fake_nvidia_requester(method, url, headers=None, json_body=None, timeout=60):
            if url.endswith("/models"):
                return SimpleNamespace(
                    status_code=200,
                    ok=True,
                    text="",
                    json=lambda: {"data": [{"id": "nvidia/nemotron-3.5-super-vl-120b-a12b"}]},
                )
            nvidia_calls.append(json_body["model"])
            payload = {
                "overview": "Resumen generado con NVIDIA de respaldo.",
                "key_points": ["Punto 1"],
                "formulas": [],
                "study_tips": ["Tip 1"],
            }
            return SimpleNamespace(
                status_code=200,
                ok=True,
                text="",
                json=lambda: {"choices": [{"message": {"content": json.dumps(payload)}}]},
            )

        flask_app = server.create_app(
            ai_client_factory=lambda _k: FakeGenAIClient(fake_models),
            nvidia_requester=fake_nvidia_requester,
        )
        client = flask_app.test_client()

        client.post(
            "/api/settings",
            json={
                "provider": "nvidia",
                "api_key": "nvapi-backup-1111",
                "model_name": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            },
        )
        client.post(
            "/api/settings",
            json={
                "provider": "gemini",
                "api_key": "AIzaPrimary2222",
                "model_name": "gemini-2.5-flash",
            },
        )

        # Switching back to NVIDIA without typing a key must test/save using preserved key
        test_nv = client.post("/api/settings/test", json={"provider": "nvidia", "api_key": ""})
        self.assertEqual(test_nv.status_code, 200)
        self.assertEqual(test_nv.get_json()["provider"], "nvidia")

        settings_view = client.get("/api/settings").get_json()
        self.assertEqual(settings_view["provider"], "gemini")
        self.assertTrue(settings_view["providers"]["gemini"]["configured"])
        self.assertTrue(settings_view["providers"]["nvidia"]["configured"])

        topic_id = client.post("/api/topics", json={"title": "Química"}).get_json()["id"]
        client.post(f"/api/topics/{topic_id}/sources/text", json={"title": "pH", "content": "pH = -log[H+]"})

        gen_res = client.post(f"/api/topics/{topic_id}/generate/summary", json={})
        self.assertEqual(gen_res.status_code, 200)
        body = gen_res.get_json()
        self.assertEqual(body["summary"]["overview"], "Resumen generado con NVIDIA de respaldo.")
        self.assertEqual(body["fallback_model"], "NVIDIA (nvidia/nemotron-3.5-super-vl-120b-a12b)")
        self.assertEqual(nvidia_calls, ["nvidia/nemotron-3.5-super-vl-120b-a12b"])
        self.assertEqual(config_store.load_config().provider, "gemini")

        # Switching back to NVIDIA without pasting key switches primary cleanly
        sw = client.post("/api/settings", json={"provider": "nvidia", "api_key": ""})
        self.assertEqual(sw.status_code, 200)
        self.assertEqual(sw.get_json()["provider"], "nvidia")

    def test_topic_chat_endpoint_uses_selected_sources_history_and_failover(self) -> None:
        fake_models = FakeModelsAPI(
            responses=[
                {
                    "reply": r"La molaridad es $$M = \frac{n}{V}$$ donde $n$ son moles y $V$ el volumen en litros.",
                    "source_hint": "06_Estequiometria.pdf",
                }
            ],
            error_by_model={},
        )
        # Second call hits Gemini 429 so backup NVIDIA handles multi-turn follow-up
        call_state = {"count": 0}
        orig_gen = fake_models.generate_content

        def flaky_gemini_gen(model, contents, config):
            call_state["count"] += 1
            if call_state["count"] == 1:
                return orig_gen(model, contents, config)
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota exceeded")

        fake_models.generate_content = flaky_gemini_gen
        nvidia_prompts = []

        def fake_nvidia_requester(method, url, headers=None, json_body=None, timeout=60):
            if url.endswith("/models"):
                return SimpleNamespace(
                    status_code=200,
                    ok=True,
                    text="",
                    json=lambda: {"data": [{"id": "nvidia/nemotron-3.5-super-vl-120b-a12b"}]},
                )
            nvidia_prompts.append(json_body["messages"][1]["content"])
            return SimpleNamespace(
                status_code=200,
                ok=True,
                text="",
                json=lambda: {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "reply": r"Despejas los moles multiplicando: $n = M \cdot V$.",
                                        "source_hint": "06_Estequiometria.pdf",
                                    }
                                )
                            }
                        }
                    ]
                },
            )

        flask_app = server.create_app(
            ai_client_factory=lambda _k: FakeGenAIClient(fake_models),
            nvidia_requester=fake_nvidia_requester,
        )
        client = flask_app.test_client()
        client.post("/api/settings", json={"provider": "nvidia", "api_key": "nvapi-backup-1111"})
        client.post("/api/settings", json={"provider": "gemini", "api_key": "AIzaPrimary2222"})

        topic_id = client.post("/api/topics", json={"title": "Soluciones"}).get_json()["id"]
        src1 = client.post(
            f"/api/topics/{topic_id}/sources/text",
            json={"title": "06_Estequiometria.pdf", "content": "M = n / V"},
        ).get_json()["sources"][0]["id"]

        empty_msg = client.post(f"/api/topics/{topic_id}/chat", json={"message": "   "})
        self.assertEqual(empty_msg.status_code, 400)

        r1 = client.post(
            f"/api/topics/{topic_id}/chat",
            json={"message": "¿Qué es la molaridad?", "source_ids": [src1]},
        )
        self.assertEqual(r1.status_code, 200)
        b1 = r1.get_json()
        self.assertEqual(len(b1["chat_messages"]), 2)
        self.assertEqual(b1["assistant_message"]["source_hint"], "06_Estequiometria.pdf")
        self.assertIn(r"\frac{n}{V}", b1["assistant_message"]["content"])

        r2 = client.post(
            f"/api/topics/{topic_id}/chat",
            json={"message": "¿Y cómo despejo n?", "source_ids": [src1]},
        )
        self.assertEqual(r2.status_code, 200)
        b2 = r2.get_json()
        self.assertEqual(b2["fallback_model"], "NVIDIA (nvidia/nemotron-3.5-super-vl-120b-a12b)")
        self.assertEqual(len(b2["chat_messages"]), 4)
        self.assertIn("¿Qué es la molaridad?", nvidia_prompts[0])

        clr = client.delete(f"/api/topics/{topic_id}/chat")
        self.assertEqual(clr.status_code, 200)
        self.assertEqual(client.get(f"/api/topics/{topic_id}").get_json()["topic"]["chat_messages"], [])

        html = client.get("/").get_data(as_text=True)
        self.assertIn('data-tab="chat"', html)
        self.assertIn('id="tab-chat"', html)

    def test_chat_retrieval_optimizes_tokens_finds_matching_pdf_beyond_70k_and_avoids_pdf_bytes(self) -> None:
        pdf_path = Path(self.temp_dir.name) / "08_Estequiometria.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n%%EOF")
        distractor = ("La fotosíntesis transforma energía lumínica en energía química en los cloroplastos. " * 600).strip()
        sources = [
            {"kind": "pdf", "filename": "01_Bio_1.pdf", "stored_path": str(pdf_path), "extracted_text": distractor},
            {"kind": "pdf", "filename": "02_Bio_2.pdf", "stored_path": str(pdf_path), "extracted_text": distractor},
            {"kind": "pdf", "filename": "03_Bio_3.pdf", "stored_path": str(pdf_path), "extracted_text": distractor},
            {
                "kind": "pdf",
                "filename": "08_Estequiometria.pdf",
                "stored_path": str(pdf_path),
                "extracted_text": (
                    "Introducción general de laboratorio.\n\n"
                    "Cálculo de molaridad: La molaridad ($M$) expresa los moles de soluto por litro de disolución "
                    "mediante la ecuación $$M = \\frac{n}{V}$$."
                ),
            },
        ]

        fake_models = FakeModelsAPI(
            responses=[{"reply": r"Usa $$M = \frac{n}{V}$$.", "source_hint": "08_Estequiometria.pdf"}]
        )
        fake_files = FakeFilesAPI()
        res_gem = ai_service.answer_topic_question(
            "AIzaFake",
            "gemini-2.5-flash",
            "Química",
            sources,
            "¿Cómo se calcula la molaridad?",
            provider="gemini",
            client_factory=lambda _k: FakeGenAIClient(fake_models, fake_files),
        )
        self.assertEqual(res_gem.source_hint, "08_Estequiometria.pdf")
        self.assertEqual(fake_files.uploads, [])
        gem_contents = fake_models.calls[0]["contents"]
        # Must NOT send raw PDF Part bytes when extracted_text is available for retrieval
        self.assertTrue(all(isinstance(part, str) for part in gem_contents))
        joined_gem = "\n".join(gem_contents)
        self.assertIn("moles de soluto", joined_gem)
        self.assertLessEqual(len(joined_gem), 16000)
        self.assertIn("únicamente", fake_models.calls[0]["config"].system_instruction.lower())

        nv_payloads = []

        def fake_nvidia_requester(method, url, headers=None, json_body=None, timeout=60):
            nv_payloads.append(json_body)
            return SimpleNamespace(
                status_code=200,
                ok=True,
                text="",
                json=lambda: {
                    "choices": [
                        {"message": {"content": json.dumps({"reply": "Despejas n = M*V.", "source_hint": "08_Estequiometria.pdf"})}}
                    ]
                },
            )

        res_nv = ai_service.answer_topic_question(
            "nvapi-fake-1234",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "Química",
            sources,
            "¿Y cómo despejo n?",
            history=[
                {"role": "user", "content": "¿Cómo se calcula la molaridad?"},
                {"role": "assistant", "content": "Con M = n / V."},
            ],
            provider="nvidia",
            nvidia_requester=fake_nvidia_requester,
        )
        self.assertEqual(res_nv.source_hint, "08_Estequiometria.pdf")
        nv_user_prompt = nv_payloads[0]["messages"][1]["content"]
        self.assertIn("08_Estequiometria.pdf", nv_user_prompt)
        self.assertIn("moles de soluto", nv_user_prompt)
        self.assertLessEqual(len(nv_user_prompt), 16500)
        self.assertLessEqual(nv_payloads[0]["max_tokens"], 2500)

    def test_all_study_tools_compact_and_share_budget_across_multiple_large_pdfs(self) -> None:
        pdf_path = Path(self.temp_dir.name) / "sample.pdf"
        pdf_path.write_bytes(b"%PDF-1.4\n%%EOF")

        def make_large_pdf(tag: str) -> str:
            head = f"INICIO_{tag}: conceptos básicos.\n\n"
            filler = (f"Contenido extenso de estudio sobre {tag} para examen de admisión. " * 650).strip()
            tail = f"\n\nFINAL_{tag}: fórmula clave $$F_{tag} = \\frac{{a}}{{b}}$$."
            return head + filler + tail

        sources = [
            {"kind": "pdf", "filename": f"0{i}_Tema_{i}.pdf", "stored_path": str(pdf_path), "extracted_text": make_large_pdf(f"T{i}")}
            for i in range(1, 5)
        ]

        fake_models = FakeModelsAPI(
            responses=[
                {"overview": "OK", "key_points": ["K"], "formulas": [], "study_tips": ["T"]},
                {"cards": [{"front": "F", "back": "B", "source_hint": "04_Tema_4.pdf"}]},
                {"questions": [{"q_type": "short", "question": "Q", "options": [], "correct_answer": "A", "explanation": "E", "source_hint": "04_Tema_4.pdf"}]},
                {"center_topic": "C", "center_summary": "S", "branches": [{"title": "B1", "summary": "BS", "nodes": [{"title": "L1", "detail": "D", "keywords": ["K"]}]}]},
                {"title": "Site", "html_content": "<html><head></head><body>OK</body></html>"},
            ]
        )
        fake_files = FakeFilesAPI()
        cf = lambda _k: FakeGenAIClient(fake_models, fake_files)

        ai_service.generate_summary("AIzaFake", "gemini-2.5-flash", "General", sources, client_factory=cf)
        ai_service.generate_flashcards("AIzaFake", "gemini-2.5-flash", "General", sources, client_factory=cf)
        ai_service.generate_quiz("AIzaFake", "gemini-2.5-flash", "General", sources, client_factory=cf)
        ai_service.generate_mind_map("AIzaFake", "gemini-2.5-flash", "General", sources, client_factory=cf)
        ai_service.generate_interactive_site("AIzaFake", "gemini-2.5-flash", "General", sources, client_factory=cf)

        self.assertEqual(len(fake_models.calls), 5)
        self.assertEqual(fake_files.uploads, [])
        for call in fake_models.calls:
            self.assertTrue(all(isinstance(part, str) for part in call["contents"]))
            joined = "\n".join(call["contents"])
            self.assertLessEqual(len(joined), 32000)
            for i in range(1, 5):
                self.assertIn(f"0{i}_Tema_{i}.pdf", joined)
                self.assertIn(f"FINAL_T{i}", joined)

        nv_prompts = []

        def fake_nv(method, url, headers=None, json_body=None, timeout=60):
            nv_prompts.append(json_body["messages"][1]["content"])
            return SimpleNamespace(
                status_code=200,
                ok=True,
                text="",
                json=lambda: {
                    "choices": [
                        {"message": {"content": json.dumps({"overview": "NV", "key_points": ["K"], "formulas": [], "study_tips": ["T"]})}}
                    ]
                },
            )

        out = ai_service.generate_summary(
            "nvapi-fake-1",
            "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "General",
            sources,
            provider="nvidia",
            nvidia_requester=fake_nv,
        )
        self.assertEqual(out.overview, "NV")
        self.assertLessEqual(len(nv_prompts[0]), 33000)
        for i in range(1, 5):
            self.assertIn(f"0{i}_Tema_{i}.pdf", nv_prompts[0])
            self.assertIn(f"FINAL_T{i}", nv_prompts[0])


if __name__ == "__main__":
    unittest.main()
