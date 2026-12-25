"""
QueueFlow — integrated single-file Flask MVP
Run:
    py -m pip install flask qrcode[pil]
    py app.py

Local URL: http://127.0.0.1:5000

This is a development/portfolio MVP, not production software. Before real use,
add HTTPS, CSRF protection, rate limiting, verified OTP, backups, monitoring,
privacy/legal review, and a production database.
"""
import os
import io
import csv
import re
import hmac
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps
from urllib.parse import urljoin

from flask import (
    Flask, request, redirect, url_for, session, flash, abort,
    render_template_string, send_file, make_response
)
from werkzeug.security import generate_password_hash, check_password_hash

try:
    import qrcode
    import qrcode.image.svg
except ImportError:
    qrcode = None

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "queueflow.db")
app = Flask(__name__)
app.secret_key = os.environ.get("QUEUEFLOW_SECRET", "dev-change-this-secret-" + secrets.token_hex(16))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS businesses(
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL,
          owner_email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
          phone TEXT DEFAULT '', address TEXT DEFAULT '', timezone TEXT DEFAULT 'Asia/Kolkata',
          status TEXT NOT NULL DEFAULT 'open', closure_message TEXT DEFAULT '',
          open_time TEXT NOT NULL DEFAULT '09:00', close_time TEXT NOT NULL DEFAULT '17:00',
          workdays TEXT NOT NULL DEFAULT '0,1,2,3,4,5', created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS services(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          name TEXT NOT NULL, description TEXT DEFAULT '', capacity INTEGER DEFAULT 0,
          active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS counters(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          name TEXT NOT NULL, service_id INTEGER REFERENCES services(id), active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS staff(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          counter_id INTEGER REFERENCES counters(id), name TEXT NOT NULL, email TEXT NOT NULL,
          password_hash TEXT NOT NULL, active INTEGER DEFAULT 1,
          UNIQUE(business_id,email)
        );
        CREATE TABLE IF NOT EXISTS invites(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          counter_id INTEGER REFERENCES counters(id), token_hash TEXT NOT NULL UNIQUE,
          expires_at TEXT NOT NULL, used INTEGER DEFAULT 0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS date_rules(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          rule_date TEXT NOT NULL, mode TEXT NOT NULL CHECK(mode IN ('closed','open')),
          open_time TEXT, close_time TEXT, message TEXT DEFAULT '',
          UNIQUE(business_id,rule_date)
        );
        CREATE TABLE IF NOT EXISTS sessions(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          session_date TEXT NOT NULL, created_at TEXT NOT NULL,
          UNIQUE(business_id,session_date)
        );
        CREATE TABLE IF NOT EXISTS tickets(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
          session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
          service_id INTEGER REFERENCES services(id), counter_id INTEGER REFERENCES counters(id),
          ticket_no TEXT NOT NULL, access_hash TEXT NOT NULL, customer_name TEXT NOT NULL,
          phone TEXT DEFAULT '', email TEXT DEFAULT '', note TEXT DEFAULT '',
          status TEXT NOT NULL DEFAULT 'Waiting', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tickets_queue ON tickets(business_id,session_id,status,created_at);
        CREATE TABLE IF NOT EXISTS audit_log(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL, actor TEXT NOT NULL,
          action TEXT NOT NULL, details TEXT DEFAULT '', created_at TEXT NOT NULL
        );
        """)


def now():
    return datetime.now().replace(microsecond=0)


def stamp():
    return now().isoformat(sep=" ")


def log_action(bid, actor, action, details=""):
    with db() as c:
        c.execute("INSERT INTO audit_log(business_id,actor,action,details,created_at) VALUES(?,?,?,?,?)",
                  (bid, actor, action, details, stamp()))


def current_business():
    bid = session.get("business_id")
    if not bid:
        return None
    with db() as c:
        return c.execute("SELECT * FROM businesses WHERE id=?", (bid,)).fetchone()


def owner_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if session.get("role") != "owner" or not current_business():
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped


def staff_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if session.get("role") != "staff" or not session.get("staff_id"):
            return redirect(url_for("login"))
        return fn(*args, **kwargs)
    return wrapped


def slugify(value):
    s = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return s[:35] or "business"


def get_session_id(bid, day=None):
    day = day or date.today().isoformat()
    with db() as c:
        c.execute("INSERT OR IGNORE INTO sessions(business_id,session_date,created_at) VALUES(?,?,?)",
                  (bid, day, stamp()))
        row = c.execute("SELECT id FROM sessions WHERE business_id=? AND session_date=?", (bid, day)).fetchone()
        return row["id"]


def schedule_state(biz, day=None):
    day = day or date.today()
    day_s = day.isoformat()
    with db() as c:
        rule = c.execute("SELECT * FROM date_rules WHERE business_id=? AND rule_date=?",
                         (biz["id"], day_s)).fetchone()
    if rule:
        if rule["mode"] == "closed":
            return False, rule["message"] or "Business is closed for this date.", None, None
        ot = rule["open_time"] or biz["open_time"]
        ct = rule["close_time"] or biz["close_time"]
    else:
        if day.weekday() not in [int(x) for x in biz["workdays"].split(",") if x != ""]:
            return False, "Business is closed today according to its weekly schedule.", None, None
        ot, ct = biz["open_time"], biz["close_time"]
    current = now().strftime("%H:%M")
    if current < ot or current > ct:
        return False, f"Registration hours are {ot}–{ct}.", ot, ct
    if biz["status"] != "open":
        return False, biz["closure_message"] or f"Business is currently {biz['status']}.", ot, ct
    return True, "Registration is open.", ot, ct


def page(title, body, **ctx):
    biz = current_business()
    base = """
    <!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>{{ title }} · QueueFlow</title>
    <style>
    :root{font-family:Inter,system-ui,Arial;color:#e8edf7;background:#0b1220}
    *{box-sizing:border-box}body{margin:0}a{color:#7dd3fc;text-decoration:none}a:hover{text-decoration:underline}
    .nav{background:#111c30;border-bottom:1px solid #26344c;padding:14px 5%;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
    .brand{font-weight:800;color:white;font-size:20px;margin-right:auto}.wrap{max-width:1050px;margin:28px auto;padding:0 16px}
    .card{background:#121e32;border:1px solid #293951;border-radius:14px;padding:20px;margin:14px 0}
    h1,h2,h3{margin-top:0}h1{font-size:28px}label{display:block;margin:12px 0 5px;color:#b9c7dc}
    input,select,textarea{width:100%;padding:11px;border-radius:8px;border:1px solid #40516d;background:#0b1424;color:white}
    textarea{min-height:76px}button,.btn{display:inline-block;background:#2563eb;color:white;border:0;padding:10px 15px;border-radius:8px;cursor:pointer;font-weight:650;margin:5px 4px 5px 0}
    .muted{color:#9baac0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
    table{width:100%;border-collapse:collapse}td,th{padding:10px;border-bottom:1px solid #2a3950;text-align:left}
    .flash{background:#1e3a5f;padding:10px;border-radius:8px;margin:10px 0}.danger{background:#51242b}.pill{padding:4px 9px;border-radius:20px;background:#253b58}
    .inline{display:inline}small{color:#a8b6ca}hr{border:0;border-top:1px solid #2a3950;margin:18px 0}
    </style></head><body><div class="nav"><a class="brand" href="/">QueueFlow</a>
    {% if session.get('role')=='owner' and biz %}<a href="{{ url_for('dashboard') }}">Dashboard</a><a href="{{ url_for('settings') }}">Settings</a><a href="{{ url_for('calendar') }}">Holiday Calendar</a><a href="{{ url_for('services') }}">Services</a><a href="{{ url_for('counters') }}">Counters & Staff</a><a href="{{ url_for('reports') }}">Reports</a><a href="{{ url_for('logout') }}">Logout</a>
    {% elif session.get('role')=='staff' %}<a href="{{ url_for('staff_home') }}">Staff desk</a><a href="{{ url_for('logout') }}">Logout</a>
    {% else %}<a href="{{ url_for('login') }}">Login</a><a href="{{ url_for('signup') }}">Create workspace</a>{% endif %}</div>
    <main class="wrap"><h1>{{ title }}</h1>{% with messages=get_flashed_messages() %}{% for m in messages %}<div class="flash">{{m}}</div>{% endfor %}{% endwith %}
    {{ body|safe }}</main></body></html>"""
    return render_template_string(base, title=title, body=render_template_string(body, biz=biz, **ctx), session=session)


@app.route("/")
def home():
    return page("QueueFlow", """
    <div class="card"><h2>One queue system for every service business.</h2>
    <p class="muted">Create a workspace, configure services and counters, then share your permanent QR registration link.</p>
    <a class="btn" href="{{url_for('signup')}}">Create business workspace</a> <a class="btn" href="{{url_for('login')}}">Login</a></div>
    """)


@app.route("/signup", methods=["GET","POST"])
def signup():
    if request.method == "POST":
        name=request.form.get("name","").strip()
        email=request.form.get("email","").strip().lower()
        password=request.form.get("password","")
        if not name or not email or len(password)<8:
            flash("Enter business name, valid email and password (at least 8 characters).")
        else:
            slug=slugify(name)+"-"+secrets.token_hex(2)
            try:
                with db() as c:
                    cur=c.execute("""INSERT INTO businesses(name,slug,owner_email,password_hash,created_at)
                    VALUES(?,?,?,?,?)""",(name,slug,email,generate_password_hash(password),stamp()))
                    bid=cur.lastrowid
                    c.execute("INSERT INTO services(business_id,name,description) VALUES(?,?,?)",(bid,"General Service","Default service"))
                    sid=c.execute("SELECT id FROM services WHERE business_id=? ORDER BY id DESC LIMIT 1",(bid,)).fetchone()["id"]
                    c.execute("INSERT INTO counters(business_id,name,service_id) VALUES(?,?,?)",(bid,"Counter 1",sid))
                session.clear();session.update(role="owner",business_id=bid)
                return redirect(url_for("dashboard"))
            except sqlite3.IntegrityError:
                flash("That email already has a workspace. Please log in.")
    return page("Create workspace", """
    <div class="card"><form method="post"><label>Business name</label><input name="name" required>
    <label>Owner email</label><input name="email" type="email" required>
    <label>Password (8+ characters)</label><input name="password" type="password" minlength="8" required>
    <button>Create workspace</button></form></div>""")


@app.route("/login", methods=["GET","POST"])
def login():
    if request.method=="POST":
        email=request.form.get("email","").strip().lower(); pw=request.form.get("password","")
        with db() as c:
            b=c.execute("SELECT * FROM businesses WHERE owner_email=?",(email,)).fetchone()
            s=c.execute("SELECT * FROM staff WHERE email=? AND active=1",(email,)).fetchone()
        if b and check_password_hash(b["password_hash"],pw):
            session.clear();session.update(role="owner",business_id=b["id"]);return redirect(url_for("dashboard"))
        if s and check_password_hash(s["password_hash"],pw):
            session.clear();session.update(role="staff",business_id=s["business_id"],staff_id=s["id"]);return redirect(url_for("staff_home"))
        flash("Email or password was not recognised.")
    return page("Login", """<div class="card"><form method="post"><label>Email</label><input name="email" type="email" required>
    <label>Password</label><input name="password" type="password" required><button>Login</button></form></div>""")


@app.route("/logout")
def logout():
    session.clear();return redirect(url_for("home"))


@app.route("/dashboard")
@owner_required
def dashboard():
    b=current_business();sid=get_session_id(b["id"])
    with db() as c:
        counts=c.execute("SELECT status,COUNT(*) n FROM tickets WHERE session_id=? GROUP BY status",(sid,)).fetchall()
        recent=c.execute("""SELECT t.*,s.name service FROM tickets t LEFT JOIN services s ON s.id=t.service_id
        WHERE t.session_id=? ORDER BY t.id DESC LIMIT 20""",(sid,)).fetchall()
        total=c.execute("SELECT COUNT(*) n FROM tickets WHERE session_id=?",(sid,)).fetchone()["n"]
        waiting=c.execute("SELECT COUNT(*) n FROM tickets WHERE session_id=? AND status='Waiting'",(sid,)).fetchone()["n"]
    ok,msg,ot,ct=schedule_state(b)
    return page("Owner dashboard", """
    <div class="grid">
      <div class="card"><small>Today's tickets</small><h2>{{total}}</h2></div>
      <div class="card"><small>Waiting</small><h2>{{waiting}}</h2></div>
      <div class="card"><small>Business status</small><h2>{{b.status|title}}</h2><span class="pill">{{'Registration open' if ok else 'Registration closed'}}</span></div>
    </div>
    <div class="card"><h3>Permanent customer QR</h3><p class="muted">This link remains the same; schedule and closure rules are checked whenever a customer opens it.</p>
    <p><a class="btn" href="{{url_for('public_business',slug=b.slug)}}" target="_blank">Open registration page</a>
    <a class="btn" href="{{url_for('qr_download',slug=b.slug)}}">Download QR</a>
    <a class="btn" href="{{url_for('poster',slug=b.slug)}}" target="_blank">Print A4 poster</a></p>
    <p><small>{{request.host_url}}{{url_for('public_business',slug=b.slug)}}</small></p></div>
    <div class="card"><h3>Today's queue</h3><table><tr><th>Ticket</th><th>Customer</th><th>Service</th><th>Status</th></tr>
    {% for t in recent %}<tr><td>{{t.ticket_no}}</td><td>{{t.customer_name}}</td><td>{{t.service or '—'}}</td><td>{{t.status}}</td></tr>{% else %}<tr><td colspan="4">No tickets yet.</td></tr>{% endfor %}</table></div>
    """,b=b,total=total,waiting=waiting,recent=recent,ok=ok,msg=msg,request=request)


@app.route("/settings",methods=["GET","POST"])
@owner_required
def settings():
    b=current_business()
    if request.method=="POST":
        days=",".join(str(i) for i in range(7) if str(i) in request.form.getlist("workdays"))
        with db() as c:
            c.execute("""UPDATE businesses SET phone=?,address=?,open_time=?,close_time=?,workdays=?,
            status=?,closure_message=? WHERE id=?""",
            (request.form.get("phone","").strip(),request.form.get("address","").strip(),
             request.form.get("open_time","09:00"),request.form.get("close_time","17:00"),
             days,request.form.get("status","open"),request.form.get("closure_message","").strip(),b["id"]))
        log_action(b["id"],"owner","settings_updated");flash("Settings saved.");return redirect(url_for("settings"))
    return page("Business settings", """
    <div class="card"><form method="post"><label>Phone</label><input name="phone" value="{{b.phone}}">
    <label>Address</label><input name="address" value="{{b.address}}">
    <div class="grid"><div><label>Opening time</label><input type="time" name="open_time" value="{{b.open_time}}"></div>
    <div><label>Closing time</label><input type="time" name="close_time" value="{{b.close_time}}"></div></div>
    <label>Weekly working days</label><div class="grid">{% for i,d in enumerate(['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']) %}
    <label><input style="width:auto" type="checkbox" name="workdays" value="{{i}}" {{'checked' if i|string in b.workdays.split(',') else ''}}> {{d}}</label>{% endfor %}</div>
    <label>Operational status</label><select name="status">{% for x in ['open','closed','maintenance'] %}<option value="{{x}}" {{'selected' if b.status==x else ''}}>{{x|title}}</option>{% endfor %}</select>
    <label>Closure message</label><textarea name="closure_message">{{b.closure_message}}</textarea><button>Save settings</button></form></div>
    """,b=b,enumerate=enumerate)


@app.route("/calendar",methods=["GET","POST"])
@owner_required
def calendar():
    b=current_business()
    if request.method=="POST":
        d=request.form.get("rule_date","")
        mode=request.form.get("mode","closed")
        if not d or mode not in ("closed","open"):
            flash("Choose a date and valid rule.");return redirect(url_for("calendar"))
        with db() as c:
            c.execute("""INSERT INTO date_rules(business_id,rule_date,mode,open_time,close_time,message)
            VALUES(?,?,?,?,?,?) ON CONFLICT(business_id,rule_date) DO UPDATE SET mode=excluded.mode,
            open_time=excluded.open_time,close_time=excluded.close_time,message=excluded.message""",
            (b["id"],d,mode,request.form.get("open_time") or None,request.form.get("close_time") or None,
             request.form.get("message","").strip()))
        log_action(b["id"],"owner","calendar_rule_saved",d);flash("Calendar rule saved.");return redirect(url_for("calendar"))
    with db() as c:
        rules=c.execute("SELECT * FROM date_rules WHERE business_id=? ORDER BY rule_date",(b["id"],)).fetchall()
    return page("Holiday & special date calendar", """
    <div class="card"><h3>Add / update a date</h3><form method="post"><label>Date</label><input type="date" name="rule_date" required>
    <label>Rule</label><select name="mode"><option value="closed">Holiday / closed</option><option value="open">Special opening</option></select>
    <div class="grid"><div><label>Special opening time (optional)</label><input type="time" name="open_time"></div>
    <div><label>Special closing time (optional)</label><input type="time" name="close_time"></div></div>
    <label>Customer-facing message</label><textarea name="message" placeholder="We are closed for a holiday."></textarea><button>Save date rule</button></form></div>
    <div class="card"><h3>Configured dates</h3><table><tr><th>Date</th><th>Rule</th><th>Hours</th><th>Message</th><th></th></tr>
    {% for r in rules %}<tr><td>{{r.rule_date}}</td><td>{{'Closed' if r.mode=='closed' else 'Special opening'}}</td>
    <td>{{r.open_time or 'Default'}} – {{r.close_time or 'Default'}}</td><td>{{r.message}}</td><td>
    <form method="post" action="{{url_for('delete_rule',rid=r.id)}}" onsubmit="return confirm('Delete this date rule?')"><button class="danger">Delete</button></form></td></tr>
    {% else %}<tr><td colspan="5">No date rules configured.</td></tr>{% endfor %}</table></div>
    """,rules=rules)


@app.route("/calendar/<int:rid>/delete",methods=["POST"])
@owner_required
def delete_rule(rid):
    b=current_business()
    with db() as c:c.execute("DELETE FROM date_rules WHERE id=? AND business_id=?",(rid,b["id"]))
    flash("Date rule deleted.");return redirect(url_for("calendar"))


@app.route("/services",methods=["GET","POST"])
@owner_required
def services():
    b=current_business()
    if request.method=="POST":
        name=request.form.get("name","").strip();cap=request.form.get("capacity","0")
        if name:
            with db() as c:c.execute("INSERT INTO services(business_id,name,description,capacity) VALUES(?,?,?,?)",
                                    (b["id"],name,request.form.get("description","").strip(),max(0,int(cap or 0))))
            flash("Service added.")
        return redirect(url_for("services"))
    with db() as c:items=c.execute("SELECT * FROM services WHERE business_id=? ORDER BY id",(b["id"],)).fetchall()
    return page("Services", """
    <div class="card"><form method="post"><label>Service name</label><input name="name" required>
    <label>Description</label><input name="description"><label>Daily capacity (0 = unlimited)</label><input type="number" min="0" name="capacity" value="0"><button>Add service</button></form></div>
    <div class="card"><table><tr><th>Service</th><th>Description</th><th>Capacity</th><th>Active</th></tr>
    {% for s in items %}<tr><td>{{s.name}}</td><td>{{s.description}}</td><td>{{s.capacity or 'Unlimited'}}</td><td>{{'Yes' if s.active else 'No'}}</td></tr>{% endfor %}</table></div>
    """,items=items)


@app.route("/counters",methods=["GET","POST"])
@owner_required
def counters():
    b=current_business()
    if request.method=="POST":
        action=request.form.get("action")
        with db() as c:
            if action=="counter":
                c.execute("INSERT INTO counters(business_id,name,service_id) VALUES(?,?,?)",
                          (b["id"],request.form.get("name","Counter").strip(),request.form.get("service_id") or None))
            elif action=="invite":
                token=secrets.token_urlsafe(32);expires=(now()+timedelta(days=2)).isoformat(sep=" ")
                c.execute("INSERT INTO invites(business_id,counter_id,token_hash,expires_at,created_at) VALUES(?,?,?,?,?)",
                          (b["id"],request.form.get("counter_id") or None,generate_password_hash(token),expires,stamp()))
                flash("Invite URL (share privately; expires in 48 hours): "+url_for("accept_invite",token=token,_external=True))
        return redirect(url_for("counters"))
    with db() as c:
        cs=c.execute("SELECT c.*,s.name service FROM counters c LEFT JOIN services s ON s.id=c.service_id WHERE c.business_id=?",(b["id"],)).fetchall()
        ss=c.execute("SELECT * FROM services WHERE business_id=? AND active=1",(b["id"],)).fetchall()
        st=c.execute("SELECT st.*,c.name counter FROM staff st LEFT JOIN counters c ON c.id=st.counter_id WHERE st.business_id=?",(b["id"],)).fetchall()
    return page("Counters & staff", """
    <div class="grid"><div class="card"><h3>Add counter</h3><form method="post"><input type="hidden" name="action" value="counter">
    <label>Counter name</label><input name="name" required><label>Service</label><select name="service_id"><option value="">Any service</option>
    {% for s in ss %}<option value="{{s.id}}">{{s.name}}</option>{% endfor %}</select><button>Add counter</button></form></div>
    <div class="card"><h3>Invite staff</h3><form method="post"><input type="hidden" name="action" value="invite"><label>Assign counter</label>
    <select name="counter_id">{% for c in cs %}<option value="{{c.id}}">{{c.name}}</option>{% endfor %}</select><button>Create invite link</button></form></div></div>
    <div class="card"><h3>Counters</h3>{% for c in cs %}<p>{{c.name}} — {{c.service or 'Any service'}}</p>{% endfor %}</div>
    <div class="card"><h3>Staff</h3><table><tr><th>Name</th><th>Email</th><th>Counter</th><th>Status</th></tr>
    {% for s in st %}<tr><td>{{s.name}}</td><td>{{s.email}}</td><td>{{s.counter or 'Unassigned'}}</td><td>{{'Active' if s.active else 'Disabled'}}</td></tr>{% else %}<tr><td colspan="4">No staff yet.</td></tr>{% endfor %}</table></div>
    """,cs=cs,ss=ss,st=st)


@app.route("/invite/<token>",methods=["GET","POST"])
def accept_invite(token):
    with db() as c: invites=c.execute("SELECT * FROM invites WHERE used=0").fetchall()
    inv=next((x for x in invites if check_password_hash(x["token_hash"],token)),None)
    if not inv or inv["expires_at"]<stamp():abort(404)
    if request.method=="POST":
        name=request.form.get("name","").strip();email=request.form.get("email","").strip().lower();pw=request.form.get("password","")
        if not name or not email or len(pw)<8:flash("Fill all fields; password must be at least 8 characters.")
        else:
            try:
                with db() as c:
                    c.execute("INSERT INTO staff(business_id,counter_id,name,email,password_hash) VALUES(?,?,?,?,?)",
                              (inv["business_id"],inv["counter_id"],name,email,generate_password_hash(pw)))
                    c.execute("UPDATE invites SET used=1 WHERE id=?",(inv["id"],))
                flash("Staff account created. Please log in.");return redirect(url_for("login"))
            except sqlite3.IntegrityError:flash("This email is already registered in this workspace.")
    return page("Accept staff invitation","""<div class="card"><form method="post"><label>Your name</label><input name="name" required>
    <label>Email</label><input type="email" name="email" required><label>Password (8+ characters)</label><input type="password" name="password" minlength="8" required><button>Create staff account</button></form></div>""")


@app.route("/b/<slug>")
def public_business(slug):
    with db() as c:
        b=c.execute("SELECT * FROM businesses WHERE slug=?",(slug,)).fetchone()
        if not b:abort(404)
        services=c.execute("SELECT * FROM services WHERE business_id=? AND active=1",(b["id"],)).fetchall()
    ok,msg,ot,ct=schedule_state(b)
    return page(b["name"]+" — Join queue", """
    <div class="card"><p>{{b.address}}</p><span class="pill">{{'Registration open' if ok else 'Registration closed'}}</span>
    <p>{{msg}}</p>{% if ok %}<form method="post" action="{{url_for('register_ticket',slug=b.slug)}}">
    <label>Your name</label><input name="customer_name" maxlength="80" required>
    <label>Phone (optional)</label><input name="phone" maxlength="20">
    <label>Email (optional)</label><input name="email" type="email">
    <label>Service</label><select name="service_id" required>{% for s in services %}<option value="{{s.id}}">{{s.name}}</option>{% endfor %}</select>
    <label>Note (optional; do not enter sensitive medical information)</label><textarea name="note" maxlength="300"></textarea><button>Get queue ticket</button></form>
    {% else %}<p class="muted">Please contact the business for assistance or emergency arrangements.</p>{% endif %}</div>
    """,b=b,services=services,ok=ok,msg=msg)


@app.route("/b/<slug>/register",methods=["POST"])
def register_ticket(slug):
    with db() as c:
        b=c.execute("SELECT * FROM businesses WHERE slug=?",(slug,)).fetchone()
        if not b:abort(404)
        service=c.execute("SELECT * FROM services WHERE id=? AND business_id=? AND active=1",
                          (request.form.get("service_id"),b["id"])).fetchone()
    ok,msg,_,_=schedule_state(b)
    if not ok:flash(msg);return redirect(url_for("public_business",slug=slug))
    name=request.form.get("customer_name","").strip()
    phone=re.sub(r"\s+","",request.form.get("phone",""))
    email=request.form.get("email","").strip()
    if not name or len(name)>80 or len(phone)>20:flash("Please check your details.");return redirect(url_for("public_business",slug=slug))
    sid=get_session_id(b["id"]);token=secrets.token_urlsafe(24)
    with db() as c:
        if phone:
            dup=c.execute("""SELECT id FROM tickets WHERE business_id=? AND session_id=? AND phone=?
            AND status IN ('Waiting','Called','Checked In','In Service')""",(b["id"],sid,phone)).fetchone()
            if dup:flash("An active ticket already exists for this phone number today.");return redirect(url_for("public_business",slug=slug))
        if service["capacity"]:
            used=c.execute("SELECT COUNT(*) n FROM tickets WHERE session_id=? AND service_id=? AND status!='Cancelled'",
                           (sid,service["id"])).fetchone()["n"]
            if used>=service["capacity"]:flash("This service has reached today's capacity.");return redirect(url_for("public_business",slug=slug))
        count=c.execute("SELECT COUNT(*) n FROM tickets WHERE session_id=? AND service_id=?",(sid,service["id"])).fetchone()["n"]+1
        prefix=re.sub(r"[^A-Z0-9]","",service["name"].upper())[:2] or "QF"
        ticket=f"{prefix}-{date.today().strftime('%y%m%d')}-{count:03d}"
        cur=c.execute("""INSERT INTO tickets(business_id,session_id,service_id,ticket_no,access_hash,customer_name,phone,email,note,created_at,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(b["id"],sid,service["id"],ticket,generate_password_hash(token),name,phone,email,request.form.get("note","").strip(),stamp(),stamp()))
        new_ticket_id=cur.lastrowid
    return redirect(url_for("ticket_page",ticket_id=new_ticket_id,token=token))


@app.route("/ticket/<int:ticket_id>")
def ticket_page(ticket_id):
    token=request.args.get("token","")
    with db() as c:
        t=c.execute("""SELECT t.*,b.name business,s.name service FROM tickets t JOIN businesses b ON b.id=t.business_id
        LEFT JOIN services s ON s.id=t.service_id WHERE t.id=?""",(ticket_id,)).fetchone()
        if not t or not check_password_hash(t["access_hash"],token):abort(404)
        ahead=c.execute("SELECT COUNT(*) n FROM tickets WHERE session_id=? AND service_id=? AND status='Waiting' AND created_at<?",
                        (t["session_id"],t["service_id"],t["created_at"])).fetchone()["n"]
    return page("Your queue ticket", """
    <div class="card"><h2>{{t.ticket_no}}</h2><p>{{t.business}} · {{t.service}}</p><h3 id="ticket-status">{{t.status}}</h3>
    <p>People waiting ahead: <b id="ticket-ahead">{{ahead}}</b></p><p class="muted" id="ticket-updated">Live updates enabled — checks automatically.</p>
    {% if t.status in ['Waiting','Called','Checked In'] %}<form method="post" action="{{url_for('cancel_ticket',ticket_id=t.id)}}"><input type="hidden" name="token" value="{{token}}"><button class="danger">Cancel ticket</button></form>{% endif %}
    </div>
    <script>
    async function refreshTicket(){
      try{
        const response=await fetch({{url_for('ticket_live',ticket_id=t.id,token=token)|tojson}});
        if(!response.ok)return;
        const data=await response.json();
        document.getElementById('ticket-status').textContent=data.status;
        document.getElementById('ticket-ahead').textContent=data.ahead;
        document.getElementById('ticket-updated').textContent='Last updated: '+data.updated_at;
      }catch(e){}
    }
    refreshTicket(); setInterval(refreshTicket,8000);
    </script>""",t=t,ahead=ahead,token=token)


@app.route("/ticket/<int:ticket_id>/live")
def ticket_live(ticket_id):
    token=request.args.get("token","")
    with db() as c:
        t=c.execute("SELECT * FROM tickets WHERE id=?",(ticket_id,)).fetchone()
        if not t or not check_password_hash(t["access_hash"],token):abort(404)
        ahead=c.execute("""SELECT COUNT(*) n FROM tickets WHERE session_id=? AND service_id=?
        AND status='Waiting' AND created_at<?""",(t["session_id"],t["service_id"],t["created_at"])).fetchone()["n"]
    return {"status":t["status"],"ahead":ahead,"updated_at":t["updated_at"]}


@app.route("/ticket/<int:ticket_id>/cancel",methods=["POST"])
def cancel_ticket(ticket_id):
    token=request.form.get("token","")
    with db() as c:
        t=c.execute("SELECT * FROM tickets WHERE id=?",(ticket_id,)).fetchone()
        if not t or not check_password_hash(t["access_hash"],token):abort(404)
        c.execute("UPDATE tickets SET status='Cancelled',updated_at=? WHERE id=?",(stamp(),ticket_id))
    return redirect(url_for("ticket_page",ticket_id=ticket_id,token=token))


@app.route("/staff")
@staff_required
def staff_home():
    sid=session["staff_id"];bid=session["business_id"]
    query=request.args.get("q","").strip()
    with db() as c:
        st=c.execute("SELECT * FROM staff WHERE id=? AND business_id=?",(sid,bid)).fetchone()
        if not st or not st["active"]:session.clear();return redirect(url_for("login"))
        sess=get_session_id(bid)
        sql="""SELECT t.*,s.name service FROM tickets t LEFT JOIN services s ON s.id=t.service_id
        WHERE t.session_id=? AND (t.counter_id=? OR t.counter_id IS NULL)"""
        args=[sess,st["counter_id"]]
        if query:
            sql += " AND (t.ticket_no LIKE ? OR t.customer_name LIKE ? OR t.phone LIKE ?)"
            args += [f"%{query}%"]*3
        sql += " ORDER BY CASE t.status WHEN 'Waiting' THEN 0 WHEN 'Called' THEN 1 WHEN 'In Service' THEN 2 ELSE 3 END,t.created_at"
        rows=c.execute(sql,args).fetchall()
        counters_list=c.execute("SELECT id,name FROM counters WHERE business_id=? AND active=1",(bid,)).fetchall()
    return page("Staff counter desk", """
    <div class="card"><h3>{{st.name}}</h3><p>Assigned counter: {{st.counter_id or 'Not assigned'}}</p>
    <form method="post" action="{{url_for('call_next')}}"><button>Call next waiting customer</button></form>
    <form method="get"><label>Search ticket, customer or phone</label><input name="q" value="{{query}}" placeholder="Enter search text"><button>Search</button> <a class="btn" href="{{url_for('staff_home')}}">Clear</a></form></div>
    <div class="card"><h3>Queue</h3><table><tr><th>Ticket</th><th>Customer</th><th>Service</th><th>Status</th><th>Actions</th></tr>
    {% for t in rows %}<tr><td>{{t.ticket_no}}</td><td>{{t.customer_name}}</td><td>{{t.service}}</td><td>{{t.status}}</td><td>
    {% for action in ['Called','Checked In','In Service','Completed','No-show'] %}
    <form class="inline" method="post" action="{{url_for('ticket_action',ticket_id=t.id)}}"><input type="hidden" name="status" value="{{action}}"><button>{{action}}</button></form>
    {% endfor %}
    <form class="inline" method="post" action="{{url_for('transfer_ticket',ticket_id=t.id)}}"><select name="counter_id" style="width:auto">{% for c in counters_list %}<option value="{{c.id}}">{{c.name}}</option>{% endfor %}</select><button>Transfer</button></form>
    </td></tr>{% else %}<tr><td colspan="5">No matching tickets.</td></tr>{% endfor %}</table></div>""",st=st,rows=rows,query=query,counters_list=counters_list)


@app.route("/staff/call-next",methods=["POST"])
@staff_required
def call_next():
    bid=session["business_id"];st_id=session["staff_id"]
    with db() as c:
        st=c.execute("SELECT * FROM staff WHERE id=?",(st_id,)).fetchone();sess=get_session_id(bid)
        t=c.execute("""SELECT * FROM tickets WHERE session_id=? AND status='Waiting'
        AND (counter_id=? OR counter_id IS NULL) ORDER BY created_at LIMIT 1""",(sess,st["counter_id"])).fetchone()
        if t:c.execute("UPDATE tickets SET status='Called',counter_id=?,updated_at=? WHERE id=?",(st["counter_id"],stamp(),t["id"]))
    flash("Next ticket called." if t else "No waiting tickets.")
    return redirect(url_for("staff_home"))


@app.route("/staff/ticket/<int:ticket_id>",methods=["POST"])
@staff_required
def ticket_action(ticket_id):
    status=request.form.get("status")
    allowed={"Called","Checked In","In Service","Completed","No-show","Cancelled"}
    if status not in allowed:abort(400)
    with db() as c:
        t=c.execute("SELECT * FROM tickets WHERE id=? AND business_id=?",(ticket_id,session["business_id"])).fetchone()
        if not t:abort(404)
        c.execute("UPDATE tickets SET status=?,updated_at=? WHERE id=?",(status,stamp(),ticket_id))
    return redirect(url_for("staff_home"))


@app.route("/staff/ticket/<int:ticket_id>/transfer",methods=["POST"])
@staff_required
def transfer_ticket(ticket_id):
    bid=session["business_id"]
    try: counter_id=int(request.form.get("counter_id","0"))
    except ValueError: abort(400)
    with db() as c:
        counter=c.execute("SELECT id FROM counters WHERE id=? AND business_id=? AND active=1",(counter_id,bid)).fetchone()
        ticket=c.execute("SELECT * FROM tickets WHERE id=? AND business_id=?",(ticket_id,bid)).fetchone()
        if not counter or not ticket:abort(404)
        c.execute("UPDATE tickets SET counter_id=?,updated_at=? WHERE id=?",(counter_id,stamp(),ticket_id))
    flash("Ticket transferred to the selected counter.")
    return redirect(url_for("staff_home"))


@app.route("/reports")
@owner_required
def reports():
    b=current_business()
    with db() as c:
        rows=c.execute("""SELECT session_date,COUNT(t.id) total,
        SUM(CASE WHEN t.status='Completed' THEN 1 ELSE 0 END) completed,
        SUM(CASE WHEN t.status='Cancelled' THEN 1 ELSE 0 END) cancelled
        FROM sessions s LEFT JOIN tickets t ON t.session_id=s.id
        WHERE s.business_id=? GROUP BY s.id ORDER BY s.session_date DESC LIMIT 30""",(b["id"],)).fetchall()
    return page("Reports & history","""<div class="card"><a class="btn" href="{{url_for('export_csv')}}">Download CSV report</a><table><tr><th>Date</th><th>Total</th><th>Completed</th><th>Cancelled</th></tr>
    {% for r in rows %}<tr><td>{{r.session_date}}</td><td>{{r.total or 0}}</td><td>{{r.completed or 0}}</td><td>{{r.cancelled or 0}}</td></tr>
    {% else %}<tr><td colspan="4">No history yet.</td></tr>{% endfor %}</table></div>""",rows=rows)


@app.route("/reports/export.csv")
@owner_required
def export_csv():
    b=current_business()
    output=io.StringIO()
    writer=csv.writer(output)
    writer.writerow(["Date","Ticket","Customer","Phone","Service","Status","Created"])
    with db() as c:
        rows=c.execute("""SELECT se.session_date,t.ticket_no,t.customer_name,t.phone,s.name,t.status,t.created_at
        FROM tickets t JOIN sessions se ON se.id=t.session_id
        LEFT JOIN services s ON s.id=t.service_id
        WHERE t.business_id=? ORDER BY se.session_date DESC,t.created_at DESC""",(b["id"],)).fetchall()
    for row in rows: writer.writerow(list(row))
    response=make_response("\\ufeff"+output.getvalue())
    response.headers["Content-Type"]="text/csv; charset=utf-8"
    response.headers["Content-Disposition"]="attachment; filename=queueflow-report.csv"
    return response


@app.route("/b/<slug>/qr.svg")
def qr_download(slug):
    if qrcode is None: return "Install qrcode: py -m pip install qrcode[pil]",500
    with db() as c:
        b=c.execute("SELECT * FROM businesses WHERE slug=?",(slug,)).fetchone()
    if not b:abort(404)
    url=url_for("public_business",slug=slug,_external=True)
    factory=qrcode.image.svg.SvgImage
    img=qrcode.make(url,image_factory=factory,box_size=8,border=3)
    out=io.BytesIO();img.save(out);out.seek(0)
    return send_file(out,mimetype="image/svg+xml",as_attachment=True,download_name=f"{slug}-queueflow-qr.svg")


@app.route("/b/<slug>/poster")
def poster(slug):
    with db() as c:b=c.execute("SELECT * FROM businesses WHERE slug=?",(slug,)).fetchone()
    if not b:abort(404)
    if qrcode is None:
        qr_data = ""
    else:
        import base64
        factory=qrcode.image.svg.SvgImage
        image_obj=qrcode.make(url_for("public_business",slug=slug,_external=True),image_factory=factory,box_size=8,border=3)
        buf=io.BytesIO();image_obj.save(buf)
        qr_data="data:image/svg+xml;base64,"+base64.b64encode(buf.getvalue()).decode("ascii")
    return page("Print QueueFlow QR poster", """
    <style>@media print{.nav,.noprint{display:none!important}body{background:white;color:#111}.poster{border:0!important;color:#111!important}.poster p{color:#333!important}}</style>
    <div class="card poster" style="text-align:center;padding:45px"><h1>{{b.name}}</h1><h2>JOIN THE QUEUE</h2>
    <p>Scan this QR code to register and track your turn.</p>{% if qr_data %}<img alt="QR code" width="260" src="{{qr_data}}">{% else %}<p>Install the qrcode package to display the QR.</p>{% endif %}
    <p>{{request.host_url}}{{url_for('public_business',slug=b.slug)}}</p></div>
    <button class="noprint" onclick="window.print()">Print / Save as PDF</button>
    """,b=b,request=request,qr_data=qr_data)


@app.errorhandler(404)
def not_found(e):return page("Not found","<div class='card'>This page or resource was not found.</div>"),404


@app.errorhandler(500)
def server_error(e):return page("Something went wrong","<div class='card'>An unexpected error occurred. Check the terminal for details.</div>"),500


if __name__=="__main__":
    init_db()
    app.run(host="127.0.0.1",port=5000,debug=True)
