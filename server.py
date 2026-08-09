#!/usr/bin/env python3
"""Stateful "it's so over / we're so back" mood gauge.

Single-file server, stdlib only. Vote counts persist to data.json and
reset automatically at the start of each new day (server-local date).
Each browser gets a session cookie and may vote once per day.
"""
import json
import os
import secrets
import threading
from datetime import date
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")
INDEX_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
PORT = int(os.environ.get("PORT", 8000))

_lock = threading.Lock()


def _fresh_state():
    return {"date": date.today().isoformat(), "over": 0, "back": 0, "voters": []}


def _load():
    if not os.path.exists(DATA_FILE):
        return _fresh_state()
    try:
        with open(DATA_FILE, "r") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return _fresh_state()
    if data.get("date") != date.today().isoformat():
        return _fresh_state()
    return data


def _save(data):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, DATA_FILE)


def get_state(sid):
    with _lock:
        data = _load()
        _save(data)
        return {
            "over": data["over"],
            "back": data["back"],
            "voted": sid in data["voters"],
            "date": data["date"],
        }


def cast_vote(sid, choice):
    with _lock:
        data = _load()
        if sid in data["voters"]:
            _save(data)
            return {
                "over": data["over"],
                "back": data["back"],
                "voted": True,
                "date": data["date"],
                "error": "already_voted",
            }
        if choice not in ("over", "back"):
            _save(data)
            return {
                "over": data["over"],
                "back": data["back"],
                "voted": False,
                "date": data["date"],
                "error": "bad_choice",
            }
        data[choice] += 1
        data["voters"].append(sid)
        _save(data)
        return {
            "over": data["over"],
            "back": data["back"],
            "voted": True,
            "date": data["date"],
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "MoodGauge/1.0"

    def _get_sid(self):
        cookie = SimpleCookie(self.headers.get("Cookie"))
        if "sid" in cookie:
            return cookie["sid"].value, False
        return secrets.token_hex(16), True

    def _set_sid_cookie(self, sid):
        self.send_header(
            "Set-Cookie", f"sid={sid}; Path=/; Max-Age=31536000; SameSite=Lax"
        )

    def _send_json(self, obj, sid=None, new_cookie=False):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if new_cookie and sid:
            self._set_sid_cookie(sid)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            sid, new_cookie = self._get_sid()
            with open(INDEX_FILE, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if new_cookie:
                self._set_sid_cookie(sid)
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/state":
            sid, new_cookie = self._get_sid()
            state = get_state(sid)
            self._send_json(state, sid, new_cookie)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/api/vote":
            sid, new_cookie = self._get_sid()
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except json.JSONDecodeError:
                payload = {}
            choice = payload.get("choice")
            result = cast_vote(sid, choice)
            self._send_json(result, sid, new_cookie)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass


def main():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"Mood gauge running at http://localhost:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
