"""
Örnek backend: Backend Agent'ın (S3-02) üreteceği backend/app.py'ye benzer.
Frontend ajanını backend ajanını beklemeden denemek için kullanılır (Sprint 3 rehberi).

Çalıştırmak için:  python3 worker-agents/frontend-agent/examples/library_app.py
"""
import json
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer

DB = "app.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    available INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS loans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    loaned_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    returned_at TEXT
);
"""

ENDPOINTS = [
    {"method": "GET", "path": "/api/books", "description": "List books"},
    {"method": "POST", "path": "/api/books", "description": "Create a book"},
    {"method": "GET", "path": "/api/members", "description": "List members"},
    {"method": "POST", "path": "/api/members", "description": "Create a member"},
    {"method": "GET", "path": "/api/loans", "description": "List loans"},
    {"method": "POST", "path": "/api/loans", "description": "Loan a book to a member"},
    {"method": "PUT", "path": "/api/loans/<id>/return", "description": "Mark a loan as returned"},
]

TABLES = {"books": ("title", "author"), "members": ("name", "email"),
          "loans": ("book_id", "member_id")}


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(length) or b"{}")

    def do_OPTIONS(self):
        self.send_json(204, {})

    def do_GET(self):
        table = self.path.strip("/").split("/")[-1]
        if table not in TABLES:
            return self.send_json(404, {"error": "not found"})
        rows = db().execute(f"SELECT * FROM {table}").fetchall()
        self.send_json(200, [dict(r) for r in rows])

    def do_POST(self):
        table = self.path.strip("/").split("/")[-1]
        if table not in TABLES:
            return self.send_json(404, {"error": "not found"})
        data = self.read_json()
        cols = TABLES[table]
        if any(c not in data for c in cols):
            return self.send_json(400, {"error": f"required: {', '.join(cols)}"})
        conn = db()
        cur = conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES (?, ?)",
                           [data[c] for c in cols])
        if table == "loans":
            conn.execute("UPDATE books SET available = 0 WHERE id = ?", (data["book_id"],))
        conn.commit()
        self.send_json(201, {"id": cur.lastrowid, **{c: data[c] for c in cols}})

    def do_PUT(self):
        parts = self.path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "loans"] and parts[3] == "return":
            conn = db()
            row = conn.execute("SELECT book_id FROM loans WHERE id = ?", (parts[2],)).fetchone()
            if row is None:
                return self.send_json(404, {"error": "loan not found"})
            conn.execute("UPDATE loans SET returned_at = CURRENT_TIMESTAMP WHERE id = ?", (parts[2],))
            conn.execute("UPDATE books SET available = 1 WHERE id = ?", (row["book_id"],))
            conn.commit()
            return self.send_json(200, {"id": int(parts[2]), "returned": True})
        self.send_json(404, {"error": "not found"})


if __name__ == "__main__":
    db().executescript(SCHEMA)
    HTTPServer(("0.0.0.0", 9000), Handler).serve_forever()

