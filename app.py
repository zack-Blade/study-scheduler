from database import init_db, init_users_table, save_topics, get_all_topics, mark_topic_done, delete_subject, get_all_subjects, init_settings_table, save_settings, get_settings, update_topic, create_user, get_user_by_username, get_user_by_id, get_all_users
from flask import Flask, jsonify, request, render_template, url_for, redirect, session, flash
from scheduler import Topic, build_schedule
from parser import extract_topics_auto
import os
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
import secrets
import requests
from dotenv import load_dotenv
from sympy import symbols, Eq, solve
from sympy.parsing.sympy_parser import parse_expr
import re
import time

load_dotenv()
GROQ_API_KEY = os.getenv("GROQ_API_KEY")


def try_verify_math(question):
    q = question.replace("**", "^")
    # only digits, x, and + - * / ^ ( ) . = and spaces: no names, quotes or underscores reach parse_expr
    if q.count("=") != 1 or len(q) > 60 or not re.fullmatch(r"[0-9x+\-*/^(). =]+", q):
        return None
    # no 4+ digit numbers, no bracketed or stacked exponents (9^(9^9), 9^9^9): they hang the server
    if re.search(r"\d{4,}|\^\s*\(|\^\s*[0-9x.]+\s*\^", q):
        return None
    try:
        left, right = q.split("=")
        left = re.sub(r'(\d)([a-zA-Z])', r'\1*\2', left.strip().replace("^", "**"))
        right = re.sub(r'(\d)([a-zA-Z])', r'\1*\2', right.strip().replace("^", "**"))
        x = symbols('x')
        return solve(Eq(parse_expr(left), parse_expr(right)), x)
    except Exception:
        return None

def get_wikipedia_summary(topic):
    try:
        search = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={"action": "query", "list": "search", "srsearch": topic,
                    "srlimit": 1, "format": "json"},
            headers={"User-Agent": "SEP-StudyScheduler/1.0"},
            timeout=5
        )
        results = search.json()["query"]["search"]
        if not results:
            return None
        title = results[0]["title"]

        summary = requests.get(
            "https://en.wikipedia.org/api/rest_v1/page/summary/" + title.replace(" ", "_"),
            headers={"User-Agent": "SEP-StudyScheduler/1.0"},
            timeout=5
        )
        data = summary.json()
        return {
            "title": data.get("title"),
            "extract": data.get("extract"),
            "url": data.get("content_urls", {}).get("desktop", {}).get("page"),
        }
    except Exception as e:
        print("Wikipedia lookup failed:", repr(e))
        return None

def make_search_phrase(question):
    try:
        r = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            json={
                "model": "openai/gpt-oss-120b",
                "messages": [{"role": "user", "content":
                    "Give the single best Wikipedia article title for the main concept "
                    "in this student question. Reply with only the title, nothing else.\n\n"
                    "Question: " + question}],
                "reasoning_effort": "low"
            },
            timeout=10
        )
        if r.status_code != 200:
            return question
        phrase = r.json()["choices"][0]["message"]["content"].strip().strip('"')
        print("Search phrase:", repr(phrase))
        return phrase if phrase else question
    except Exception:
        return question

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(16))
app.config["MAX_CONTENT_LENGTH"] = 20 * 1024 * 1024   # reject uploads over 20 MB
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("SECURE_COOKIES"))


@app.after_request
def add_headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    return r
import uuid

def get_user_id():
    return session.get("user_id")


from functools import wraps

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please log in to continue.")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped

def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            flash("Please log in to continue.")
            return redirect(url_for("login"))
        if not session.get("is_admin"):
            flash("Admin access required.")
            return redirect(url_for("home_dashboard"))
        return view(*args, **kwargs)
    return wrapped

@app.route("/admin")
@admin_required
def admin_dashboard():
    users = get_all_users()
    user_stats = []
    for user in users:
        subjects = get_all_subjects(user["id"])
        user_stats.append({"username": user["username"], "is_admin": user["is_admin"], "subject_count": len(subjects)})
    return render_template("admin.html", user_stats=user_stats)

def _build_full_schedule(user_id):
    by_subject = {}
    for row in get_all_topics(user_id):
        if row["done"]:
            continue
        by_subject.setdefault(row["subject"], []).append(Topic(
            id=row["id"],
            name=row["name"],
            subject=row["subject"],
            weight=row["weight"],
            weakness=row["weakness"],
            exam_date=row["exam_date"],
        ))

    full_schedule = []
    for subject, topics in by_subject.items():
        settings = get_settings(user_id, subject)
        pace = settings["pace"]
        for topic, hours in build_schedule(topics, hours_per_day=settings["hours_per_day"], pace=pace):
            full_schedule.append({"topic": topic, "hours": hours, "score": topic.score(pace)})

    full_schedule.sort(key=lambda entry: entry["score"], reverse=True)
    return full_schedule
init_db()
init_settings_table()
init_users_table()
UPLOAD_FOLDER = "uploads"
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


@app.route("/")
def home():
    return render_template("landing.html")


@app.route("/upload", methods=["GET", "POST"])
@login_required
def upload_page():
        if request.method == "POST":
            user_id = get_user_id()
            subject_name = request.form["subject_name"]
            files = request.files.getlist("syllabus")

            all_topics = []
            seen = set()
            failed = []
            for f in files:
                if not f.filename or not f.filename.lower().endswith(".pdf"):
                    continue
                safe_name = f"{user_id}_{uuid.uuid4().hex[:8]}_{secure_filename(f.filename)}"
                save_path = os.path.join(UPLOAD_FOLDER, safe_name)
                f.save(save_path)

                found = extract_topics_auto(save_path)
                os.remove(save_path)
                if not found:
                    failed.append(f.filename)
                for t in found:
                    key = t.lower()
                    if key not in seen:
                        seen.add(key)
                        all_topics.append(t)

            if not all_topics:
                return render_template("manual_entry.html", subject_name=subject_name)
            return render_template("results.html", topics=all_topics, subject_name=subject_name, failed=failed)
        return render_template("upload.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]

        if not username or not password:
            flash("Username and password are required.")
            return render_template("register.html")

        if get_user_by_username(username):
            flash("That username is already taken.")
            return render_template("register.html")

        password_hash = generate_password_hash(password)
        create_user(username, password_hash)
        flash("Account created. Please log in.")
        return redirect(url_for("login"))

    return render_template("register.html")

FAILS = {}  # username -> (count, window_start); per-process memory, resets on reload


def login_blocked(username):
    count, start = FAILS.get(username.lower(), (0, 0))
    return count >= 5 and time.time() - start < 900


def record_fail(username):
    if len(FAILS) > 1000:   # attackers inventing usernames can't grow this forever
        FAILS.clear()
    key = username.lower()
    count, start = FAILS.get(key, (0, time.time()))
    if time.time() - start > 900:
        count, start = 0, time.time()
    FAILS[key] = (count + 1, start)


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]

        if login_blocked(username):
            flash("Too many failed attempts. Try again in 15 minutes.", "error")
            return render_template("login.html"), 429

        user = get_user_by_username(username)
        if user and check_password_hash(user["password_hash"], password):
            FAILS.pop(username.lower(), None)
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["is_admin"] = bool(user["is_admin"])
            flash(f"Welcome back, {user['username']}.")
            return redirect(url_for("home_dashboard"))

        record_fail(username)
        flash("Incorrect username or password.", "error")
        return render_template("login.html")

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Logged out.", "success")
    return redirect(url_for("login"))

@app.route("/schedule", methods=["GET", "POST"])
@login_required
def schedule():
    user_id = get_user_id()
    if request.method == "POST":
        subject_name = request.form["subject_name"]
        exam_date = request.form["exam_date"]
        hours_per_day = float(request.form["hours_per_day"])
        pace = int(request.form["pace"])
        save_settings(user_id, subject_name, hours_per_day, pace)

        names = request.form.getlist("topic_name")
        weights = request.form.getlist("weight")
        weaknesses = request.form.getlist("weakness")

        topics_data = []
        for name, weight, weakness in zip(names, weights, weaknesses):
            topics_data.append({
                "name": name,
                "weight": int(weight),
                "weakness": int(weakness),
                "exam_date": exam_date,
            })
        save_topics(user_id, subject_name, topics_data)

    return render_template("schedule.html", schedule=_build_full_schedule(user_id))

@app.route("/complete", methods=["POST"])
@login_required
def complete():
    user_id = get_user_id()
    mark_topic_done(user_id, int(request.form["topic_id"]))
    flash("Topic marked complete.")
    return render_template("schedule.html", schedule=_build_full_schedule(user_id))
@app.route("/edit-topic", methods=["POST"])
@login_required
def edit_topic():
    user_id = get_user_id()
    update_topic(
        user_id=user_id,
        topic_id=int(request.form["topic_id"]),
        weight=int(request.form["weight"]),
        weakness=int(request.form["weakness"]),
    )
    flash("Topic updated.")
    return render_template("schedule.html", schedule=_build_full_schedule(user_id))

@app.route("/manual-topics", methods=["POST"])
@login_required
def manual_topics():
    subject_name = request.form["subject_name"]
    raw_text = request.form["topic_list"]

    topics = [line.strip() for line in raw_text.splitlines() if line.strip()]

    return render_template("results.html", topics=topics, subject_name=subject_name)

@app.route("/manage")
@login_required
def manage():
    user_id = get_user_id()
    subjects = get_all_subjects(user_id)
    return render_template("manage_subjects.html", subjects=subjects)


@app.route("/delete-subject", methods=["POST"])
@login_required
def delete_subject_route():
    user_id = get_user_id()
    subject_name = request.form["subject_name"]
    delete_subject(user_id, subject_name)
    flash(f"{subject_name} deleted.")
    return redirect(url_for("manage"))

@app.route("/home")
@login_required
def home_dashboard():
    user_id = get_user_id()
    all_topics = get_all_topics(user_id)
    subjects = get_all_subjects(user_id)

    total_topics = len(all_topics)
    completed_topics = len([t for t in all_topics if t["done"]])
    pending_topics = total_topics - completed_topics

    return render_template(
        "home.html",
        subjects=subjects,
        total_topics=total_topics,
        completed_topics=completed_topics,
        pending_topics=pending_topics,
    )
@app.errorhandler(404)
def page_not_found(e):
    return render_template("404.html"), 404

@app.route("/chat")
@login_required
def chat_page():
    return render_template("chat.html")

@app.route("/chatbot", methods=["POST"])
@login_required
def chatbot():
    data = request.get_json()
    user_question = data.get("question", "")
    mode = data.get("mode", "concept")  # default to concept if not specified

    if not user_question:
        return jsonify({"error": "No question provided"}), 400

    source = None
    if mode == "concept":
        wiki = get_wikipedia_summary(make_search_phrase(user_question))
        if wiki and wiki["extract"]:
            prompt = (f"Explain this concept clearly for a student: {user_question}\n\n"
                      f"Use this Wikipedia summary as a reference, but explain it in simple words: {wiki['extract']}")
            source = wiki["url"]
        else:
            prompt = f"Explain this concept clearly for a student: {user_question}"
    elif mode == "math":
        verified = try_verify_math(user_question)
        if verified:
            prompt = f"Solve this math problem step by step: {user_question}. The verified answer is {', '.join(map(str, verified))} — explain how to reach it, don't contradict it."
        else:
            prompt = f"Solve this math problem step by step: {user_question}"
    elif mode == "code":
        prompt = f"Help debug or explain this code problem: {user_question}"
    else:
        return jsonify({"error": "Invalid mode"}), 400
    if mode == "code":
        prompt += "\n\nReply in plain text only. No markdown, no code fences. Keep the answer short and simple."
    else:
        prompt += "\n\nReply in plain text only. Never use the characters # or * or --- and no tables or LaTeX. Use symbols like × ÷ √ ² ∫ instead. Keep the answer under 150 words."

    try:
        response = requests.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
            json={
                "model": "openai/gpt-oss-120b",
                "messages": [{"role": "user", "content": prompt}]
            },
            timeout=15
        )
    except requests.exceptions.RequestException as e:
        print("Groq unreachable:", repr(e))
        return jsonify({"error": "AI service unreachable"}), 502

    if response.status_code != 200:
        print("Groq failed:", response.status_code, response.text)
        return jsonify({"error": "AI service failed"}), 502

    result = response.json()
    answer = result["choices"][0]["message"]["content"]
    if mode != "code":
        answer = re.sub(r"[*#]", "", answer)   # the model sometimes ignores "no * or #" in the prompt
    else:
        answer = answer.replace("**", "").replace("`", "")

    return jsonify({"answer": answer, "mode": mode, "source": source})

if __name__ == "__main__":
    app.run(host="0.0.0.0", debug=os.environ.get("FLASK_DEBUG") == "1")