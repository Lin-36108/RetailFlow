from flask import Flask, render_template
import sqlite3
from pathlib import Path

app = Flask(__name__)

# Project paths
BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "instance" / "retailflow.db"
SCHEMA = BASE_DIR / "schema.sql"


def get_db_connection():
    """Create a connection to the SQLite database."""
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """Create database tables from schema.sql."""
    DATABASE.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DATABASE)

    with open(SCHEMA, "r", encoding="utf-8") as file:
        conn.executescript(file.read())

    conn.close()


@app.route("/")
def home():
    return "Welcome to RetailFlow!"


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
