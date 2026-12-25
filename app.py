
"""
QueueFlow — local development MVP
Run: python -m pip install flask qrcode
     python app.py
Open: http://127.0.0.1:5000
"""
from flask import Flask, request, redirect, url_for, session, flash, render_template_string, abort, send_file
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import datetime, date, timedelta
import sqlite3, secrets, os, re, io
import qrcode
from qrcode.image.svg import SvgPathImage

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "queueflow_v2.db")
app = Flask(__name__)
app.secret_key = os.environ.get("QUEUEFLOW_SECRET", secrets.token_hex(32))
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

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
          timezone TEXT DEFAULT 'Asia/Kolkata',
          open_days TEXT DEFAULT 'Mon,Tue,Wed,Thu,Fri,Sat,Sun',
          open_time TEXT DEFAULT '09:00', close_time TEXT DEFAULT '18:00',
          status TEXT DEFAULT 'open', closure_message TEXT DEFAULT '',
          created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS counters(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL,
          name TEXT NOT NULL, service TEXT NOT NULL, active INTEGER DEFAULT 1,
          FOREIGN KEY(business_id) REFERENCES businesses(id)
        );
        CREATE TABLE IF NOT EXISTS staff(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL,
          name TEXT NOT NULL, email TEXT NOT NULL,
          password_hash TEXT NOT NULL, role TEXT DEFAULT 'staff',
          counter_id INTEGER, online INTEGER DEFAULT 0, active INTEGER DEFAULT 1,
          UNIQUE(business_id,email),
          FOREIGN KEY(business_id) REFERENCES businesses(id),
          FOREIGN KEY(counter_id) REFERENCES counters(id)
        );
        CREATE TABLE IF NOT EXISTS invites(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL,
          token TEXT UNIQUE NOT NULL, counter_id INTEGER,
          expires_at TEXT NOT NULL, used INTEGER DEFAULT 0,
          FOREIGN KEY(business_id) REFERENCES businesses(id),
          FOREIGN KEY(counter_id) REFERENCES counters(id)
        );
        CREATE TABLE IF NOT EXISTS sessions(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL,
          session_date TEXT NOT NULL, state TEXT DEFAULT 'open',
          created_at TEXT NOT NULL,
          UNIQUE(business_id,session_date),
          FOREIGN KEY(business_id) REFERENCES businesses(id)
        );
        CREATE TABLE IF NOT EXISTS tickets(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL,
          session_id INTEGER NOT NULL, counter_id INTEGER,
          ticket_no TEXT NOT NULL, access_token TEXT UNIQUE NOT NULL,
          customer_name TEXT NOT NULL, phone TEXT DEFAULT '',
          service TEXT NOT NULL, status TEXT DEFAULT 'Waiting',
          created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          called_at TEXT, notes TEXT DEFAULT '',
          FOREIGN KEY(business_id) REFERENCES businesses(id),
          FOREIGN KEY(session_id) REFERENCES sessions(id),
          FOREIGN KEY(counter_id) REFERENCES counters(id),
          UNIQUE(session_id,ticket_no)
        );
        CREATE TABLE IF NOT EXISTS audit_log(
          id INTEGER PRIMARY KEY, business_id INTEGER NOT NULL,
          actor TEXT NOT NULL, action TEXT NOT NULL,
          ticket_id INTEGER, created_at TEXT NOT NULL
        );
        """)

init_db()

def now():
    return datetime.now()

def stamp():
    return now().isoformat(timespec="seconds")

def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:35] or "business"

def current_business():
    if session.get("business_id"):
        with db() as c:
            return c.execute(
                "SELECT * FROM businesses WHERE id=?",
                (session["business_id"],)
            ).fetchone()
    return None

def get_session(c, business_id):
    today = date.today().isoformat()
    row = c.execute(
        "SELECT * FROM sessions WHERE business_id=? AND session_date=?",
        (business_id, today)
    ).fetchone()

    if not row:
        c.execute(
            "INSERT OR IGNORE INTO sessions(business_id,session_date,created_at) VALUES(?,?,?)",
            (business_id, today, stamp())
        )
        row = c.execute(
            "SELECT * FROM sessions WHERE business_id=? AND session_date=?",
            (business_id, today)
        ).fetchone()
    return row

def business_is_open(b):
    if not b or b["status"] != "open":
        return False, (
            b["closure_message"] or "This business is temporarily closed."
        ) if b else "Business not found."

    day = DAYS[date.today().weekday()]
    if day not in (b["open_days"] or "").split(","):
        return False, f"Closed today ({day}). Please check the next working day with the business."

    t = now().strftime("%H:%M")
    if not (b["open_time"] <= t <= b["close_time"]):
        return False, f"Registration is closed. Business hours: {b['open_time']}–{b['close_time']}."

    return True, "Open"

def login_required(role=None):
    def deco(fn):
        @wraps(fn)
        def wrapped(*a, **kw):
            if not session.get("user_id"):
                return redirect(url_for("login"))
            if role and session.get("role") != role:
                abort(403)
            return fn(*a, **kw)
        return wrapped
    return deco

def log_action(bid, actor, action, tid=None):
    with db() as c:
        c.execute(
            "INSERT INTO audit_log(business_id,actor,action,ticket_id,created_at) VALUES(?,?,?,?,?)",
            (bid, actor, action, tid, stamp())
        )

def layout(title, body, **ctx):
    return render_template_string("""
    <!doctype html>
    <html>
    <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{{title}} · QueueFlow</title>
    <style>
    :root{--bg:#0b1220;--panel:#121d31;--panel2:#17243b;--line:#263750;--text:#edf4ff;--muted:#9fb0c8;--blue:#69a7ff;--green:#39d6a0;--red:#ff7185}
    *{box-sizing:border-box}
    body{margin:0;background:linear-gradient(140deg,#09111e,#101d32);color:var(--text);font:15px/1.5 system-ui,Segoe UI,Arial}
    a{color:var(--blue);text-decoration:none}
    a:hover{text-decoration:underline}
    .wrap{max-width:1100px;margin:auto;padding:22px}
    header{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:24px}
    .brand{font-weight:800;font-size:22px;letter-spacing:.3px}
    .brand span{color:var(--green)}
    nav{display:flex;gap:12px;flex-wrap:wrap}
    .card{background:rgba(18,29,49,.96);border:1px solid var(--line);border-radius:16px;padding:20px;margin:14px 0;box-shadow:0 12px 35px #0002}
    h1{font-size:30px;line-height:1.15;margin:8px 0 14px}
    h2{font-size:19px;margin:0 0 12px}
    p,.muted{color:var(--muted)}
    label{display:block;font-size:13px;color:var(--muted);margin:12px 0 5px}
    input,select,textarea{width:100%;padding:12px;border:1px solid var(--line);border-radius:10px;background:#0c1728;color:var(--text);font:inherit}
    button,.btn{display:inline-block;border:0;border-radius:10px;padding:11px 15px;background:var(--blue);color:#071426;font-weight:750;cursor:pointer;font:inherit;text-decoration:none}
    button.secondary,.btn.secondary{background:#263750;color:var(--text)}
    button.danger{background:var(--red);color:#240812}
    button.good{background:var(--green);color:#062319}
    .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:14px}
    .row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
    .row>*{flex:1}
    table{width:100%;border-collapse:collapse}
    th,td{text-align:left;padding:10px;border-bottom:1px solid var(--line);vertical-align:top}
    th{color:var(--muted);font-size:12px;text-transform:uppercase}
    .pill{display:inline-block;padding:4px 9px;border-radius:99px;background:#263750;font-size:12px}
    .Waiting{color:#ffcf70}
    .Called,.Checked-In{color:#8fc0ff}
    .Completed{color:var(--green)}
    .Cancelled,.No-show,.Skipped{color:var(--red)}
    .flash{padding:10px 13px;border-radius:10px;background:#203956;margin:8px 0}
    .big{font-size:42px;font-weight:850;color:var(--green)}
    .small{font-size:12px;color:var(--muted)}
    @media(max-width:600px){
      .wrap{padding:14px}
      h1{font-size:25px}
      header{align-items:flex-start;flex-direction:column}
      td,th{padding:8px 5px;font-size:13px}
    }
    </style>
    </head>
    <body>
    <div class="wrap">
    <header>
      <a class="brand" href="/">Queue<span>Flow</span></a>
      <nav>
      {% if session.get('user_id') %}
        <a href="{{url_for('dashboard')}}">Dashboard</a>
        <a href="{{url_for('logout')}}">Log out</a>
      {% else %}
        <a href="{{url_for('login')}}">Login</a>
        <a href="{{url_for('signup')}}">Create workspace</a>
      {% endif %}
      </nav>
    </header>
    {% with msgs=get_flashed_messages() %}
      {% for m in msgs %}<div class="flash">{{m}}</div>{% endfor %}
    {% endwith %}
    {{body|safe}}
    </div>
    </body>
    </html>
    """, title=title, body=body, **ctx)

def page(title, template, **ctx):
    return layout(title, render_template_string(template, **ctx))

@app.route("/")
def home():
    return page("Universal queue management", """
    <section class="card">
      <span class="pill">One platform · Multiple industries</span>
      <h1>Queues, without the chaos.</h1>
      <p>Manage walk-ins, service counters, staff and customer updates from one connected workspace.</p>
      <div class="row">
        <a class="btn" href="{{url_for('signup')}}">Create a business workspace</a>
        <a class="btn secondary" href="{{url_for('login')}}">Sign in</a>
      </div>
    </section>
    <div class="grid">
      <div class="card"><h2>For owners</h2><p>Configure services, counters, schedules, staff and daily operations.</p></div>
      <div class="card"><h2>For counter staff</h2><p>Join a workspace with an invite, then manage only your assigned counter.</p></div>
      <div class="card"><h2>For customers</h2><p>Scan a business QR link, get a ticket and follow its live status.</p></div>
    </div>
    <p class="small">Local development version. Do not use for real patient or sensitive personal data.</p>
    """)

@app.route("/signup", methods=["GET","POST"])
def signup():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if len(name) < 2 or "@" not in email or len(password) < 8:
            flash("Enter a business name, valid email and password of at least 8 characters.")
        else:
            base = slugify(name)
            slug = base
            with db() as c:
                n = 1
                while c.execute("SELECT 1 FROM businesses WHERE slug=?", (slug,)).fetchone():
                    n += 1
                    slug = f"{base}-{n}"
                try:
                    cur = c.execute(
                        """INSERT INTO businesses(name,slug,owner_email,password_hash,created_at)
                        VALUES(?,?,?,?,?)""",
                        (name, slug, email, generate_password_hash(password), stamp())
                    )
                    bid = cur.lastrowid
                    c.execute(
                        "INSERT INTO counters(business_id,name,service) VALUES(?,?,?)",
                        (bid, "Main Counter", "General")
                    )
                    get_session(c, bid)
                    session.update(
                        user_id=bid, business_id=bid, role="owner", user_name=name
                    )
                    return redirect(url_for("dashboard"))
                except sqlite3.IntegrityError:
                    flash("That email already has a workspace. Please log in.")

    return page("Create workspace", """
    <div class="card">
      <h1>Create your workspace</h1>
      <p>Your business workspace stays permanent. New daily queue sessions are created automatically.</p>
      <form method="post">
        <label>Business name</label><input name="name" required>
        <label>Owner email</label><input name="email" type="email" required>
        <label>Password (8+ characters)</label><input name="password" type="password" minlength="8" required>
        <p><button>Create workspace</button></p>
      </form>
    </div>
    """)

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        with db() as c:
            b = c.execute(
                "SELECT * FROM businesses WHERE owner_email=?", (email,)
            ).fetchone()
            if b and check_password_hash(b["password_hash"], password):
                session.clear()
                session.update(
                    user_id=b["id"], business_id=b["id"],
                    role="owner", user_name=b["name"]
                )
                return redirect(url_for("dashboard"))

            s = c.execute(
                "SELECT * FROM staff WHERE email=? AND active=1", (email,)
            ).fetchone()
            if s and check_password_hash(s["password_hash"], password):
                session.clear()
                session.update(
                    user_id=s["id"], business_id=s["business_id"],
                    role="staff", user_name=s["name"],
                    counter_id=s["counter_id"]
                )
                return redirect(url_for("dashboard"))

        flash("Login details were not recognised.")

    return page("Login", """
    <div class="card">
      <h1>Welcome back</h1>
      <form method="post">
        <label>Email</label><input name="email" type="email" required>
        <label>Password</label><input name="password" type="password" required>
        <p><button>Sign in</button></p>
      </form>
      <p class="small">Owners and invited counter staff use the same login page.</p>
    </div>
    """)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))

@app.route("/dashboard")
@login_required()
def dashboard():
    b = current_business()
    if session["role"] == "staff":
        return redirect(url_for("staff_dashboard"))

    with db() as c:
        ss = get_session(c, b["id"])
        counters = c.execute(
            "SELECT * FROM counters WHERE business_id=? ORDER BY id",
            (b["id"],)
        ).fetchall()
        tickets = c.execute(
            """SELECT t.*,co.name counter_name FROM tickets t
            LEFT JOIN counters co ON co.id=t.counter_id
            WHERE t.session_id=? ORDER BY t.id DESC""",
            (ss["id"],)
        ).fetchall()
        staff = c.execute(
            """SELECT s.*,co.name counter_name FROM staff s
            LEFT JOIN counters co ON co.id=s.counter_id
            WHERE s.business_id=? ORDER BY s.id DESC""",
            (b["id"],)
        ).fetchall()
        waiting = sum(1 for t in tickets if t["status"] == "Waiting")

    qr_url = url_for("customer", slug=b["slug"], _external=True)
    qr_svg_url = url_for("business_qr", slug=b["slug"])
    poster_url = url_for("business_poster", slug=b["slug"])
    selected_days = (b["open_days"] or "").split(",")

    return page("Owner dashboard", """
    <div class="row">
      <div><h1>{{b['name']}}</h1><p>Permanent workspace · Today: {{today}}</p></div>
      <span class="pill">{{b['status']|upper}}</span>
    </div>

    <div class="grid">
      <div class="card"><div class="small">Waiting now</div><div class="big">{{waiting}}</div></div>
      <div class="card"><div class="small">Today's tickets</div><div class="big">{{tickets|length}}</div></div>
      <div class="card"><div class="small">Staff members</div><div class="big">{{staff|length}}</div></div>
    </div>

    <div class="card">
      <h2>Customer registration QR code</h2>
      <p>This QR code points to your permanent customer registration page. It automatically checks your business schedule and closure status.</p>
      <div class="row" style="align-items:center">
        <div style="max-width:210px;background:#fff;padding:10px;border-radius:12px">
          <img src="{{qr_svg_url}}" alt="Customer registration QR code" style="display:block;width:100%;height:auto">
        </div>
        <div>
          <label>Permanent customer link</label>
          <input readonly value="{{qr_url}}" onclick="this.select()">
          <p>
            <a class="btn secondary" href="{{qr_url}}" target="_blank">Open customer page</a>
            <a class="btn" href="{{qr_svg_url}}?download=1">Download QR (SVG)</a>
            <a class="btn secondary" href="{{poster_url}}" target="_blank">Open printable poster</a>
          </p>
          <p class="small">Print this QR poster and place it at your reception or counter. It does not need to be regenerated every day.</p>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>Business settings</h2>
      <form method="post" action="{{url_for('settings')}}">
        <div class="grid">
          <div><label>Opening time</label><input type="time" name="open_time" value="{{b['open_time']}}" required></div>
          <div><label>Closing time</label><input type="time" name="close_time" value="{{b['close_time']}}" required></div>
        </div>
        <label>Working days — select all days when your business is open</label>
        <div class="grid days">
          {% for day in days %}
          <label style="display:flex;align-items:center;gap:9px;background:#0c1728;border:1px solid #263750;border-radius:10px;padding:11px;color:#edf4ff">
            <input style="width:auto" type="checkbox" name="open_days" value="{{day}}" {% if day in selected_days %}checked{% endif %}>
            {{day}}
          </label>
          {% endfor %}
        </div>
        <label>Business status</label>
        <select name="status">
          <option value="open" {% if b['status']=='open' %}selected{% endif %}>Open</option>
          <option value="closed" {% if b['status']=='closed' %}selected{% endif %}>Temporarily closed</option>
          <option value="maintenance" {% if b['status']=='maintenance' %}selected{% endif %}>Maintenance</option>
        </select>
        <label>Closure message</label>
        <input name="closure_message" value="{{b['closure_message']}}">
        <p><button>Save settings</button></p>
      </form>
    </div>

    <div class="card">
      <h2>Counters & services</h2>
      <form method="post" action="{{url_for('add_counter')}}">
        <div class="row">
          <input name="name" placeholder="Counter name" required>
          <input name="service" placeholder="Service / department" required>
          <button>Add counter</button>
        </div>
      </form>
      <table>
        <tr><th>Counter</th><th>Service</th><th>Customer link</th></tr>
        {% for co in counters %}
        <tr>
          <td>{{co['name']}}</td><td>{{co['service']}}</td>
          <td><a href="{{url_for('customer',slug=b['slug'],service=co['service'])}}">Open</a></td>
        </tr>
        {% endfor %}
      </table>
    </div>

    <div class="card">
      <h2>Invite counter staff</h2>
      <form method="post" action="{{url_for('invite_staff')}}">
        <div class="grid">
          <div>
            <label>Assign counter</label>
            <select name="counter_id">
              {% for co in counters %}
              <option value="{{co['id']}}">{{co['name']}} — {{co['service']}}</option>
              {% endfor %}
            </select>
          </div>
          <div>
            <label>Invite expiry</label>
            <select name="hours">
              <option value="24">24 hours</option>
              <option value="72">3 days</option>
              <option value="168">7 days</option>
            </select>
          </div>
        </div>
        <p><button>Create staff invitation</button></p>
      </form>
      {% if invite_url %}
      <p>Share this one-time invitation link with the employee:</p>
      <input readonly value="{{invite_url}}" onclick="this.select()">
      {% endif %}
      <table>
        <tr><th>Employee</th><th>Counter</th><th>Status</th></tr>
        {% for s in staff %}
        <tr>
          <td>{{s['name']}}<br><span class="small">{{s['email']}}</span></td>
          <td>{{s['counter_name'] or 'Unassigned'}}</td>
          <td>{{'Online' if s['online'] else 'Offline'}}</td>
        </tr>
        {% endfor %}
      </table>
    </div>

    <div class="card">
      <h2>Today's tickets</h2>
      <table>
        <tr><th>Ticket</th><th>Customer</th><th>Service</th><th>Status</th><th>Counter</th></tr>
        {% for t in tickets %}
        <tr>
          <td><a href="{{url_for('ticket',token=t['access_token'])}}">{{t['ticket_no']}}</a></td>
          <td>{{t['customer_name']}}</td><td>{{t['service']}}</td>
          <td><span class="pill">{{t['status']}}</span></td>
          <td>{{t['counter_name'] or 'Unassigned'}}</td>
        </tr>
        {% else %}
        <tr><td colspan="5">No tickets yet.</td></tr>
        {% endfor %}
      </table>
    </div>
    """,
    b=b, today=date.today().strftime("%d %b %Y"),
    tickets=tickets, counters=counters, staff=staff, waiting=waiting,
    qr_url=qr_url, qr_svg_url=qr_svg_url, poster_url=poster_url,
    days=DAYS, selected_days=selected_days,
    invite_url=session.pop("last_invite_url", None))

@app.route("/settings", methods=["POST"])
@login_required("owner")
def settings():
    days = ",".join(
        day for day in DAYS if day in request.form.getlist("open_days")
    )
    opening = request.form.get("open_time", "09:00")
    closing = request.form.get("close_time", "18:00")

    if (
        not re.fullmatch(r"\d{2}:\d{2}", opening)
        or not re.fullmatch(r"\d{2}:\d{2}", closing)
        or opening >= closing
    ):
        flash("Please select valid opening and closing times. Closing must be later than opening.")
        return redirect(url_for("dashboard"))

    with db() as c:
        c.execute(
            """UPDATE businesses
            SET open_time=?,close_time=?,open_days=?,status=?,closure_message=?
            WHERE id=?""",
            (
                opening, closing, days,
                request.form.get("status", "open"),
                request.form.get("closure_message", ""),
                session["business_id"]
            )
        )

    flash("Business schedule and status saved.")
    return redirect(url_for("dashboard"))


@app.route("/counter/add", methods=["POST"])
@login_required("owner")
def add_counter():
    name = request.form.get("name", "").strip()
    service = request.form.get("service", "").strip()

    if name and service:
        with db() as c:
            c.execute(
                "INSERT INTO counters(business_id,name,service) VALUES(?,?,?)",
                (session["business_id"], name, service)
            )
        flash("Counter added.")

    return redirect(url_for("dashboard"))


@app.route("/staff/invite", methods=["POST"])
@login_required("owner")
def invite_staff():
    bid = session["business_id"]
    token = secrets.token_urlsafe(24)
    hours = int(request.form.get("hours", 24))
    expiry = (now() + timedelta(hours=hours)).isoformat(timespec="seconds")

    with db() as c:
        co = c.execute(
            "SELECT id FROM counters WHERE id=? AND business_id=?",
            (request.form.get("counter_id"), bid)
        ).fetchone()

        if not co:
            flash("Choose a valid counter.")
            return redirect(url_for("dashboard"))

        c.execute(
            "INSERT INTO invites(business_id,token,counter_id,expires_at) VALUES(?,?,?,?)",
            (bid, token, co["id"], expiry)
        )

    session["last_invite_url"] = url_for(
        "accept_invite", token=token, _external=True
    )
    flash("Invitation created. Share the link with the employee.")
    return redirect(url_for("dashboard"))


@app.route("/staff/join/<token>", methods=["GET", "POST"])
def accept_invite(token):
    with db() as c:
        inv = c.execute(
            """SELECT i.*,b.name business_name,co.name counter_name
            FROM invites i
            JOIN businesses b ON b.id=i.business_id
            LEFT JOIN counters co ON co.id=i.counter_id
            WHERE i.token=?""",
            (token,)
        ).fetchone()

        if not inv or inv["used"] or inv["expires_at"] < stamp():
            abort(404)

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")

            if not name or "@" not in email or len(password) < 8:
                flash("Enter your name, valid email and password of at least 8 characters.")
            else:
                try:
                    c.execute(
                        """INSERT INTO staff
                        (business_id,name,email,password_hash,counter_id)
                        VALUES(?,?,?,?,?)""",
                        (
                            inv["business_id"], name, email,
                            generate_password_hash(password),
                            inv["counter_id"]
                        )
                    )
                    c.execute(
                        "UPDATE invites SET used=1 WHERE id=?",
                        (inv["id"],)
                    )
                    staff = c.execute(
                        "SELECT * FROM staff WHERE business_id=? AND email=?",
                        (inv["business_id"], email)
                    ).fetchone()

                    session.clear()
                    session.update(
                        user_id=staff["id"],
                        business_id=staff["business_id"],
                        role="staff",
                        user_name=name,
                        counter_id=staff["counter_id"]
                    )
                    return redirect(url_for("staff_dashboard"))

                except sqlite3.IntegrityError:
                    flash("This email is already registered in this workspace.")

    return page("Join workspace", """
    <div class="card">
      <h1>Join {{inv['business_name']}}</h1>
      <p>Assigned counter: <b>{{inv['counter_name']}}</b></p>
      <form method="post">
        <label>Your name</label><input name="name" required>
        <label>Email</label><input name="email" type="email" required>
        <label>Create password (8+ characters)</label>
        <input name="password" type="password" minlength="8" required>
        <p><button>Accept invitation & create account</button></p>
      </form>
    </div>
    """, inv=inv)


@app.route("/staff")
@login_required("staff")
def staff_dashboard():
    with db() as c:
        s = c.execute(
            "SELECT * FROM staff WHERE id=?", (session["user_id"],)
        ).fetchone()

        co = c.execute(
            "SELECT * FROM counters WHERE id=?", (s["counter_id"],)
        ).fetchone() if s["counter_id"] else None

        ss = get_session(c, s["business_id"])

        if co:
            tickets = c.execute(
                """SELECT * FROM tickets
                WHERE session_id=? AND (counter_id=? OR counter_id IS NULL)
                ORDER BY CASE status
                  WHEN 'Called' THEN 0
                  WHEN 'Waiting' THEN 1
                  ELSE 2 END,id""",
                (ss["id"], co["id"])
            ).fetchall()
        else:
            tickets = []

    return page("Staff counter", """
    <div class="row">
      <div>
        <h1>Counter workspace</h1>
        <p>Welcome, {{s['name']}} · {{co['name'] if co else 'No counter assigned'}}</p>
      </div>
      <form method="post" action="{{url_for('staff_presence')}}">
        <button class="{{'good' if s['online'] else 'secondary'}}">
          {{'Go Offline' if s['online'] else 'Go Online'}}
        </button>
      </form>
    </div>

    {% if co %}
    <div class="card">
      <h2>{{co['name']}} — {{co['service']}}</h2>
      <p>Only tickets for your assigned counter are shown.</p>
      <form method="post" action="{{url_for('call_next')}}">
        <button class="good">Call Next</button>
      </form>
    </div>

    <div class="card">
      <h2>Find a ticket</h2>
      <form method="get">
        <input name="q" placeholder="Enter ticket number, e.g. QF-20261220-0001"
               value="{{request.args.get('q','')}}">
        <p><button class="secondary">Search</button></p>
      </form>
      {% if request.args.get('q') %}
        {% for t in tickets %}
          {% if request.args.get('q','').lower() in t['ticket_no'].lower() %}
          <p>
            <a href="{{url_for('ticket',token=t['access_token'])}}">{{t['ticket_no']}}</a>
            — {{t['customer_name']}} — {{t['status']}}
          </p>
          {% endif %}
        {% endfor %}
      {% endif %}
    </div>

    <div class="card">
      <h2>Assigned queue</h2>
      <table>
        <tr><th>Ticket</th><th>Customer</th><th>Status</th><th>Actions</th></tr>
        {% for t in tickets %}
        <tr>
          <td>{{t['ticket_no']}}</td>
          <td>{{t['customer_name']}}<br><span class="small">{{t['phone']}}</span></td>
          <td>{{t['status']}}</td>
          <td>
            {% for action in ['Check In','Start Service','Complete','No-show','Cancel'] %}
            <form style="display:inline" method="post"
                  action="{{url_for('ticket_action',ticket_id=t['id'])}}">
              <input type="hidden" name="action" value="{{action}}">
              <button class="secondary" style="padding:6px 8px;margin:2px">{{action}}</button>
            </form>
            {% endfor %}
          </td>
        </tr>
        {% else %}
        <tr><td colspan="4">No tickets in this counter queue.</td></tr>
        {% endfor %}
      </table>
    </div>
    {% else %}
    <div class="card">Ask your owner to assign a counter to your staff account.</div>
    {% endif %}
    """, s=s, co=co, tickets=tickets, request=request)


@app.route("/staff/presence", methods=["POST"])
@login_required("staff")
def staff_presence():
    with db() as c:
        c.execute(
            "UPDATE staff SET online=CASE WHEN online=1 THEN 0 ELSE 1 END WHERE id=?",
            (session["user_id"],)
        )
    return redirect(url_for("staff_dashboard"))


@app.route("/staff/call-next", methods=["POST"])
@login_required("staff")
def call_next():
    bid = session["business_id"]
    cid = session.get("counter_id")

    if not cid:
        flash("No counter assigned.")
        return redirect(url_for("staff_dashboard"))

    with db() as c:
        ss = get_session(c, bid)
        t = c.execute(
            """SELECT * FROM tickets
            WHERE session_id=? AND status='Waiting'
            AND (counter_id=? OR counter_id IS NULL)
            ORDER BY id LIMIT 1""",
            (ss["id"], cid)
        ).fetchone()

        if t:
            c.execute(
                """UPDATE tickets SET counter_id=?,status='Called',
                called_at=?,updated_at=? WHERE id=?""",
                (cid, stamp(), stamp(), t["id"])
            )
            log_action(
                bid, session["user_name"],
                "Called ticket " + t["ticket_no"], t["id"]
            )
            flash("Called " + t["ticket_no"] + ". The previous ticket is not auto-completed.")
        else:
            flash("No waiting tickets.")

    return redirect(url_for("staff_dashboard"))


@app.route("/ticket/action/<int:ticket_id>", methods=["POST"])
@login_required()
def ticket_action(ticket_id):
    action = request.form.get("action", "")
    allowed = [
        "Check In", "Start Service", "Complete",
        "No-show", "Cancel", "Transfer"
    ]

    if action not in allowed:
        abort(400)

    bid = session["business_id"]

    with db() as c:
        t = c.execute(
            "SELECT * FROM tickets WHERE id=? AND business_id=?",
            (ticket_id, bid)
        ).fetchone()

        if not t:
            abort(404)

        if session["role"] == "staff" and t["counter_id"] not in (
            None, session.get("counter_id")
        ):
            abort(403)

        mapping = {
            "Check In": "Checked In",
            "Start Service": "In Service",
            "Complete": "Completed",
            "No-show": "No-show",
            "Cancel": "Cancelled"
        }

        if action == "Transfer":
            target = int(request.form.get("counter_id", 0))
            valid = c.execute(
                "SELECT id FROM counters WHERE id=? AND business_id=?",
                (target, bid)
            ).fetchone()

            if not valid:
                abort(400)

            c.execute(
                "UPDATE tickets SET counter_id=?,updated_at=? WHERE id=?",
                (target, stamp(), ticket_id)
            )

        elif action in mapping:
            c.execute(
                "UPDATE tickets SET status=?,updated_at=? WHERE id=?",
                (mapping[action], stamp(), ticket_id)
            )

        log_action(
            bid, session.get("user_name", "customer"),
            action, ticket_id
        )

    flash("Ticket updated: " + action)
    return redirect(
        url_for("staff_dashboard")
        if session["role"] == "staff"
        else url_for("dashboard")
    )

@app.route("/b/<slug>/poster")
def business_poster(slug):
    with db() as c:
        b = c.execute(
            "SELECT name,slug FROM businesses WHERE slug=?",
            (slug,)
        ).fetchone()

        if not b:
            abort(404)

    qr_svg_url = url_for("business_qr", slug=slug)
    customer_url = url_for(
        "customer", slug=slug, _external=True
    )

    return render_template_string("""
    <!doctype html>
    <html>
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width,initial-scale=1">
      <title>{{b['name']}} · QueueFlow QR Poster</title>

      <style>
        *{box-sizing:border-box}
        body{margin:0;background:#eef2f7;color:#10213a;font-family:Arial,Helvetica,sans-serif}
        .poster{
          width:min(720px,94vw);min-height:920px;margin:28px auto;
          padding:54px 42px;background:#fff;border:12px solid #10213a;
          border-radius:24px;text-align:center;display:flex;
          flex-direction:column;align-items:center;justify-content:space-between
        }
        .brand{font-size:18px;font-weight:800;letter-spacing:3px;color:#2775d8}
        .brand span{color:#12a77a}
        h1{font-size:42px;line-height:1.1;margin:28px 0 12px}
        .sub{font-size:21px;color:#50627a;margin:0}
        .qr{
          width:330px;max-width:75%;padding:16px;
          border:2px solid #dce5f0;border-radius:18px;margin:34px auto
        }
        .qr img{display:block;width:100%;height:auto}
        .scan{font-size:29px;font-weight:800;margin:10px 0}
        .steps{font-size:18px;color:#50627a;line-height:1.6;margin:8px 0 22px}
        .url{font-size:12px;color:#73839a;overflow-wrap:anywhere}
        .footer{
          font-size:13px;color:#73839a;border-top:1px solid #e3eaf2;
          padding-top:18px;width:100%
        }
        .print{
          display:block;margin:16px auto;padding:12px 22px;
          border:0;border-radius:10px;background:#2775d8;
          color:#fff;font-size:16px;font-weight:bold
        }
        @media print{
          body{background:#fff}
          .poster{
            width:100%;min-height:0;height:100vh;margin:0;
            border-radius:0;box-shadow:none;page-break-inside:avoid
          }
          .print{display:none}
          @page{size:A4;margin:8mm}
        }
        @media(max-width:520px){
          .poster{min-height:780px;padding:34px 18px;border-width:8px}
          h1{font-size:32px}
          .scan{font-size:24px}
        }
      </style>
    </head>

    <body>
      <main class="poster">
        <div>
          <div class="brand">QUEUE<span>FLOW</span></div>
          <h1>{{b['name']}}</h1>
          <p class="sub">Join our queue digitally</p>
        </div>

        <div>
          <div class="qr">
            <img src="{{qr_svg_url}}" alt="Scan to join {{b['name']}} queue">
          </div>

          <div class="scan">SCAN TO JOIN QUEUE</div>

          <p class="steps">
            1. Open your phone camera<br>
            2. Scan this QR code<br>
            3. Fill in your details and get your ticket
          </p>

          <div class="url">{{customer_url}}</div>
        </div>

        <div class="footer">
          Powered by QueueFlow · Please ask the reception if you need assistance.
        </div>
      </main>

      <button class="print" onclick="window.print()">
        Print this poster
      </button>
    </body>
    </html>
    """, b=b, qr_svg_url=qr_svg_url, customer_url=customer_url)


@app.route("/b/<slug>/qr.svg")
def business_qr(slug):
    with db() as c:
        b = c.execute(
            "SELECT slug FROM businesses WHERE slug=?",
            (slug,)
        ).fetchone()

        if not b:
            abort(404)

    customer_url = url_for(
        "customer", slug=slug, _external=True
    )

    qr = qrcode.QRCode(
        box_size=10,
        border=4,
        error_correction=qrcode.constants.ERROR_CORRECT_M
    )
    qr.add_data(customer_url)
    qr.make(fit=True)

    image = qr.make_image(image_factory=SvgPathImage)
    output = io.BytesIO()
    image.save(output)
    output.seek(0)

    return send_file(
        output,
        mimetype="image/svg+xml",
        as_attachment=(request.args.get("download") == "1"),
        download_name=f"{slug}-queueflow-qr.svg"
    )


@app.route("/b/<slug>", methods=["GET", "POST"])
def customer(slug):
    with db() as c:
        b = c.execute(
            "SELECT * FROM businesses WHERE slug=?",
            (slug,)
        ).fetchone()

        if not b:
            abort(404)

        open_now, reason = business_is_open(b)

        counters = c.execute(
            """SELECT * FROM counters
            WHERE business_id=? AND active=1 ORDER BY id""",
            (b["id"],)
        ).fetchall()

    if request.method == "POST":
        if not open_now:
            flash(reason)
            return redirect(url_for("customer", slug=slug))

        name = request.form.get("name", "").strip()
        phone = request.form.get("phone", "").strip()
        service = request.form.get("service", "").strip()

        if len(name) < 2 or not service:
            flash("Name and service are required.")

        elif phone and not re.fullmatch(r"[0-9+() -]{7,20}", phone):
            flash("Enter a valid phone number.")

        else:
            with db() as c:
                ss = get_session(c, b["id"])

                # Basic duplicate guard:
                # one active ticket per phone per business/day.
                if phone and c.execute(
                    """SELECT 1 FROM tickets
                    WHERE session_id=? AND phone=?
                    AND status IN ('Waiting','Called','Checked In','In Service')""",
                    (ss["id"], phone)
                ).fetchone():
                    flash("An active ticket already exists for this phone number.")

                else:
                    co = c.execute(
                        """SELECT * FROM counters
                        WHERE business_id=? AND service=? AND active=1""",
                        (b["id"], service)
                    ).fetchone()

                    if not co:
                        flash("Please select a valid service.")
                    else:
                        count = c.execute(
                            """SELECT COUNT(*) n FROM tickets
                            WHERE session_id=? AND service=?""",
                            (ss["id"], service)
                        ).fetchone()["n"]

                        ticket_no = (
                            f"QF-{date.today().strftime('%Y%m%d')}-{count+1:04d}"
                        )
                        token = secrets.token_urlsafe(24)

                        c.execute(
                            """INSERT INTO tickets
                            (business_id,session_id,counter_id,ticket_no,
                             access_token,customer_name,phone,service,
                             created_at,updated_at)
                            VALUES(?,?,?,?,?,?,?,?,?,?)""",
                            (
                                b["id"], ss["id"], co["id"],
                                ticket_no, token, name, phone,
                                service, stamp(), stamp()
                            )
                        )

                        tid = c.execute(
                            "SELECT last_insert_rowid()"
                        ).fetchone()[0]

                        log_action(
                            b["id"], "customer",
                            "Registered " + ticket_no, tid
                        )

                        return redirect(
                            url_for("ticket", token=token)
                        )

    return page("Join queue", """
    <div class="card">
      <span class="pill">{{b['name']}}</span>
      <h1>Join the queue</h1>

      {% if open_now %}
        <p>Registration is open. Fill in your details to get a ticket.</p>

        <form method="post">
          <label>Your name *</label>
          <input name="name" required minlength="2">

          <label>Mobile number (optional unless business requires it)</label>
          <input name="phone" inputmode="tel">

          <label>Select service *</label>
          <select name="service" required>
            <option value="">Choose service</option>
            {% for co in counters %}
            <option value="{{co['service']}}"
              {% if request.args.get('service')==co['service'] %}selected{% endif %}>
              {{co['service']}} — {{co['name']}}
            </option>
            {% endfor %}
          </select>

          <p><button>Get my ticket</button></p>
        </form>

      {% else %}
        <p><b>Registration unavailable.</b></p>
        <p>{{reason}}</p>
      {% endif %}

      <p class="small">
        This demo does not yet verify phone ownership.
        Do not submit sensitive medical or identity information.
      </p>
    </div>
    """, b=b, counters=counters, open_now=open_now,
       reason=reason, request=request)


@app.route("/ticket/<token>")
def ticket(token):
    with db() as c:
        t = c.execute(
            """SELECT t.*,b.name business_name
            FROM tickets t
            JOIN businesses b ON b.id=t.business_id
            WHERE t.access_token=?""",
            (token,)
        ).fetchone()

        if not t:
            abort(404)

        ahead = c.execute(
            """SELECT COUNT(*) n FROM tickets
            WHERE session_id=? AND service=? AND id<? AND status='Waiting'""",
            (t["session_id"], t["service"], t["id"])
        ).fetchone()["n"]

    return page("Your ticket", """
    <div class="card">
      <span class="pill">{{t['business_name']}}</span>
      <h1>Your queue ticket</h1>
      <div class="big">{{t['ticket_no']}}</div>

      <p><b>{{t['customer_name']}}</b> · {{t['service']}}</p>
      <h2>Status: {{t['status']}}</h2>
      <p>People waiting ahead: <b>{{ahead}}</b></p>

      <p class="small">
        Position and status refresh when you reload this page.
        Estimated wait time is not available until service-duration settings are configured.
      </p>

      {% if t['status'] in ['Waiting','Called'] %}
      <form method="post"
            action="{{url_for('customer_cancel',token=t['access_token'])}}"
            onsubmit="return confirm('Cancel this ticket?')">
        <button class="danger">Cancel my ticket</button>
      </form>
      {% endif %}

      <p>
        <a href="{{url_for('ticket',token=t['access_token'])}}">Refresh status</a>
      </p>
    </div>
    """, t=t, ahead=ahead)


@app.route("/ticket/<token>/cancel", methods=["POST"])
def customer_cancel(token):
    with db() as c:
        t = c.execute(
            "SELECT * FROM tickets WHERE access_token=?",
            (token,)
        ).fetchone()

        if not t:
            abort(404)

        if t["status"] in ("Waiting", "Called"):
            c.execute(
                "UPDATE tickets SET status='Cancelled',updated_at=? WHERE id=?",
                (stamp(), t["id"])
            )
            log_action(
                t["business_id"], "customer",
                "Customer cancelled " + t["ticket_no"], t["id"]
            )

    return redirect(url_for("ticket", token=token))


@app.errorhandler(403)
def forbidden(e):
    return page(
        "Access denied",
        "<div class='card'><h1>Access denied</h1><p>Your account does not have permission for this action.</p></div>"
    ), 403


@app.errorhandler(404)
def missing(e):
    return page(
        "Not found",
        "<div class='card'><h1>Page not found</h1><p>The link may be invalid, expired or unavailable.</p></div>"
    ), 404


if __name__ == "__main__":
    print("\nQueueFlow is starting...")
    print("Open http://127.0.0.1:5000 in your browser")
    app.run(host="127.0.0.1", port=5000, debug=False)
