import io
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image
from pypdf import PdfWriter

from app import config_store, db, files_service, library_sync, paths


class ConfigAndDatabaseTests(unittest.TestCase):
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

    def test_config_roundtrip_and_masking_never_exposes_secret(self) -> None:
        saved = config_store.save_config("  AIzaSyTestSecretKey9876  ", "gemini-2.5-flash")
        self.assertEqual(saved.api_key, "AIzaSyTestSecretKey9876")
        self.assertEqual(saved.model_name, "gemini-2.5-flash")

        loaded = config_store.load_config()
        self.assertEqual(loaded.api_key, "AIzaSyTestSecretKey9876")

        public = config_store.public_config_view(loaded)
        self.assertTrue(public["configured"])
        self.assertEqual(public["api_key_masked"], "...9876")
        self.assertNotIn("AIzaSyTestSecretKey9876", json.dumps(public))

    def test_preset_config_used_only_before_user_saves_config(self) -> None:
        preset_path = Path(self.temp_dir.name) / "preset.json"
        preset_path.write_text(
            json.dumps({"api_key": "PRESET_KEY_1234", "model_name": "gemini-flash-latest"}),
            encoding="utf-8",
        )
        cfg = config_store.load_config(preset_path=preset_path)
        self.assertEqual(cfg.provider, "gemini")
        self.assertEqual(cfg.api_key, "PRESET_KEY_1234")
        self.assertEqual(cfg.model_name, "gemini-flash-latest")

        config_store.save_config("USER_KEY_5678", "gemini-custom")
        reloaded = config_store.load_config(preset_path=preset_path)
        self.assertEqual(reloaded.api_key, "USER_KEY_5678")
        self.assertEqual(reloaded.model_name, "gemini-custom")

    def test_infers_nvidia_provider_from_nvapi_key_prefix(self) -> None:
        preset_path = Path(self.temp_dir.name) / "preset_nv.json"
        preset_path.write_text(
            json.dumps({"api_key": "nvapi-example-secret-9999"}),
            encoding="utf-8",
        )
        cfg = config_store.load_config(preset_path=preset_path)
        self.assertEqual(cfg.provider, "nvidia")
        public = config_store.public_config_view(cfg)
        self.assertEqual(public["provider"], "nvidia")
        self.assertEqual(public["api_key_masked"], "...9999")

    def test_data_dir_isolated_to_env_override(self) -> None:
        self.assertEqual(paths.get_data_dir(), Path(self.temp_dir.name))
        self.assertTrue(paths.get_uploads_dir().is_dir())

    def test_dual_provider_keys_and_models_persist_when_switching_or_from_preset(self) -> None:
        preset_path = Path(self.temp_dir.name) / "preset_dual.json"
        preset_path.write_text(
            json.dumps(
                {
                    "provider": "nvidia",
                    "api_key": "nvapi-preset-key-1111",
                    "model_name": "nvidia/nemotron-3.5-super-vl-120b-a12b",
                }
            ),
            encoding="utf-8",
        )
        initial = config_store.load_config(preset_path=preset_path)
        self.assertEqual(initial.provider, "nvidia")
        self.assertEqual(initial.nvidia_api_key, "nvapi-preset-key-1111")

        saved_gemini = config_store.save_config(
            "AIzaSyGeminiPrimary2222",
            "gemini-2.5-flash",
            provider="gemini",
            preset_path=preset_path,
        )
        self.assertEqual(saved_gemini.provider, "gemini")
        self.assertEqual(saved_gemini.gemini_api_key, "AIzaSyGeminiPrimary2222")
        self.assertEqual(saved_gemini.nvidia_api_key, "nvapi-preset-key-1111")
        self.assertEqual(config_store.get_backup_target(saved_gemini), ("nvidia", "nvapi-preset-key-1111", "nvidia/nemotron-3.5-super-vl-120b-a12b"))

        public = config_store.public_config_view(saved_gemini)
        self.assertTrue(public["providers"]["gemini"]["configured"])
        self.assertEqual(public["providers"]["gemini"]["api_key_masked"], "...2222")
        self.assertTrue(public["providers"]["nvidia"]["configured"])
        self.assertEqual(public["providers"]["nvidia"]["api_key_masked"], "...1111")
        self.assertNotIn("AIzaSyGeminiPrimary2222", json.dumps(public))
        self.assertNotIn("nvapi-preset-key-1111", json.dumps(public))

    def test_topic_flashcard_quiz_and_mistakes_flow(self) -> None:
        topic_id = db.create_topic("Biología BGU", "Temario UTA")
        db.add_source(topic_id, "text", "Apuntes.txt", "text/plain", None, "ADN y ARN", 1)
        db.save_summary(topic_id, "## Resumen\n- ADN doble hélice")

        card_ids = db.save_flashcards(
            topic_id,
            [
                {"front": "¿Qué significa ADN?", "back": "Ácido desoxirribonucleico", "source_hint": "Apuntes"},
                {"front": "¿Base exclusiva del ARN?", "back": "Uracilo", "source_hint": "Apuntes"},
            ],
        )
        self.assertEqual(len(card_ids), 2)

        db.update_flashcard_status(card_ids[0], "mastered")
        db.update_flashcard_status(card_ids[1], "needs_review")

        q_ids = db.save_quiz_questions(
            topic_id,
            [
                {
                    "q_type": "mcq",
                    "question": "¿Cuál es la base exclusiva del ARN?",
                    "options": ["Timina", "Uracilo", "Adenina", "Citosina"],
                    "correct_answer": "Uracilo",
                    "explanation": "El ARN reemplaza timina por uracilo.",
                    "source_hint": "Apuntes",
                },
                {
                    "q_type": "short",
                    "question": "Explica qué es la glucólisis.",
                    "options": [],
                    "correct_answer": "Degradación de glucosa a piruvato.",
                    "explanation": "Ocurre en el citoplasma.",
                    "source_hint": "Metabolismo",
                },
            ],
        )
        db.record_quiz_answer(q_ids[0], False)
        db.record_quiz_answer(q_ids[1], True)

        mistakes = db.get_review_mistakes(topic_id)
        self.assertEqual([c["id"] for c in mistakes["flashcards"]], [card_ids[1]])
        self.assertEqual([q["id"] for q in mistakes["quiz_questions"]], [q_ids[0]])

        topics = db.list_topics_with_stats()
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0]["flashcard_mastered"], 1)
        self.assertEqual(topics[0]["flashcard_needs_review"], 1)
        self.assertEqual(topics[0]["mistakes_count"], 2)

        db.record_quiz_answer(q_ids[0], True)
        db.update_flashcard_status(card_ids[1], "mastered")
        mistakes_after = db.get_review_mistakes(topic_id)
        self.assertEqual(mistakes_after["flashcards"], [])
        self.assertEqual(mistakes_after["quiz_questions"], [])

    def test_delete_topic_cascades_and_returns_stored_paths(self) -> None:
        topic_id = db.create_topic("Química")
        fake_file = paths.get_uploads_dir() / "guia.pdf"
        fake_file.write_bytes(b"%PDF-1.4")
        db.add_source(topic_id, "pdf", "guia.pdf", "application/pdf", str(fake_file), "pH", 1)
        db.save_flashcards(topic_id, [{"front": "pH neutro", "back": "7", "source_hint": "guia.pdf"}])

        paths_to_remove = db.delete_topic(topic_id)
        self.assertEqual(paths_to_remove, [str(fake_file)])
        self.assertIsNone(db.get_topic_detail(topic_id))

    def test_chat_messages_persist_and_cascade_on_topic_delete(self) -> None:
        topic_id = db.create_topic("Química")
        u_msg = db.add_chat_message(topic_id, "user", "¿Cómo calculo el pH?")
        a_msg = db.add_chat_message(topic_id, "assistant", r"Usa $$\text{pH} = -\log[\text{H}^+]$$.", "01_Acidos.pdf")
        self.assertEqual(u_msg["role"], "user")
        self.assertEqual(a_msg["source_hint"], "01_Acidos.pdf")

        detail = db.get_topic_detail(topic_id)
        self.assertEqual(len(detail["chat_messages"]), 2)
        self.assertEqual(detail["chat_messages"][1]["content"], r"Usa $$\text{pH} = -\log[\text{H}^+]$$.")

        db.clear_chat_messages(topic_id)
        self.assertEqual(db.get_topic_detail(topic_id)["chat_messages"], [])

        db.add_chat_message(topic_id, "user", "Otra duda")
        db.delete_topic(topic_id)
        self.assertIsNone(db.get_topic_detail(topic_id))


class FileServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.uploads_dir = Path(self.temp_dir.name) / "uploads"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_rejects_unsupported_extension_and_empty_file(self) -> None:
        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("notas.exe", b"hello", self.uploads_dir)
        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("vacio.pdf", b"", self.uploads_dir)

    def test_rejects_corrupt_pdf_and_encrypted_pdf(self) -> None:
        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("roto.pdf", b"not-a-pdf", self.uploads_dir)

        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("secret123")
        buf = io.BytesIO()
        writer.write(buf)

        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("protegido.pdf", buf.getvalue(), self.uploads_dir)

    def test_saves_valid_pdf_and_valid_image_with_unique_names(self) -> None:
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        pdf_buf = io.BytesIO()
        writer.write(pdf_buf)

        pdf_res = files_service.process_uploaded_file("temario.pdf", pdf_buf.getvalue(), self.uploads_dir)
        self.assertEqual(pdf_res.kind, "pdf")
        self.assertEqual(pdf_res.mime_type, "application/pdf")
        self.assertEqual(pdf_res.page_count, 1)
        self.assertTrue(Path(pdf_res.stored_path).is_file())

        img = Image.new("RGB", (32, 32), color=(244, 114, 182))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")

        img_res1 = files_service.process_uploaded_file("captura.png", img_buf.getvalue(), self.uploads_dir)
        img_res2 = files_service.process_uploaded_file("captura.png", img_buf.getvalue(), self.uploads_dir)
        self.assertEqual(img_res1.kind, "image")
        self.assertEqual(img_res1.mime_type, "image/png")
        self.assertNotEqual(img_res1.stored_path, img_res2.stored_path)

    def test_rejects_corrupt_image(self) -> None:
        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("mala.png", b"not-an-image", self.uploads_dir)

    def test_rejects_disguised_gif_renamed_as_png(self) -> None:
        gif = Image.new("RGB", (16, 16), color=(255, 255, 255))
        buf = io.BytesIO()
        gif.save(buf, format="GIF")
        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("falsa.png", buf.getvalue(), self.uploads_dir)

    def test_rejects_partially_corrupt_pdf_during_page_inspection(self) -> None:
        broken_pdf = (
            b"%PDF-1.4\n"
            b"1 0 obj << /Type /Catalog /Pages 99 0 R >> endobj\n"
            b"xref\n0 2\n0000000000 65535 f \n0000000009 00000 n \n"
            b"trailer << /Size 2 /Root 1 0 R >>\nstartxref\n61\n%%EOF"
        )
        with self.assertRaises(files_service.FileValidationError):
            files_service.process_uploaded_file("parcial.pdf", broken_pdf, self.uploads_dir)


class LibrarySyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.temp_dir.name) / "data"
        self.lib_dir = Path(self.temp_dir.name) / "Materiales"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.lib_dir.mkdir(parents=True, exist_ok=True)

        self.prev_data_dir = os.environ.get("ESTUDIO_IA_DATA_DIR")
        self.prev_lib_dir = os.environ.get("ESTUDIO_IA_LIBRARY_DIR")
        os.environ["ESTUDIO_IA_DATA_DIR"] = str(self.data_dir)
        os.environ["ESTUDIO_IA_LIBRARY_DIR"] = str(self.lib_dir)
        db.init_db()

    def tearDown(self) -> None:
        if self.prev_data_dir is None:
            os.environ.pop("ESTUDIO_IA_DATA_DIR", None)
        else:
            os.environ["ESTUDIO_IA_DATA_DIR"] = self.prev_data_dir
        if self.prev_lib_dir is None:
            os.environ.pop("ESTUDIO_IA_LIBRARY_DIR", None)
        else:
            os.environ["ESTUDIO_IA_LIBRARY_DIR"] = self.prev_lib_dir
        self.temp_dir.cleanup()

    def _make_pdf(self, path: Path) -> None:
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        with open(path, "wb") as fh:
            writer.write(fh)

    def _make_png(self, path: Path) -> None:
        img = Image.new("RGB", (20, 20), color=(219, 39, 119))
        img.save(path, format="PNG")

    def test_sync_creates_topics_from_subfolders_without_duplicates_and_preserves_files(self) -> None:
        bio_dir = self.lib_dir / "Biología BGU"
        chem_dir = self.lib_dir / "Química"
        bio_dir.mkdir()
        chem_dir.mkdir()

        pdf_file = bio_dir / "genetica.pdf"
        img_file = bio_dir / "temario.png"
        txt_file = chem_dir / "ph_notas.txt"
        bad_file = chem_dir / "roto.pdf"
        self._make_pdf(pdf_file)
        self._make_png(img_file)
        txt_file.write_text("Ácidos y bases: escala de pH de 0 a 14.", encoding="utf-8")
        bad_file.write_bytes(b"corrupt-pdf")

        first = library_sync.sync_library()
        self.assertEqual(first["added"], 3)
        self.assertEqual(len(first["skipped_errors"]), 1)

        topics = {t["title"]: t for t in db.list_topics_with_stats()}
        self.assertEqual(set(topics.keys()), {"Biología BGU", "Química"})
        self.assertEqual(topics["Biología BGU"]["source_count"], 2)
        self.assertEqual(topics["Química"]["source_count"], 1)

        # Second sync must not duplicate existing unchanged files
        second = library_sync.sync_library()
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["updated"], 0)

        # Removing a file from the folder removes the DB source reference cleanly
        img_file.unlink()
        third = library_sync.sync_library()
        self.assertEqual(third["removed"], 1)
        bio_detail = db.get_topic_detail(topics["Biología BGU"]["id"])
        self.assertEqual(len(bio_detail["sources"]), 1)

        # Deleting the topic inside the app must NOT delete the user's original PDF in Materiales/
        removed_paths = db.delete_topic(topics["Biología BGU"]["id"])
        self.assertEqual(removed_paths, [])
        self.assertTrue(pdf_file.is_file())

    def test_save_mind_map_and_interactive_site_roundtrip_and_cascade(self) -> None:
        topic_id = db.create_topic("Biología Molecular")
        db.save_mind_map(
            topic_id,
            {
                "center_topic": "Biología Molecular",
                "center_summary": "Flujo de la información genética",
                "branches": [
                    {
                        "title": "ADN",
                        "summary": "Almacena la información",
                        "nodes": [
                            {"title": "Bases", "detail": "A, T, C, G", "keywords": ["Adenina", "Timina"]}
                        ],
                    }
                ],
            },
        )
        db.save_interactive_site(
            topic_id,
            "Guía Interactiva de Biología",
            "<!DOCTYPE html><html><body><h1>Biología</h1></body></html>",
        )

        detail = db.get_topic_detail(topic_id)
        self.assertEqual(detail["mind_map"]["center_topic"], "Biología Molecular")
        self.assertEqual(len(detail["mind_map"]["branches"]), 1)
        self.assertEqual(detail["interactive_site"]["title"], "Guía Interactiva de Biología")
        self.assertIn("<h1>Biología</h1>", detail["interactive_site"]["html_content"])

        db.delete_topic(topic_id)
        self.assertIsNone(db.get_topic_detail(topic_id))

    def test_concurrent_library_sync_does_not_duplicate_sources(self) -> None:
        bio_dir = self.lib_dir / "Biología BGU"
        bio_dir.mkdir()
        for idx in range(6):
            self._make_pdf(bio_dir / f"tema_{idx}.pdf")

        barrier = threading.Barrier(4)
        errors = []

        def worker():
            try:
                barrier.wait(timeout=5)
                library_sync.sync_library()
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual(errors, [])
        topics = db.list_topics_with_stats()
        self.assertEqual(len(topics), 1)
        self.assertEqual(topics[0]["source_count"], 6)


if __name__ == "__main__":
    unittest.main()
