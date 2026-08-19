"""
Technostress Data Analytics System
Final Year Project — Development of a Data Analytics System for Assessing
the Impact of Technological Advancement on Technostress: A Case Study of
University of Benin.

Run with:  python app.py
Then open: http://127.0.0.1:5000
"""

import csv
import hashlib
import io
import json
import os
import sqlite3
import uuid
from datetime import datetime
from functools import wraps

import requests
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "technostress.db")
IMPORT_TMP_DIR = os.path.join(BASE_DIR, "tmp_imports")
os.makedirs(IMPORT_TMP_DIR, exist_ok=True)

app = Flask(__name__)
app.secret_key = "change-this-secret-key-before-deploying"  # TODO: change before hosting

# Paste the "viewform" link to your Google Form here. The site embeds it
# with ?embedded=true so it renders inline instead of navigating away.
GOOGLE_FORM_URL = (
    "https://docs.google.com/forms/d/e/"
    "1FAIpQLSctTvEBPqeWnawXdwA-LMALdxy-VTYnHKCx8uiGfzMneDzTkQ/viewform"
)
GOOGLE_FORM_EMBED_URL = GOOGLE_FORM_URL + "?embedded=true"

# ---------------------------------------------------------------------------
# Questionnaire structure
# ---------------------------------------------------------------------------
# Based on Tarafdar et al.'s five-dimension technostress model.
# Each dimension has 4 Likert (1-5) statements written in plain English.

DIMENSIONS = {
    "overload": {
        "label": "Techno-Overload",
        "statements": [
            "Technology makes me work faster than I actually want to.",
            "Technology makes me take on more schoolwork than I can handle.",
            "Technology gives me very tight deadlines to work with.",
            "I have to change how I study because of new technology.",
        ],
    },
    "invasion": {
        "label": "Techno-Invasion",
        "statements": [
            "I spend less time with my family and friends because of school-related technology.",
            "I still have to check schoolwork during my break or holiday because of technology.",
            "I give up my personal time just to keep up with new school technology.",
            "I feel school technology is taking over my personal life",
        ],
    },
    "complexity": {
        "label": "Techno-Complexity",
        "statements": [
            "I don't know enough about some technologies to use them well for my studies.",
            "It takes me a long time to understand and use new school technology.",
            "I don't have enough time to improve my technology skills.",
            "New school technology often feels too complicated for me to understand.",
        ],
    },
    "insecurity": {
        "label": "Techno-Insecurity",
        "statements": [
            "My course mates seem to know more about technology than I do.",
            "I don't share what I know about technology with course mates because I'm afraid of looking less capable.",
            "I feel there is less sharing of knowledge among course mates for fear of poor performance.",
        ],
    },
    "uncertainty": {
        "label": "Techno-Uncertainty",
        "statements": [
            "The technology we use at school keeps changing.",
            "The apps and software we use for school keep changing.",
            "There are constant changes in computer/internet systems at school.",
            "There are frequent upgrades or changes I have to keep up with in school-related technology.",
        ],
    },
}

LIKERT_LABELS = {
    1: "Strongly Disagree",
    2: "Disagree",
    3: "Neutral",
    4: "Agree",
    5: "Strongly Agree",
}

# Reverse lookup so imported CSV text like "Strongly Agree" becomes 5.
# Covers a few common variants students' Google Forms tend to use.
TEXT_TO_LIKERT = {
    "strongly disagree": 1, "disagree": 2, "neutral": 3,
    "agree": 4, "strongly agree": 5,
    "never": 1, "rarely": 2, "sometimes": 3, "often": 4, "always": 5,
}

# Every field the local database can store, in a stable order — used to
# build the CSV import mapping screen.
DEMOGRAPHIC_FIELDS = [
    ("level", "Level"),
    ("department", "Department / Faculty"),
    ("gender", "Gender"),
    ("age_range", "Age range"),
    ("daily_device_hours", "Daily device usage hours"),
]
EXTRA_FIELDS = [
    ("overall_stress", "Overall stress rating (1-5)"),
    ("comment", "Open-ended comment"),
]


def all_import_fields():
    """Returns (field_key, display_label, exact_match_text) tuples.
    exact_match_text is the literal question wording (used for precise
    auto-matching against Google Form CSV headers, since Forms uses the
    question text as the column header) — None for fields with no fixed
    wording (demographics, overall stress, etc.)."""
    fields = [(key, label, None) for key, label in DEMOGRAPHIC_FIELDS]
    for key, dim in DIMENSIONS.items():
        for i, statement in enumerate(dim["statements"], start=1):
            label = f"{dim['label']}: {statement}"
            fields.append((f"{key}_{i}", label, statement))
    fields += [(key, label, None) for key, label in EXTRA_FIELDS]
    return fields


def guess_column(field_key, field_label, headers, exact_text=None):
    """Best-effort auto-match a CSV header to an internal field. If
    exact_text is given (the literal question wording), an exact
    normalized match against a header wins outright — this is what makes
    re-imports of the same Google Form auto-map with no manual work."""
    def normalize(s):
        return " ".join(s.strip().lower().split())

    if exact_text:
        target = normalize(exact_text)
        for h in headers:
            if normalize(h) == target:
                return h

    label_words = field_label.lower().replace("—", " ").split()
    key_words = field_key.replace("_", " ").split()
    for h in headers:
        h_low = h.lower()
        if field_key.lower() in h_low:
            return h
        if any(w in h_low for w in label_words if len(w) > 3):
            return h
        if any(w in h_low for w in key_words if len(w) > 3):
            return h
    return ""


def parse_likert_cell(value):
    if value is None:
        return None
    value = str(value).strip()
    if value == "":
        return None
    if value.isdigit():
        n = int(value)
        return n if 1 <= n <= 5 else None
    return TEXT_TO_LIKERT.get(value.lower())


def import_csv_rows(csv_rows, mapping, dedupe=True):
    """Insert rows from a parsed CSV (list of dicts) using a field->column
    mapping. Skips rows already present in the database — this is what
    makes repeated "Sync now" calls safe. Prefers the mapped 'timestamp'
    column as the dedupe key; if none was mapped, falls back to a
    fingerprint of the row's own values so duplicates are still caught."""
    db = get_db()
    ts_col = mapping.get("timestamp")

    def dedupe_key(csv_row):
        if ts_col:
            val = csv_row.get(ts_col, "").strip()
            if val:
                return val
        # Fallback: fingerprint the full row so re-syncing the same data
        # (with no timestamp mapped) still doesn't create duplicates.
        raw = "|".join(f"{k}={v}" for k, v in sorted(csv_row.items()))
        return "hash:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    existing_keys = set()
    if dedupe:
        existing_keys = {
            row["source_timestamp"]
            for row in db.execute(
                "SELECT source_timestamp FROM responses WHERE source_timestamp IS NOT NULL"
            ).fetchall()
        }

    inserted = 0
    skipped = 0
    for csv_row in csv_rows:
        key = dedupe_key(csv_row)

        if dedupe and key in existing_keys:
            skipped += 1
            continue

        values = {
            "submitted_at": datetime.utcnow().isoformat(),
            "source_timestamp": key,
        }

        for field_key, _ in DEMOGRAPHIC_FIELDS:
            col = mapping.get(field_key)
            values[field_key] = csv_row.get(col, "").strip() if col else ""

        for dim_key, dim in DIMENSIONS.items():
            for i in range(1, len(dim["statements"]) + 1):
                field = f"{dim_key}_{i}"
                col = mapping.get(field)
                values[field] = parse_likert_cell(csv_row.get(col)) if col else None

        overall_col = mapping.get("overall_stress")
        values["overall_stress"] = parse_likert_cell(csv_row.get(overall_col)) if overall_col else None

        comment_col = mapping.get("comment")
        values["comment"] = csv_row.get(comment_col, "").strip() if comment_col else ""

        columns = ", ".join(values.keys())
        placeholders = ", ".join("?" for _ in values)
        db.execute(
            f"INSERT INTO responses ({columns}) VALUES ({placeholders})",
            list(values.values()),
        )
        inserted += 1
        existing_keys.add(key)

    db.commit()
    return inserted, skipped


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    cur = db.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS responses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submitted_at TEXT NOT NULL,
            source_timestamp TEXT,
            level TEXT,
            department TEXT,
            gender TEXT,
            age_range TEXT,
            daily_device_hours TEXT,
            overall_stress INTEGER,
            comment TEXT
        )
    """)
    if not _column_exists(cur, "responses", "source_timestamp"):
        cur.execute("ALTER TABLE responses ADD COLUMN source_timestamp TEXT")

    # One column per Likert item, named dim_1..dim_N (N = that dimension's item count)
    for dim_key, dim in DIMENSIONS.items():
        for i in range(1, len(dim["statements"]) + 1):
            col = f"{dim_key}_{i}"
            cur.execute(f"""
                ALTER TABLE responses ADD COLUMN {col} INTEGER
            """) if not _column_exists(cur, "responses", col) else None

    cur.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        )
    """)

    # Seed a default admin if none exists (username: admin / password: admin123)
    cur.execute("SELECT COUNT(*) FROM admins")
    if cur.fetchone()[0] == 0:
        cur.execute(
            "INSERT INTO admins (username, password_hash) VALUES (?, ?)",
            ("admin", generate_password_hash("admin123")),
        )

    db.commit()
    db.close()


def _column_exists(cur, table, column):
    cur.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cur.fetchall())


def get_setting(key, default=None):
    db = get_db()
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key, value):
    db = get_db()
    db.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    db.commit()


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
def login_required(f):
    @wraps(f)
    def wrapped(*args, **kwargs):
        if not session.get("admin_id"):
            return redirect(url_for("admin_login"))
        return f(*args, **kwargs)
    return wrapped


# ---------------------------------------------------------------------------
# Public routes
# ---------------------------------------------------------------------------
@app.route("/")
def welcome():
    return render_template("welcome.html")


@app.route("/survey")
def questionnaire():
    return render_template(
        "questionnaire.html",
        form_embed_url=GOOGLE_FORM_EMBED_URL,
        form_url=GOOGLE_FORM_URL,
    )


@app.route("/submit", methods=["POST"])
def submit():
    form = request.form
    db = get_db()

    values = {
        "submitted_at": datetime.utcnow().isoformat(),
        "level": form.get("level", "").strip(),
        "department": form.get("department", "").strip(),
        "gender": form.get("gender", "").strip(),
        "age_range": form.get("age_range", "").strip(),
        "daily_device_hours": form.get("daily_device_hours", "").strip(),
        "overall_stress": form.get("overall_stress", type=int),
        "comment": form.get("comment", "").strip(),
    }

    for dim_key, dim in DIMENSIONS.items():
        for i in range(1, len(dim["statements"]) + 1):
            key = f"{dim_key}_{i}"
            values[key] = form.get(key, type=int)

    columns = ", ".join(values.keys())
    placeholders = ", ".join("?" for _ in values)
    db.execute(
        f"INSERT INTO responses ({columns}) VALUES ({placeholders})",
        list(values.values()),
    )
    db.commit()

    return redirect(url_for("thank_you"))


@app.route("/thank-you")
def thank_you():
    return render_template("thank_you.html")


@app.route("/api/public-summary")
def api_public_summary():
    """Aggregate-only technostress breakdown for the thank-you page.
    No individual responses or identifying fields are exposed — just the
    average score per techno-stress dimension, so participants can see
    which issue affects students most."""
    db = get_db()
    rows = db.execute("SELECT * FROM responses").fetchall()

    def avg(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 2) if values else 0

    dimension_averages = {}
    for dim_key, dim in DIMENSIONS.items():
        item_count = len(dim["statements"])
        vals = []
        for row in rows:
            item_vals = [row[f"{dim_key}_{i}"] for i in range(1, item_count + 1)]
            item_vals = [v for v in item_vals if v is not None]
            if item_vals:
                vals.append(sum(item_vals) / len(item_vals))
        dimension_averages[dim_key] = {
            "label": dim["label"],
            "average": avg(vals),
        }

    return jsonify({
        "total_responses": len(rows),
        "dimension_averages": dimension_averages,
    })


# ---------------------------------------------------------------------------
# Admin routes
# ---------------------------------------------------------------------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        db = get_db()
        admin = db.execute(
            "SELECT * FROM admins WHERE username = ?", (username,)
        ).fetchone()

        if admin and check_password_hash(admin["password_hash"], password):
            session["admin_id"] = admin["id"]
            session["admin_username"] = admin["username"]
            return redirect(url_for("dashboard"))

        flash("Incorrect username or password.")

    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin/dashboard")
@login_required
def dashboard():
    sheet_connected = bool(get_setting("sheet_csv_url"))
    return render_template(
        "dashboard.html",
        username=session.get("admin_username"),
        sheet_connected=sheet_connected,
    )


@app.route("/admin/analysis")
@login_required
def analysis():
    return render_template("admin_analysis.html")


@app.route("/api/analysis")
@login_required
def api_analysis():
    """Deeper breakdown of the major source(s) of technostress: ranks the
    five dimensions, then breaks the top dimension down by level and by
    daily device usage so it's clear *who* is most affected, not just
    *which* issue."""
    db = get_db()
    rows = db.execute("SELECT * FROM responses").fetchall()
    total = len(rows)

    def dim_score(row, dim_key, item_count):
        vals = [row[f"{dim_key}_{i}"] for i in range(1, item_count + 1)]
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None

    def avg(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 2) if values else 0

    ranked = []
    for dim_key, dim in DIMENSIONS.items():
        item_count = len(dim["statements"])
        scores = [dim_score(row, dim_key, item_count) for row in rows]
        ranked.append({
            "key": dim_key,
            "label": dim["label"],
            "average": avg(scores),
            "n": len([s for s in scores if s is not None]),
        })
    ranked.sort(key=lambda d: d["average"], reverse=True)

    top = ranked[0] if ranked else None
    breakdown_by_level = {}
    breakdown_by_device = {}
    if top and total:
        item_count = len(DIMENSIONS[top["key"]]["statements"])
        for row in rows:
            score = dim_score(row, top["key"], item_count)
            if score is None:
                continue
            lvl = row["level"] or "Unspecified"
            breakdown_by_level.setdefault(lvl, []).append(score)
            dev = row["daily_device_hours"] or "Unspecified"
            breakdown_by_device.setdefault(dev, []).append(score)

    breakdown_by_level = {k: avg(v) for k, v in breakdown_by_level.items()}
    breakdown_by_device = {k: avg(v) for k, v in breakdown_by_device.items()}

    return jsonify({
        "total_responses": total,
        "ranked": ranked,
        "top_dimension": top,
        "breakdown_by_level": breakdown_by_level,
        "breakdown_by_device": breakdown_by_device,
    })


RECOMMENDATIONS = {
    "overload": [
        "Set realistic deadlines for tech-dependent coursework and avoid stacking multiple digital submissions in the same week.",
        "Encourage lecturers to space out portal-based assignments rather than releasing them all at once.",
        "Teach basic workload/time-management techniques (e.g. task batching) alongside technology use.",
    ],
    "invasion": [
        "Set clear boundaries for after-hours academic communication (e.g. no expectation of replies after a set time).",
        "Encourage scheduled 'offline' periods where students are not expected to check school platforms.",
        "Promote awareness that constant availability is not a requirement for academic success.",
    ],
    "complexity": [
        "Provide short orientation sessions whenever new academic software or platforms are introduced.",
        "Create simple how-to guides or video walkthroughs for commonly used school technology.",
        "Pair less tech-confident students with peer mentors for onboarding support.",
    ],
    "insecurity": [
        "Normalize varying skill levels — remind students that proficiency differences are expected, not a deficiency.",
        "Encourage peer knowledge-sharing spaces (study groups, forums) instead of competitive comparison.",
        "Highlight that technical skill is only one part of academic performance, not the whole measure.",
    ],
    "uncertainty": [
        "Communicate planned changes to academic platforms in advance, with enough lead time to adjust.",
        "Keep a stable 'core' set of tools per semester rather than frequently switching platforms.",
        "Offer brief update briefings whenever a significant tech change is rolled out.",
    ],
}


@app.route("/api/insights")
@login_required
def api_insights():
    """Deeper diagnostic view for the dashboard: ranks individual survey
    statements (not just whole dimensions) so it's clear exactly which
    specific issues are driving stress, plus matching recommendations for
    the highest-scoring dimension(s)."""
    db = get_db()
    rows = db.execute("SELECT * FROM responses").fetchall()

    def avg(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 2) if values else None

    item_scores = []
    for dim_key, dim in DIMENSIONS.items():
        for i, statement in enumerate(dim["statements"], start=1):
            col = f"{dim_key}_{i}"
            score = avg([row[col] for row in rows])
            if score is not None:
                item_scores.append({
                    "dimension": dim["label"],
                    "dimension_key": dim_key,
                    "statement": statement,
                    "average": score,
                })

    item_scores.sort(key=lambda x: x["average"], reverse=True)
    top_drivers = item_scores[:5]

    dimension_averages = []
    for dim_key, dim in DIMENSIONS.items():
        item_count = len(dim["statements"])
        vals = []
        for row in rows:
            iv = [row[f"{dim_key}_{i}"] for i in range(1, item_count + 1)]
            iv = [v for v in iv if v is not None]
            if iv:
                vals.append(sum(iv) / len(iv))
        dimension_averages.append({
            "key": dim_key,
            "label": dim["label"],
            "average": avg(vals) or 0,
        })
    dimension_averages.sort(key=lambda x: x["average"], reverse=True)

    top_dim_key = dimension_averages[0]["key"] if dimension_averages else None
    recommendations = RECOMMENDATIONS.get(top_dim_key, [])

    return jsonify({
        "total_responses": len(rows),
        "top_drivers": top_drivers,
        "top_dimension": dimension_averages[0] if dimension_averages else None,
        "recommendations": recommendations,
        "recommendation_source": DIMENSIONS[top_dim_key]["label"] if top_dim_key else None,
    })


@app.route("/api/summary")
@login_required
def api_summary():
    """Returns aggregated data for Chart.js on the dashboard."""
    db = get_db()
    rows = db.execute("SELECT * FROM responses").fetchall()
    total = len(rows)

    def avg(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 2) if values else 0

    dimension_averages = {}
    for dim_key, dim in DIMENSIONS.items():
        item_count = len(dim["statements"])
        vals = []
        for row in rows:
            item_vals = [row[f"{dim_key}_{i}"] for i in range(1, item_count + 1)]
            item_vals = [v for v in item_vals if v is not None]
            if item_vals:
                vals.append(sum(item_vals) / len(item_vals))
        dimension_averages[dim_key] = {
            "label": dim["label"],
            "average": avg(vals),
        }

    overall_stress_avg = avg([row["overall_stress"] for row in rows])

    # Distribution of overall stress rating (1-5)
    stress_distribution = {i: 0 for i in range(1, 6)}
    for row in rows:
        if row["overall_stress"] in stress_distribution:
            stress_distribution[row["overall_stress"]] += 1

    # Breakdown by level (year of study)
    level_counts = {}
    for row in rows:
        lvl = row["level"] or "Unspecified"
        level_counts[lvl] = level_counts.get(lvl, 0) + 1

    # Breakdown by daily device usage
    device_counts = {}
    for row in rows:
        d = row["daily_device_hours"] or "Unspecified"
        device_counts[d] = device_counts.get(d, 0) + 1

    return jsonify({
        "total_responses": total,
        "dimension_averages": dimension_averages,
        "overall_stress_avg": overall_stress_avg,
        "stress_distribution": stress_distribution,
        "level_counts": level_counts,
        "device_counts": device_counts,
    })


@app.route("/admin/import", methods=["GET", "POST"])
@login_required
def admin_import():
    if request.method == "POST":
        file = request.files.get("csv_file")
        if not file or file.filename == "":
            flash("Choose a CSV file first (export it from your Google Sheet: File > Download > .csv).")
            return redirect(url_for("admin_import"))

        raw = file.read().decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(raw))
        rows = list(reader)
        if not rows:
            flash("That file looks empty.")
            return redirect(url_for("admin_import"))

        headers = rows[0]
        token = uuid.uuid4().hex
        with open(os.path.join(IMPORT_TMP_DIR, f"{token}.csv"), "w", encoding="utf-8") as f:
            f.write(raw)

        fields = all_import_fields()
        suggestions = {key: guess_column(key, label, headers, exact) for key, label, exact in fields}
        suggestions["timestamp"] = "Timestamp" if "Timestamp" in headers else guess_column("timestamp", "Timestamp", headers)

        return render_template(
            "admin_import_map.html",
            headers=headers,
            fields=fields,
            suggestions=suggestions,
            token=token,
            row_count=len(rows) - 1,
        )

    return render_template("admin_import.html")


@app.route("/admin/import/confirm", methods=["POST"])
@login_required
def admin_import_confirm():
    token = request.form.get("token", "")
    path = os.path.join(IMPORT_TMP_DIR, f"{token}.csv")
    if not os.path.exists(path):
        flash("That import session expired — please upload the file again.")
        return redirect(url_for("admin_import"))

    with open(path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        csv_rows = list(reader)

    fields = all_import_fields()
    mapping = {key: request.form.get(f"map_{key}", "") for key, _, _ in fields}
    mapping["timestamp"] = request.form.get("map_timestamp", "")

    inserted, skipped = import_csv_rows(csv_rows, mapping, dedupe=True)
    os.remove(path)

    msg = f"Imported {inserted} response(s) from the CSV."
    if skipped:
        msg += f" ({skipped} already in the database were skipped.)"
    flash(msg)
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------------------
# Google Sheet auto-sync
# ---------------------------------------------------------------------------
# Instead of manually exporting/uploading a CSV every time, the sheet can be
# "published to web" as CSV (Google Sheets: File > Share > Publish to web >
# select the sheet > Comma-separated values). That gives a public link this
# app can re-fetch on demand — no Google API keys needed.

def fetch_published_csv(url):
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    text = resp.content.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    return text, rows


@app.route("/admin/sync-setup", methods=["GET", "POST"])
@login_required
def admin_sync_setup():
    if request.method == "POST":
        sheet_url = request.form.get("sheet_url", "").strip()
        if not sheet_url:
            flash("Paste the published CSV link first.")
            return redirect(url_for("admin_sync_setup"))

        try:
            text, rows = fetch_published_csv(sheet_url)
        except Exception:
            flash("Couldn't reach that link. Make sure it's published (File > Share > Publish to web) and set to CSV format.")
            return redirect(url_for("admin_sync_setup"))

        if not rows:
            flash("That link returned an empty sheet.")
            return redirect(url_for("admin_sync_setup"))

        headers = rows[0]
        fields = all_import_fields()
        suggestions = {key: guess_column(key, label, headers, exact) for key, label, exact in fields}
        ts_guess = "Timestamp" if "Timestamp" in headers else guess_column("timestamp", "Timestamp", headers)

        return render_template(
            "admin_sync_map.html",
            headers=headers,
            fields=fields,
            suggestions=suggestions,
            ts_guess=ts_guess,
            sheet_url=sheet_url,
            row_count=len(rows) - 1,
        )

    existing_url = get_setting("sheet_csv_url")
    return render_template("admin_sync_setup.html", existing_url=existing_url)


@app.route("/admin/sync-setup/confirm", methods=["POST"])
@login_required
def admin_sync_setup_confirm():
    sheet_url = request.form.get("sheet_url", "").strip()
    fields = all_import_fields()
    mapping = {key: request.form.get(f"map_{key}", "") for key, _, _ in fields}
    mapping["timestamp"] = request.form.get("map_timestamp", "")

    try:
        text, rows = fetch_published_csv(sheet_url)
    except Exception:
        flash("Couldn't reach that link just now — settings were not saved. Try again.")
        return redirect(url_for("admin_sync_setup"))

    reader = csv.DictReader(io.StringIO(text))
    csv_rows = list(reader)

    set_setting("sheet_csv_url", sheet_url)
    set_setting("sheet_mapping", json.dumps(mapping))

    inserted, skipped = import_csv_rows(csv_rows, mapping, dedupe=True)

    msg = f"Google Sheet connected. Imported {inserted} response(s)."
    if skipped:
        msg += f" ({skipped} duplicates skipped.)"
    flash(msg)
    return redirect(url_for("dashboard"))


@app.route("/admin/sync", methods=["POST"])
@login_required
def admin_sync():
    sheet_url = get_setting("sheet_csv_url")
    mapping_json = get_setting("sheet_mapping")

    if not sheet_url or not mapping_json:
        flash("No Google Sheet connected yet.")
        return redirect(url_for("admin_sync_setup"))

    try:
        text, _ = fetch_published_csv(sheet_url)
    except Exception:
        flash("Couldn't reach your Google Sheet. Check your internet connection and that the link is still published.")
        return redirect(url_for("dashboard"))

    reader = csv.DictReader(io.StringIO(text))
    csv_rows = list(reader)
    mapping = json.loads(mapping_json)

    inserted, skipped = import_csv_rows(csv_rows, mapping, dedupe=True)

    if inserted:
        flash(f"Sync complete — added {inserted} new response(s).")
    else:
        flash("Sync complete — no new responses since last time.")
    return redirect(url_for("dashboard"))


@app.route("/admin/reset-data", methods=["GET", "POST"])
@login_required
def admin_reset_data():
    if request.method == "POST":
        confirm = request.form.get("confirm", "")
        if confirm != "DELETE":
            flash('Type DELETE exactly (all caps) to confirm.')
            return redirect(url_for("admin_reset_data"))

        db = get_db()
        db.execute("DELETE FROM responses")
        db.commit()
        flash("All responses were cleared. Sync or import again to reload clean data.")
        return redirect(url_for("dashboard"))

    db = get_db()
    count = db.execute("SELECT COUNT(*) AS c FROM responses").fetchone()["c"]
    return render_template("admin_reset.html", count=count)


init_db()

if __name__ == "__main__":
    app.run(debug=True)
