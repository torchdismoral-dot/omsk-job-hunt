#!/usr/bin/env python3
"""Раздатчик артефактов для провижининга телефона.

Слушает только 127.0.0.1; телефон приходит сюда через `adb reverse tcp:PORT tcp:PORT`.

Маршруты:
  GET /                — список файлов в payload/
  GET /<file>          — файл из payload/ (*.sh отдаются с CRLF→LF)
  GET /log/<step>      — записать шаг прогресса в logs/progress.log
  PUT /upload/<name>   — принять файл с телефона (бэкапы баз)

Запускается provision.ps1, вручную:  python serve.py [--port 8765]
"""
from __future__ import annotations

import argparse
import datetime
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_PAYLOAD = HERE / "payload"
DEFAULT_LOG = HERE / "logs" / "progress.log"
DEFAULT_UPLOADS = HERE / "logs" / "uploads"

_lock = threading.Lock()


def _now() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S")


class Handler(BaseHTTPRequestHandler):
    payload: Path = DEFAULT_PAYLOAD
    progress_log: Path = DEFAULT_LOG
    uploads: Path = DEFAULT_UPLOADS

    # --- helpers -----------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str = "text/plain; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _log_step(self, step: str) -> None:
        line = f"{_now()} {step}"
        with _lock:
            self.progress_log.parent.mkdir(parents=True, exist_ok=True)
            with self.progress_log.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        print(line, flush=True)

    # --- routes ------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]

        if path == "/":
            names = sorted(p.name for p in self.payload.iterdir()) if self.payload.exists() else []
            self._send(200, ("\n".join(names) + "\n").encode())
            return

        if path.startswith("/log/"):
            step = path[len("/log/"):] or "empty"
            self._log_step(step)
            self._send(200, b"ok\n")
            return

        name = path.lstrip("/")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            self._send(400, b"bad name\n")
            return
        file = self.payload / name
        if not file.is_file():
            self._send(404, f"no such file: {name}\n".encode())
            return
        data = file.read_bytes()
        if name.endswith(".sh"):
            data = data.replace(b"\r\n", b"\n")  # bash не переносит CRLF
        print(f"{_now()} GET {path} ({len(data)} bytes)", flush=True)
        ctype = "application/octet-stream" if name.endswith((".gz", ".db")) else "text/plain; charset=utf-8"
        self._send(200, data, ctype)

    def do_PUT(self) -> None:  # noqa: N802
        if not self.path.startswith("/upload/"):
            self._send(404, b"not found\n")
            return
        name = Path(self.path[len("/upload/"):]).name
        if not name or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            self._send(400, b"bad name\n")
            return
        length = int(self.headers.get("Content-Length", 0))
        self.uploads.mkdir(parents=True, exist_ok=True)
        dest = self.uploads / name
        remaining = length
        with dest.open("wb") as fh:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        self._log_step(f"upload:{name}:{length - remaining}bytes")
        self._send(200, b"ok\n")

    def log_message(self, fmt: str, *args) -> None:  # тише: логируем сами
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--payload", type=Path, default=DEFAULT_PAYLOAD)
    parser.add_argument("--progress-log", type=Path, default=DEFAULT_LOG)
    parser.add_argument("--uploads", type=Path, default=DEFAULT_UPLOADS)
    args = parser.parse_args()

    Handler.payload = args.payload
    Handler.progress_log = args.progress_log
    Handler.uploads = args.uploads

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"{_now()} serving {args.payload} on 127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
