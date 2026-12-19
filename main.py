import logging
import os
import sys
import threading

import webview
from werkzeug.serving import make_server

from app import paths
from app.server import create_app


class DesktopApi:
    """Bridge exposed to the PyWebView frontend for native Windows dialogs."""

    def _active_window(self):
        return webview.active_window() or (webview.windows[0] if webview.windows else None)

    def pick_folder(self) -> str:
        """Open a native Windows folder selection dialog and return the chosen path."""
        win = self._active_window()
        if not win:
            return ""
        result = win.create_file_dialog(webview.FileDialog.FOLDER)
        if result and len(result) > 0:
            return str(result[0])
        return ""

    def save_html_file(self, default_name: str, html_content: str) -> str:
        """Save an interactive study site HTML file using a native Windows Save dialog."""
        win = self._active_window()
        if not win:
            return ""
        result = win.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=default_name,
            file_types=("Archivos HTML (*.html)",),
        )
        if not result:
            return ""
        target = result[0] if isinstance(result, (list, tuple)) else result
        if not target:
            return ""
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(html_content)
        return str(target)


def _configure_logging() -> None:
    """Redirect missing stdio in windowed builds and keep logs in local app data."""
    log_path = paths.get_data_dir() / "app.log"
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8")
    logging.getLogger("werkzeug").setLevel(logging.ERROR)


def run_desktop_app() -> None:
    """Start the local Flask server and open the PyWebView Windows window."""
    _configure_logging()
    flask_app = create_app()
    server = make_server("127.0.0.1", 0, flask_app, threaded=True)
    port = server.server_port

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    desktop_api = DesktopApi()
    webview.settings["ALLOW_DOWNLOADS"] = True
    try:
        webview.create_window(
            "EstudioIA — Tu asistente de estudio",
            f"http://127.0.0.1:{port}",
            width=1260,
            height=720,
            min_size=(900, 620),
            js_api=desktop_api,
        )
        webview.start()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run_desktop_app()
