"""Serve the Ключ stand and collect pilot requests. Python 3.9+; no dependencies."""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
    request_id TEXT PRIMARY KEY, created_at TEXT NOT NULL, name TEXT NOT NULL,
    company TEXT NOT NULL, contact TEXT NOT NULL, daily_orders INTEGER,
    payload_hash TEXT NOT NULL
)
"""


def validated(body):
    if not isinstance(body, dict):
        raise ValueError
    values = {}
    for field, limit in (("name", 80), ("company", 160), ("contact", 100), ("requestId", 32)):
        raw = body.get(field)
        if not isinstance(raw, str):
            raise ValueError
        value = raw.strip()
        if not 1 <= len(value) <= limit or any(ord(char) < 32 for char in value):
            raise ValueError
        values[field] = value
    if not re.fullmatch(r"[0-9a-f]{32}", values["requestId"]):
        raise ValueError
    contact = values["contact"]
    handle = re.fullmatch(r"@[a-zA-Z][a-zA-Z0-9_]{3,31}", contact)
    phone = (re.fullmatch(r"\+?[0-9().\s-]+", contact)
             and 7 <= len(re.sub(r"\D", "", contact)) <= 15)
    if not handle and not phone:
        raise ValueError
    daily_orders = body.get("dailyOrders")
    if daily_orders is not None and (type(daily_orders) is not int or not 1 <= daily_orders <= 100000):
        raise ValueError
    values["dailyOrders"] = daily_orders
    return values


class StandHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def list_directory(self, path):
        self.send_error(HTTPStatus.NOT_FOUND)
        return None

    def do_GET(self):
        if urlparse(self.path).path != "/config.js":
            return super().do_GET()
        config = (DIST / "config.js").read_bytes()
        self.reply(200, config + b'\nwindow.KLYUCH_CONFIG.pilotEndpoint = "/api/pilot";\n',
                   "application/javascript; charset=utf-8")

    def reply(self, status, data, mime="application/json; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if urlparse(self.path).path != "/api/pilot":
            return self.reply(404, b"{}")
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.reply(403, b"{}")
        if self.headers.get_content_type() != "application/json":
            return self.reply(415, b"{}")
        try:
            size = int(self.headers.get("Content-Length", ""))
            if size <= 0:
                raise ValueError
            if size > 8192:
                return self.reply(413, b"{}")
            data = validated(json.loads(self.rfile.read(size).decode("utf-8")))
        except (ValueError, UnicodeError, RecursionError):
            return self.reply(400, b"{}")
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
        try:
            self.server.lead_db.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(self.server.lead_db, timeout=5) as db:
                db.execute(SCHEMA)
                db.execute(
                    """INSERT INTO leads (request_id, created_at, name, company, contact, daily_orders, payload_hash)
                       VALUES (?,?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING""",
                    (data["requestId"], datetime.now(timezone.utc).isoformat(), data["name"], data["company"],
                     data["contact"], data["dailyOrders"], fingerprint),
                )
                saved, = db.execute("SELECT payload_hash FROM leads WHERE request_id = ?", (data["requestId"],)).fetchone()
                if saved != fingerprint:
                    return self.reply(409, b"{}")
        except (sqlite3.Error, OSError):
            return self.reply(503, b"{}")
        self.reply(200, b'{"accepted":true}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--data-dir", default=str(ROOT / "data"))
    parser.add_argument("--list-leads", action="store_true", help="Show submitted requests to the local operator, then exit.")
    args = parser.parse_args()
    directory = Path(args.data_dir).resolve()
    if directory == DIST or DIST in directory.parents:
        parser.error("The data directory must be outside the public dist directory.")
    database = directory / "leads.sqlite3"
    if args.list_leads:
        rows = []
        if database.is_file():
            try:
                with sqlite3.connect(database) as db:
                    db.row_factory = sqlite3.Row
                    rows = db.execute(
                        "SELECT created_at, name, company, contact, daily_orders FROM leads ORDER BY created_at DESC"
                    ).fetchall()
            except sqlite3.Error:
                parser.exit(1, "Не удалось прочитать базу заявок. Проверьте доступ к файлу.\n")
        for row in rows:
            if sys.stdout.isatty():
                stamp = datetime.fromisoformat(row["created_at"]).astimezone().strftime("%d.%m.%Y %H:%M")
                count = row["daily_orders"] if row["daily_orders"] is not None else "не указано"
                print(f"{stamp} · {row['name']} · {row['company']} · {row['contact']} · заказов в день — {count}")
            else:
                print(json.dumps(dict(row), ensure_ascii=False))
        if not rows and sys.stdout.isatty():
            print("Сохранённых заявок пока нет.")
        return
    with ThreadingHTTPServer((args.host, args.port), StandHandler) as server:
        server.lead_db = database
        print(f"Ключ — http://{args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
