import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from app import config_store, db, server, updater_service, version


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class UpdaterServiceTests(unittest.TestCase):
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

    def test_version_parsing_and_comparison(self) -> None:
        self.assertTrue(version.is_newer_version("v1.0.2", "1.0.1"))
        self.assertTrue(version.is_newer_version("1.0.10", "1.0.2"))
        self.assertFalse(version.is_newer_version("v1.0.0", "1.0.0"))
        self.assertFalse(version.is_newer_version("0.9.9", "1.0.0"))

    def test_normalize_repo_and_check_github_release(self) -> None:
        self.assertEqual(updater_service.normalize_update_repo("https://github.com/Ana/EstudioIA.git"), "Ana/EstudioIA")
        with self.assertRaises(updater_service.UpdateError):
            updater_service.normalize_update_repo("not a repo!!")

        zip_bytes = _make_zip_bytes({"EstudioIA/EstudioIA.exe": b"NEWEXE"})
        digest = hashlib.sha256(zip_bytes).hexdigest()

        def fake_req(method, url, headers=None, timeout=15, stream=False):
            return SimpleNamespace(
                status_code=200,
                ok=True,
                json=lambda: {
                    "tag_name": "v1.2.0",
                    "body": "Mejoras en mapa mental.",
                    "html_url": "https://github.com/Ana/EstudioIA/releases/tag/v1.2.0",
                    "assets": [
                        {
                            "name": "EstudioIA-v1.2.0.zip",
                            "browser_download_url": "https://github.com/Ana/EstudioIA/releases/download/v1.2.0/EstudioIA-v1.2.0.zip",
                            "digest": f"sha256:{digest}",
                            "size": len(zip_bytes),
                        }
                    ],
                },
            )

        info = updater_service.check_for_update("Ana/EstudioIA", current_version="1.0.0", requester=fake_req)
        self.assertTrue(info["update_available"])
        self.assertEqual(info["latest_version"], "1.2.0")
        self.assertEqual(info["sha256"], digest)
        self.assertEqual(info["release_notes"], "Mejoras en mapa mental.")

    def test_stage_update_rejects_bad_hash_and_zip_slip(self) -> None:
        valid_zip = _make_zip_bytes(
            {
                "EstudioIA/EstudioIA.exe": b"EXE-V2",
                "EstudioIA/_internal/app.txt": b"v2",
            }
        )

        def fake_dl(method, url, headers=None, timeout=30, stream=True):
            return SimpleNamespace(
                status_code=200,
                ok=True,
                content=valid_zip,
                iter_content=lambda chunk_size=65536: [valid_zip],
                close=lambda: None,
            )

        with self.assertRaises(updater_service.UpdateError):
            updater_service.download_and_stage_update(
                "https://github.com/Ana/EstudioIA/releases/download/v1.2.0/EstudioIA.zip",
                "1.2.0",
                expected_sha256="0" * 64,
                requester=fake_dl,
            )

        slip_zip = _make_zip_bytes({"../../evil.txt": b"bad", "EstudioIA.exe": b"x"})

        def fake_slip_dl(method, url, headers=None, timeout=30, stream=True):
            return SimpleNamespace(
                status_code=200,
                ok=True,
                content=slip_zip,
                iter_content=lambda chunk_size=65536: [slip_zip],
                close=lambda: None,
            )

        with self.assertRaises(updater_service.UpdateError):
            updater_service.download_and_stage_update(
                "https://github.com/Ana/EstudioIA/releases/download/v1.2.0/EstudioIA.zip",
                "1.2.0",
                requester=fake_slip_dl,
            )

    def test_windows_batch_updater_swaps_app_and_preserves_materials_and_preset(self) -> None:
        install_dir = Path(self.temp_dir.name) / "InstalledApp"
        (install_dir / "_internal").mkdir(parents=True)
        (install_dir / "Materiales" / "Biología").mkdir(parents=True)
        (install_dir / "EstudioIA.exe").write_bytes(b"OLD_EXE")
        (install_dir / "_internal" / "ucrtbase.dll").write_bytes(b"UCRT123")
        (install_dir / "_internal" / "app_mod.pyd").write_bytes(b"OLD")
        (install_dir / "Materiales" / "Biología" / "mi_apunte.pdf").write_bytes(b"%PDF-USER")
        (install_dir / "preset_config.json").write_text('{"api_key":"nvapi-keep"}', encoding="utf-8")

        new_zip = _make_zip_bytes(
            {
                "EstudioIA/EstudioIA.exe": b"NEW_EXE_BYTES",
                "EstudioIA/EstudioIA.exe.config": b"<configuration/>",
                "EstudioIA/_internal/ucrtbase.dll": b"UCRT123",
                "EstudioIA/_internal/app_mod.pyd": b"NEW",
                "EstudioIA/Materiales/Química/guia_nueva.txt": b"Quimica",
                "EstudioIA/preset_config.json": b'{"api_key":"SHOULD_NOT_OVERWRITE"}',
            }
        )
        good_hash = hashlib.sha256(new_zip).hexdigest()

        def fake_dl(method, url, headers=None, timeout=30, stream=True):
            return SimpleNamespace(
                status_code=200,
                ok=True,
                content=new_zip,
                iter_content=lambda chunk_size=65536: [new_zip],
                close=lambda: None,
            )

        staged_root = updater_service.download_and_stage_update(
            "https://github.com/Ana/EstudioIA/releases/download/v1.2.0/EstudioIA.zip",
            "1.2.0",
            expected_sha256=good_hash,
            requester=fake_dl,
            install_dir=install_dir,
        )
        self.assertFalse((staged_root / "_internal" / "ucrtbase.dll").exists())
        script_path = updater_service.write_windows_update_script(
            staged_root,
            install_dir,
            target_pid=0,
            relaunch=False,
        )
        completed = subprocess.run(["cmd.exe", "/c", str(script_path)], capture_output=True, text=True, timeout=30)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual((install_dir / "EstudioIA.exe").read_bytes(), b"NEW_EXE_BYTES")
        self.assertEqual((install_dir / "EstudioIA.exe.config").read_bytes(), b"<configuration/>")
        self.assertEqual((install_dir / "_internal" / "ucrtbase.dll").read_bytes(), b"UCRT123")
        self.assertEqual((install_dir / "_internal" / "app_mod.pyd").read_bytes(), b"NEW")
        self.assertEqual((install_dir / "Materiales" / "Biología" / "mi_apunte.pdf").read_bytes(), b"%PDF-USER")
        self.assertTrue((install_dir / "Materiales" / "Química" / "guia_nueva.txt").is_file())
        self.assertEqual(json.loads((install_dir / "preset_config.json").read_text("utf-8"))["api_key"], "nvapi-keep")

    def test_windows_batch_wait_loop_terminates_cleanly_with_live_pid(self) -> None:
        install_dir = Path(self.temp_dir.name) / "LiveWaitApp"
        install_dir.mkdir(parents=True)
        (install_dir / "EstudioIA.exe").write_bytes(b"OLD")
        staged = Path(self.temp_dir.name) / "staging_1.0.3" / "EstudioIA"
        staged.mkdir(parents=True)
        (staged / "EstudioIA.exe").write_bytes(b"UPDATED")

        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.8)"])
        try:
            script_path = updater_service.write_windows_update_script(
                staged,
                install_dir,
                target_pid=sleeper.pid,
                relaunch=False,
            )
            script_text = script_path.read_text(encoding="utf-8")
            self.assertNotIn("GEQ 30", script_text)
            completed = subprocess.run(["cmd.exe", "/c", str(script_path)], capture_output=True, text=True, timeout=20)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual((install_dir / "EstudioIA.exe").read_bytes(), b"UPDATED")
        finally:
            if sleeper.poll() is None:
                sleeper.kill()
            sleeper.wait()

    def test_flask_update_endpoints_and_config_roundtrip(self) -> None:
        zip_bytes = _make_zip_bytes({"EstudioIA/EstudioIA.exe": b"EXE-V2", "EstudioIA/_internal/x.pyd": b"1"})
        digest = hashlib.sha256(zip_bytes).hexdigest()

        def fake_req(method, url, headers=None, timeout=15, stream=False):
            if url.endswith("/releases/latest"):
                return SimpleNamespace(
                    status_code=200,
                    ok=True,
                    json=lambda: {
                        "tag_name": "v2.0.0",
                        "body": "Nueva versión",
                        "html_url": "https://github.com/Ana/EstudioIA/releases/tag/v2.0.0",
                        "assets": [
                            {
                                "name": "EstudioIA.zip",
                                "browser_download_url": "https://objects.githubusercontent.com/EstudioIA.zip",
                                "digest": f"sha256:{digest}",
                                "size": len(zip_bytes),
                            }
                        ],
                    },
                )
            return SimpleNamespace(
                status_code=200,
                ok=True,
                content=zip_bytes,
                iter_content=lambda chunk_size=65536: [zip_bytes],
                close=lambda: None,
            )

        launched = []
        shutdown_called = []
        fake_install = Path(self.temp_dir.name) / "ExeDir"
        fake_install.mkdir()

        flask_app = server.create_app(
            update_requester=fake_req,
            update_launcher=lambda script: launched.append(script),
            update_install_dir=fake_install,
            shutdown_cb=lambda: shutdown_called.append(True),
        )
        client = flask_app.test_client()

        save_res = client.post(
            "/api/settings",
            json={
                "provider": "nvidia",
                "api_key": "nvapi-test-1234",
                "update_repo": "https://github.com/Ana/EstudioIA",
            },
        )
        self.assertEqual(save_res.status_code, 200)
        self.assertEqual(save_res.get_json()["update_repo"], "Ana/EstudioIA")
        self.assertEqual(save_res.get_json()["app_version"], version.APP_VERSION)

        check_res = client.get("/api/update/check")
        self.assertEqual(check_res.status_code, 200)
        self.assertTrue(check_res.get_json()["update_available"])
        self.assertEqual(check_res.get_json()["latest_version"], "2.0.0")

        apply_res = client.post("/api/update/apply")
        self.assertEqual(apply_res.status_code, 200)
        self.assertTrue(apply_res.get_json()["restarting"])
        self.assertEqual(len(launched), 1)
        self.assertTrue(launched[0].is_file())
        self.assertEqual(shutdown_called, [True])


if __name__ == "__main__":
    unittest.main()
