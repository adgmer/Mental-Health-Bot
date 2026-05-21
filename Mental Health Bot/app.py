# app.py

import os
from datetime import datetime, timezone
import gspread
from flask import (
    Flask, render_template, request, jsonify,
    redirect, url_for, flash
)
from flask_login import (
    LoginManager, login_user, login_required,
    logout_user, current_user, UserMixin
)
from werkzeug.security import generate_password_hash, check_password_hash
from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField, TextAreaField
from wtforms.validators import DataRequired, Length

from emotion_engine import detect_emotion
from gemini_client import ask_bot

app = Flask(__name__)
app.config["SECRET_KEY"] = os.getenv("FLASK_SECRET_KEY", "dev-fallback-key-12345")

login_manager = LoginManager(app)
login_manager.login_view = "login"

# ---------------------- Google Sheets Integration ---------------------- #
# ---------------------- Google Sheets Integration ---------------------- #

# Get the exact directory where app.py lives so Python doesn't get lost
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CREDS_PATH = os.path.join(BASE_DIR, "google_creds.json")

# Authenticate with Google Drive/Sheets using the absolute path
gc = gspread.service_account(filename=CREDS_PATH)

# Open your main tracking workbook (Make sure it is shared with service account email!)
SPREADSHEET_NAME = "Student_Bot_Database"
try:
    sheet = gc.open(SPREADSHEET_NAME)
except Exception:
    raise RuntimeError(f"Could not open Google Sheet '{SPREADSHEET_NAME}'. Did you share it?")

# Setup or fetch specific worksheets
def get_or_create_worksheet(title, headers):
    try:
        return sheet.worksheet(title)
    except gspread.exceptions.WorksheetNotFound:
        ws = sheet.add_worksheet(title=title, rows=500, cols=len(headers))
        ws.append_row(headers)
        return ws

users_ws = get_or_create_worksheet("Users", ["Username", "PasswordHash"])
chat_ws = get_or_create_worksheet("ChatLogs", ["Timestamp", "User", "Message", "Reply", "Emotion"])
mood_ws = get_or_create_worksheet("MoodRecords", ["Timestamp", "User", "Mood", "Note"])

# ---------------------- User Authentication Model ---------------------- #

class User(UserMixin):
    def __init__(self, username):
        self.id = username
        self.username = username

@login_manager.user_loader
def load_user(user_id):
    # Check if user row exists in Google Sheets
    cell = users_ws.find(user_id)
    if cell:
        return User(user_id)
    return None

# ---------------------- Forms ---------------------- #

class LoginForm(FlaskForm):
    username = StringField("Username", validators=[DataRequired(), Length(min=3, max=80)])
    password = PasswordField("Password", validators=[DataRequired()])
    submit = SubmitField("Login")

class RegisterForm(FlaskForm):
    username = StringField("Username", validators=[DataRequired(), Length(min=3, max=80)])
    password = PasswordField("Password", validators=[DataRequired(), Length(min=4)])
    submit = SubmitField("Register")

class MoodForm(FlaskForm):
    mood = StringField("Mood (e.g., happy, sad, stressed)", validators=[DataRequired()])
    note = TextAreaField("Short note (optional)")
    submit = SubmitField("Save Mood")

# ---------------------- Routes ---------------------- #

@app.route("/")
def index():
    mood_form = MoodForm()
    return render_template("index.html", mood_form=mood_form, history=[])

@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    form = LoginForm()
    if form.validate_on_submit():
        username_input = form.username.data.strip()
        cell = users_ws.find(username_input)
        
        if cell:
            # Get the password hash from the adjacent column (column 2)
            stored_hash = users_ws.cell(cell.row, 2).value
            if check_password_hash(stored_hash, form.password.data):
                user = User(username_input)
                login_user(user)
                flash("Logged in successfully.", "success")
                return redirect(url_for("index"))
        
        flash("Invalid username or password", "danger")
    return render_template("login.html", form=form)

@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    form = RegisterForm()
    if form.validate_on_submit():
        username_input = form.username.data.strip()
        existing = users_ws.find(username_input)
        
        if existing:
            flash("Username already taken", "warning")
        else:
            hashed_pw = generate_password_hash(form.password.data)
            # Append new user credentials as a row into Google Sheet
            users_ws.append_row([username_input, hashed_pw])
            flash("Account created. Please log in.", "success")
            return redirect(url_for("login"))
    return render_template("register.html", form=form)

@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have been logged out.", "info")
    return redirect(url_for("index"))

@app.route("/chat", methods=["POST"])
def chat():
    data = request.get_json()
    user_message = data.get("message", "").strip()

    if not user_message:
        return jsonify({"error": "Empty message"}), 400

    bot_reply = ask_bot(user_message)
    emotion = detect_emotion(user_message)

    tip = ""
    if emotion in {"anxious", "stressed"}:
        tip = "Try deep breathing: inhale 4 sec, hold 4 sec, exhale 6 sec."
    elif emotion == "sad":
        tip = "Try talking with someone you trust if this feeling continues."
    elif emotion == "unknown":
        tip = "If you're in danger, please contact a trusted adult or local helpline."

    # Document transaction straight to your sheet log
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    user_identity = current_user.username if current_user.is_authenticated else "Anonymous"
    
    chat_ws.append_row([timestamp, user_identity, user_message, bot_reply, emotion])

    return jsonify({
        "reply": bot_reply,
        "emotion": emotion,
        "tip": tip
    })

@app.route("/mood", methods=["POST"])
@login_required
def save_mood():
    form = MoodForm()
    if form.validate_on_submit():
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        
        # Append mood record to Google Sheet
        mood_ws.append_row([
            timestamp,
            current_user.username,
            form.mood.data.strip().lower(),
            form.note.data.strip() if form.note.data else ""
        ])
        
        flash("Mood saved successfully.", "success")
    else:
        flash("Please enter a mood.", "danger")
    return redirect(url_for("index"))

@app.route("/mood/history")
@login_required
def mood_history():
    # Read all rows from the MoodRecords tab
    all_records = mood_ws.get_all_records()
    
    # Filter records belonging to current logged in user
    user_records = [r for r in all_records if r["User"] == current_user.username]
    # Reverse list to present the latest entry on top
    user_records.reverse()
    
    return render_template("mood_history.html", records=user_records)

if __name__ == "__main__":
    app.run(debug=True)