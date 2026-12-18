#!/usr/bin/env python3
"""Stateful "it's so over / we're so back" mood gauge.

Single-file server, stdlib only. Votes persist to data.json and reset
automatically at the start of each new day (server-local date).
Each browser gets a session cookie and holds one vote per day: a position
on the gauge in [-1, 1], which it can change. The verdict is the mean.
"""
import json
import math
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

# Bumped on every vote; /api/events streams wait on this to push live updates.
_version = 0
_changed = threading.Condition()
HEARTBEAT_SECS = 15


def _notify():
    global _version
    with _changed:
        _version += 1
        _changed.notify_all()


def _fresh_state():
    # voters maps session id -> vote position in [-1, 1]
    # (-1 = "it's so over", +1 = "we're so back"); the verdict is their mean.
    return {"date": date.today().isoformat(), "voters": {}}


def _migrate(voters):
    """Convert older formats (list of ids / "over"|"back" choices) to positions."""
    if not isinstance(voters, dict):
        return {}  # oldest format recorded no choice at all
    out = {}
    for sid, v in voters.items():
        if v == "over":
            out[sid] = -1.0
        elif v == "back":
            out[sid] = 1.0
        elif isinstance(v, (int, float)):
            out[sid] = float(v)
    return out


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
    return {"date": data["date"], "voters": _migrate(data.get("voters"))}


def _counts(data):
    votes = list(data["voters"].values())
    mean = sum(votes) / len(votes) if votes else None
    return {"count": len(votes), "mean": mean, "date": data["date"]}


def _public(data, sid, **extra):
    return {**_counts(data), "mine": data["voters"].get(sid), **extra}


def _save(data):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, DATA_FILE)


def get_state(sid):
    with _lock:
        data = _load()
        _save(data)
        return _public(data, sid)


def cast_vote(sid, value):
    """Record or change this session's vote (a position in [-1, 1]) for today."""
    with _lock:
        data = _load()
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            _save(data)
            return _public(data, sid, error="bad_value")
        value = round(max(-1.0, min(1.0, float(value))), 3)
        if data["voters"].get(sid) == value:
            _save(data)
            return _public(data, sid, unchanged=True)
        data["voters"][sid] = value
        _save(data)
        result = _public(data, sid)
    _notify()
    return result


def public_counts():
    with _lock:
        data = _load()
    return _counts(data)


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
        elif self.path == "/api/events":
            self._stream_events()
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
            value = payload.get("value") if isinstance(payload, dict) else None
            result = cast_vote(sid, value)
            self._send_json(result, sid, new_cookie)
        else:
            self.send_response(404)
            self.end_headers()

    def _stream_events(self):
        """Server-Sent Events: push public counts whenever anyone votes.

        Also sends the counts every HEARTBEAT_SECS so idle connections stay
        alive and clients notice the daily reset.
        """
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        seen = None
        try:
            while True:
                with _changed:
                    if seen == _version:
                        _changed.wait(timeout=HEARTBEAT_SECS)
                    seen = _version
                msg = json.dumps(public_counts())
                self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass  # client went away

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
