# Technostress Data Analytics System

Final year project system for: **Development of a Data Analytics System for
Assessing the Impact of Technological Advancement on Technostress: A Case
Study of University of Benin.**

## What's in here

Four pages, as planned in Chapter 3:

1. **Questionnaire** (`/`) — embeds your actual Google Form inline, so
   students fill it out without leaving your site. Responses go straight to
   your Google Sheet, same as always.
2. **Thank-you page** (`/thank-you`) — kept in the codebase but unused for
   now since the Google Form shows its own confirmation after submitting.
3. **Admin login** (`/admin/login`) — protects the dashboard.
4. **Admin dashboard** (`/admin/dashboard`) — Chart.js visualizations:
   average score per dimension, overall stress distribution, responses by
   level of study, and daily device usage breakdown. Data comes from CSV
   imports (see below).

Built with **Flask + SQLite + Chart.js**, matching the tech stack in your
Chapter 3.

## Getting responses into the dashboard

You have two options — pick whichever's easier.

### Option A: Auto-sync (recommended, one click after setup)

1. Open the Google Sheet linked to your Form's Responses tab.
2. **File → Share → Publish to web.** Choose your responses sheet in the
   first dropdown, and **Comma-separated values (.csv)** in the second.
   Click **Publish**, confirm. This gives you a public link — copy it.
   (Publishing makes the sheet viewable via that link, not editable —
   fine for an anonymous survey, but know that before you do it.)
3. On the dashboard, click **🔗 Connect Google Sheet**, paste the link.
4. Match your columns once (same idea as below) — make sure you map the
   **Timestamp** column, since that's what prevents duplicate imports.
5. From then on, just click **⟳ Sync Now** on the dashboard whenever you
   want the latest responses. It only pulls in rows it hasn't seen before.

### Option B: Manual CSV export

1. Open the Sheet, **File → Download → Comma Separated Values (.csv)**.
2. On the dashboard, click **↑ Import CSV**, upload the file.
3. Match each dashboard field (Gender, Level, "Techno-Overload — item 1",
   etc.) to the matching column — the importer auto-guesses most of them.
4. Click **Import**.

## How to run it

You'll need Python 3.9+ installed on your laptop.

```bash
# 1. Go into the project folder
cd technostress_app

# 2. (Recommended) create a virtual environment
python -m venv venv
source venv/bin/activate      # on Windows: venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Run the app
python app.py
```

Then open **http://127.0.0.1:5000** in your browser. The database
(`technostress.db`) is created automatically the first time you run it.

## Admin login

- Username: `admin`
- Password: `admin123`

Change these before you present/deploy: edit the `init_db()` seed values in
`app.py`, or add a way to change the password later.

## Where to change things

- **Google Form link**: `GOOGLE_FORM_URL` near the top of `app.py`.
- **Dimension/statement labels used on the import mapping screen**: the
  `DIMENSIONS` dictionary in `app.py` — these should match your Form's
  actual wording so the auto-guess matching works well.

## Project structure

```
technostress_app/
├── app.py                  # Flask app, routes, DB, dashboard API
├── requirements.txt
├── technostress.db         # created automatically on first run
├── templates/
│   ├── base.html
│   ├── questionnaire.html
│   ├── thank_you.html
│   ├── admin_login.html
│   └── dashboard.html
└── static/
    └── css/style.css
```

## Notes for your write-up (Chapter 4)

- Responses are stored one row per submission in the `responses` table,
  with one column per Likert item (`overload_1`...`uncertainty_4`) plus
  demographics and the overall stress rating.
- The dashboard's `/api/summary` endpoint computes averages per dimension
  on the fly — useful if you want to describe the "data analytics" part of
  your system in Chapter 4 (aggregation, not just raw storage).
- Before your defense, change `app.secret_key` in `app.py` to something
  private, and change the default admin password.
- If you want this reachable from anywhere (not just your laptop), you'll
  need to deploy it — happy to help with that when you get there
  (e.g. Render, PythonAnywhere, Railway all have free tiers that work with
  Flask + SQLite for a project this size).
