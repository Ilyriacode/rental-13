from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify
from datetime import datetime,timedelta
import mysql.connector
import json
import qrcode
from itsdangerous import URLSafeTimedSerializer
import io
from flask import Flask, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from flask_login import LoginManager
from flask_login import UserMixin
from flask_login import login_user
from flask import send_file
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib import colors
from reportlab.lib.units import inch
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase import pdfmetrics
from functools import wraps
import threading
import os
import requests
from dotenv import load_dotenv
from flask_mail import Mail, Message

from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
import pyotp

load_dotenv('passw.env')

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv("SECRET_KEY")

# Serializer përdoret për token-et e reset password (dhe mundësisht funksione të tjera)
serializer = URLSafeTimedSerializer(app.config['SECRET_KEY'])
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"
limiter = Limiter(get_remote_address, app=app, default_limits=[], storage_uri="memory://")


# ─── FLASK-MAIL ───────────────────────────────────────────────────────────────
app.config['MAIL_SERVER']         = 'smtp.gmail.com'
app.config['MAIL_PORT']           = 587
app.config['MAIL_USE_TLS']        = True
app.config['MAIL_USERNAME']       = os.getenv('GMAIL_USER')
app.config['MAIL_PASSWORD']       = os.getenv('GMAIL_APP_PASSWORD')
app.config['MAIL_DEFAULT_SENDER'] = os.getenv('GMAIL_USER')
mail = Mail(app)
ADMIN_EMAIL = os.getenv('ADMIN_EMAIL')

# ─── I18N (language in session) ────────────────────────────────────────────────
SUPPORTED_LANGS = {"sq", "en", "it"}


@app.route("/api/geocode")
def api_geocode():
    address = request.args.get("address", "").strip()
    if not address:
        return jsonify({"error": "no address"}), 400
    key = os.getenv("LOCATIONIQ_KEY", "")
    if not key:
        return jsonify({"error": "no key"}), 503
    try:
        # Provo adresën direkt, pastaj + Albania
        for q in [address, address + ", Albania"]:
            r = requests.get(
                "https://us1.locationiq.com/v1/search",
                params={"key": key, "q": q, "format": "json", "limit": 1, "countrycodes": "al"},
                timeout=5
            )
            data = r.json()
            if isinstance(data, list) and len(data) > 0:
                return jsonify({
                    "lat": float(data[0]["lat"]),
                    "lng": float(data[0]["lon"]),
                    "formatted": data[0].get("display_name", "")
                })
        return jsonify({"error": "not found"}), 404
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/set-lang/<lang>", methods=["POST"])
def set_lang(lang):
    if lang not in SUPPORTED_LANGS:
        return ("Invalid language", 400)
    session["lang"] = lang
    return ("", 204)


def get_lang():
    return session.get("lang", "sq")

UPLOAD_FOLDER = 'static/images/cars'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024


@login_manager.user_loader
def load_user(user_id):
    conn = get_users_db()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
    user = cursor.fetchone()

    cursor.close()
    conn.close()

    if user:
        return User(user)   # ose modeli yt User
    return None
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

from flask_login import UserMixin

class User(UserMixin):
    def __init__(self, user_data):
        self.id       = user_data["id"]
        self.username = user_data["username"]
        self.email    = user_data.get("email", "")

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


def get_users_db():
    return mysql.connector.connect(
        host=os.getenv("MYSQL_HOST"),
        user=os.getenv("MYSQL_USER"),
        password=os.getenv("MYSQL_PASSWORD"),
        database=os.getenv("MYSQL_USERS_DB")
    )


def get_cars_db():
    return mysql.connector.connect(
        host=os.getenv("MYSQL_HOST"),
        user=os.getenv("MYSQL_USER"),
        password=os.getenv("MYSQL_PASSWORD"),
        database=os.getenv("MYSQL_CARS_DB")
    )


def _loc_display(slug, lang="sq"):
    """Kthen label të bukur për lokacionin sipas slug dhe gjuhës."""
    _labels = {
        "sq": {
            "office":   "🏢 Zyra Rental 13 — Plazh, Durrës",
            "hotel":    "🏨 Hotel (me dorëzim)",
            "airport":  "✈️ Aeroporti",
        },
        "en": {
            "office":   "🏢 Rental 13 Office — Plazh, Durrës",
            "hotel":    "🏨 Hotel (delivery)",
            "airport":  "✈️ Airport",
        },
        "it": {
            "office":   "🏢 Ufficio Rental 13 — Plazh, Durrës",
            "hotel":    "🏨 Hotel (consegna)",
            "airport":  "✈️ Aeroporto",
        },
    }
    if not slug: return "—"
    s = str(slug).lower().strip()
    # Kontrollo slug-et kryesore
    for key in ["office","hotel","airport"]:
        if key in s:
            return _labels.get(lang, _labels["sq"]).get(key, slug)
    return slug


def get_service_by_names(names):
    """
    Kthen shërbimin e parë nga tabela `services` që përputhet me një nga emrat.
    E përdorim për opsionet shtesë (Km pa limit / child seat / second driver),
    që admin ndryshimet të reflektohen kudo.
    """
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        fmt = ",".join(["%s"] * len(names))
        cursor.execute(f"SELECT * FROM services WHERE name IN ({fmt}) LIMIT 1", tuple(names))
        row = cursor.fetchone()
    finally:
        db.close()
    return row


def get_extra_services():
    """
    Merr të gjitha shërbimet e tipit 'extra' nga DB si dict {slug: service}.
    Çmimet janë ruajtur si EUR/100 në DB, prandaj * 100 = LEK.
    Slug-et e njohura: km_unlimited, childseat, driver2, carwash, crossborder.
    """
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM services WHERE service_type='extra' ORDER BY id")
        rows = cursor.fetchall()
    finally:
        db.close()

    # Ndërto dict me slug si çelës, duke u kujdesur për slug-et NULL
    result = {}
    for r in rows:
        slug = r.get("slug") or ""
        if slug:
            r["price_lek"] = int(round(float(r.get("price") or 0) * 100))
            result[slug] = r

    # Fallback me slug-et bazë nëse nuk ka të dhëna
    fallbacks = {
        "km_unlimited": {"name": "Km Pa Limit", "price": 5.5,  "price_lek": 550,  "description": ""},
        "childseat":    {"name": "Karrige Fëmijësh", "price": 5.0, "price_lek": 500, "description": ""},
        "driver2":      {"name": "Shofer i Dytë", "price": 44.0, "price_lek": 4400, "description": ""},
        "carwash":      {"name": "Larje Makine", "price": 10.0, "price_lek": 1000, "description": ""},
        "crossborder":  {"name": "Kalim Kufiri", "price": 40.0, "price_lek": 4000, "description": ""},
    }
    for slug, fb in fallbacks.items():
        if slug not in result:
            result[slug] = fb

    return result



def get_locations(active_only=True):
    """
    Kthe lokacionet nga DB si dict {slug: {...}}.
    Nëse tabela nuk ekziston, kthe fallback hardcoded.
    """
    try:
        db = get_cars_db()
        cursor = db.cursor(dictionary=True)
        if active_only:
            cursor.execute("SELECT * FROM locations WHERE is_active=1 ORDER BY sort_order, id")
        else:
            cursor.execute("SELECT * FROM locations ORDER BY sort_order, id")
        rows = cursor.fetchall()
        db.close()
        if rows:
            return {r["slug"]: r for r in rows}
    except Exception:
        pass
    return {
        "office":  {"id": None, "name": "Zyra Rental13",     "slug": "office",  "pickup_fee": 0,  "dropoff_fee": 0,  "is_active": 1, "sort_order": 1},
        "port":    {"id": None, "name": "Porti Durrës",      "slug": "port",    "pickup_fee": 1000, "dropoff_fee": 1000, "is_active": 1, "sort_order": 2},
        "hotel":   {"id": None, "name": "Hotel",             "slug": "hotel",   "pickup_fee": 10, "dropoff_fee": 10, "is_active": 1, "sort_order": 3},
        "airport": {"id": None, "name": "Aeroporti Tiranës", "slug": "airport", "pickup_fee": 25, "dropoff_fee": 25, "is_active": 1, "sort_order": 4},
    }


def _slug_from_location_name(name, locs):
    """Gjen slug-un nga emri i lokacionit, duke mbështetur emra shqip/italisht."""
    name_lower = (name or "").lower()

    # Alias të njohura për çdo slug
    _aliases = {
        "airport":  ["aeroport", "airport", "tiranë", "tirana", "rinas"],
        "hotel":    ["hotel"],
        "port":     ["port", "porti", "porto"],
        "office":   ["zyr", "office", "rental"],
    }

    # 1) Provo me alias
    for slug, aliases in _aliases.items():
        for a in aliases:
            if a in name_lower:
                return slug

    # 2) Provo me emrin/slug-un e DB
    for slug, loc in locs.items():
        if loc["name"].lower() in name_lower or slug in name_lower:
            return slug

    return "office"


def service_i18n_key(name: str):
    """
    Map DB service names (SQ/EN/IT variants) to i18n keys used in checkout/reservation.
    """
    if not name:
        return None
    n = name.strip()
    mapping = {
        # Basic / Middle / Full Casco (nga fleta fizike)
        "Basic":      "svc.name.basic",
        "Middle":     "svc.name.middle",
        "Full Casco": "svc.name.fullcasco",
        # CDW
        "CDW – Mbrojtje nga Dëmtimet": "svc.name.cdw",
        "CDW - Collision Damage Waiver": "svc.name.cdw",
        "CDW – Collision Damage Waiver": "svc.name.cdw",
        # Super CDW
        "Super CDW – Mbrojtje e Plotë": "svc.name.supercdw",
        "Super CDW - Full Protection": "svc.name.supercdw",
        "Super CDW – Full Protection": "svc.name.supercdw",
        # TP
        "TP – Mbrojtje nga Vjedhja": "svc.name.tp",
        "TP - Theft Protection": "svc.name.tp",
        "TP – Theft Protection": "svc.name.tp",
        # Full package
        "Paketë Mbrojtje e Plotë": "svc.name.fullpkg",
        "Full Protection Package": "svc.name.fullpkg",
        # Extras (DB-driven)
        "Km Pa Limit": "svc.name.kmlimit",
        "Unlimited Km": "svc.name.kmlimit",
        "Sixholi i Fëmijëve": "svc.name.childseat",
        "Child Seat": "svc.name.childseat",
        "Shofer i Dytë": "svc.name.driver2",
        "Second Driver": "svc.name.driver2",
    }
    return mapping.get(n)


def build_invoice_pdf_bytes(*, reservation_id, client_name, client_email, phone, license_nr,
                            car_name, start_date, end_date, pickup_time, dropoff_time,
                            pickup_loc, dropoff_loc, services_html_rows, extras_html_rows,
                            total_price, paid_amount, remaining, payment_type, lang):
    """
    Gjeneron faturë PDF me dizajn profesional — shumëgjuhësh (sq/en/it).
    """
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.units import mm

    labels = {
        "sq": {
            "title": "RENTAL 13 - FATURË REZERVIMI",
            "inv": "Numër Fature",
            "date": "Data",
            "customer": "Klienti",
            "email": "Email",
            "phone": "Telefon",
            "license": "Patentë",
            "car": "Makina",
            "period": "Periudha",
            "pickup": "Marrja",
            "dropoff": "Dorëzimi",
            "services": "Shërbime",
            "extras": "Opsione Shtesë",
            "total": "Totali",
            "paid": "Paguar online",
            "remaining": "E mbetur",
            "paytype": "Lloji pagesës",
        },
        "en": {
            "title": "RENTAL 13 - RESERVATION INVOICE",
            "inv": "Invoice No.",
            "date": "Date",
            "customer": "Customer",
            "email": "Email",
            "phone": "Phone",
            "license": "License",
            "car": "Car",
            "period": "Period",
            "pickup": "Pickup",
            "dropoff": "Drop-off",
            "services": "Services",
            "extras": "Extras",
            "total": "Total",
            "paid": "Paid online",
            "remaining": "Remaining",
            "paytype": "Payment type",
        },
        "it": {
            "title": "RENTAL 13 - FATTURA PRENOTAZIONE",
            "inv": "N. Fattura",
            "date": "Data",
            "customer": "Cliente",
            "email": "Email",
            "phone": "Telefono",
            "license": "Patente",
            "car": "Auto",
            "period": "Periodo",
            "pickup": "Ritiro",
            "dropoff": "Restituzione",
            "services": "Servizi",
            "extras": "Opzioni extra",
            "total": "Totale",
            "paid": "Pagato online",
            "remaining": "Rimanente",
            "paytype": "Tipo pagamento",
        }
    }
    L = labels.get(lang, labels["sq"])

    # Payment type label i18n
    _pt_labels = {
        "sq": {"deposit":"Depozitë 15%","full":"E Plotë 100%","cash":"Cash"},
        "en": {"deposit":"Deposit 15%","full":"Full 100%","cash":"Cash"},
        "it": {"deposit":"Caparra 15%","full":"Totale 100%","cash":"Contanti"},
    }.get(lang, {"deposit":"Depozitë 15%","full":"E Plotë 100%","cash":"Cash"})
    pay_type_label = _pt_labels.get(payment_type, payment_type or "—")

    invoice_number = f"INV-{datetime.now().year}-{int(reservation_id):05d}"
    buf = io.BytesIO()

    # ── Ngjyrat ───────────────────────────────────────────────────────────────
    C_PRIMARY  = colors.HexColor("#1a73e8")
    C_DARK     = colors.HexColor("#1a1a2e")
    C_LIGHT    = colors.HexColor("#f4f7fb")
    C_BORDER   = colors.HexColor("#dde3ef")
    C_MUTED    = colors.HexColor("#5a6070")
    C_GREEN    = colors.HexColor("#16a34a")
    C_AMBER    = colors.HexColor("#d97706")
    C_WHITE    = colors.white

    # ── Stilet ───────────────────────────────────────────────────────────────
    styles = getSampleStyleSheet()
    sty_normal = ParagraphStyle("N", parent=styles["Normal"],
        fontName="Helvetica", fontSize=9, leading=13, textColor=C_MUTED)
    sty_bold = ParagraphStyle("B", parent=sty_normal,
        fontName="Helvetica-Bold", textColor=C_DARK)
    sty_label = ParagraphStyle("LBL", parent=sty_normal,
        fontName="Helvetica-Bold", fontSize=7, textColor=C_PRIMARY,
        spaceAfter=4, spaceBefore=10)
    sty_title = ParagraphStyle("T", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=18, textColor=C_WHITE, leading=22)
    sty_sub = ParagraphStyle("S", parent=styles["Normal"],
        fontName="Helvetica", fontSize=9, textColor=colors.HexColor("#a0b8d8"), leading=13)
    sty_inv = ParagraphStyle("I", parent=styles["Normal"],
        fontName="Helvetica", fontSize=8, textColor=colors.HexColor("#c0d0e8"), leading=12)
    sty_total_lbl = ParagraphStyle("TL", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=10, textColor=C_MUTED)
    sty_total_val = ParagraphStyle("TV", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=10, textColor=C_DARK)
    sty_grand_lbl = ParagraphStyle("GL", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=13, textColor=C_PRIMARY)
    sty_grand_val = ParagraphStyle("GV", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=13, textColor=C_PRIMARY)
    sty_paid_val = ParagraphStyle("PV", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=11, textColor=C_GREEN)
    sty_rem_val = ParagraphStyle("RV", parent=styles["Normal"],
        fontName="Helvetica-Bold", fontSize=10, textColor=C_AMBER)
    sty_footer = ParagraphStyle("F", parent=styles["Normal"],
        fontName="Helvetica", fontSize=7.5, textColor=colors.HexColor("#888888"),
        alignment=1, leading=11)
    sty_svc = ParagraphStyle("SVC", parent=sty_normal, leftIndent=6, leading=14)

    W, H = A4
    doc = SimpleDocTemplate(buf, pagesize=A4,
        leftMargin=18*mm, rightMargin=18*mm, topMargin=0, bottomMargin=18*mm)

    story = []

    # ── HEADER (band i kaltër) ─────────────────────────────────────────────
    col_w = W - 36*mm
    header_data = [[
        Paragraph("RENTAL 13", sty_title),
        Paragraph(f"{L['inv']}: <b>{invoice_number}</b><br/>{L['date']}: {datetime.now().strftime('%d/%m/%Y')}", sty_inv),
    ]]
    ht = Table(header_data, colWidths=[col_w*0.6, col_w*0.4])
    ht.setStyle(TableStyle([
        ("BACKGROUND",   (0,0), (-1,-1), C_PRIMARY),
        ("TOPPADDING",   (0,0), (-1,-1), 16),
        ("BOTTOMPADDING",(0,0), (-1,-1), 16),
        ("LEFTPADDING",  (0,0), (-1,-1), 14),
        ("RIGHTPADDING", (-1,0),(-1,-1), 14),
        ("VALIGN",       (0,0), (-1,-1), "MIDDLE"),
        ("ALIGN",        (1,0), (1,-1),  "RIGHT"),
        ("ROWBACKGROUNDS",(0,0),(-1,-1),[C_PRIMARY]),
    ]))
    story.append(ht)
    story.append(Spacer(1, 5*mm))

    # ── INFO KLIENTI + REZERVIMI ──────────────────────────────────────────
    def _row(lbl, val):
        return [Paragraph(lbl, sty_bold), Paragraph(str(val) if val else "—", sty_normal)]

    _ptime = f" — {pickup_time}" if pickup_time and pickup_time not in ("—","") else ""
    _dtime = f" — {dropoff_time}" if dropoff_time and dropoff_time not in ("—","") else ""

    info_data = [
        _row(f"{L['customer']}:", client_name),
        _row("Email:",    client_email),
        _row(f"{L['phone']}:",    phone),
        _row(f"{L['license']}:",  license_nr),
        _row(f"{L['car']}:",      car_name),
        _row(f"{L['pickup']}:",   f"{start_date}{_ptime}  ·  {_loc_display(pickup_loc, lang)}"),
        _row(f"{L['dropoff']}:",  f"{end_date}{_dtime}  ·  {_loc_display(dropoff_loc, lang)}"),
    ]
    info_t = Table(info_data, colWidths=[col_w*0.3, col_w*0.7])
    info_t.setStyle(TableStyle([
        ("FONTNAME",    (0,0),(-1,-1), "Helvetica"),
        ("FONTSIZE",    (0,0),(-1,-1), 9),
        ("TOPPADDING",  (0,0),(-1,-1), 3),
        ("BOTTOMPADDING",(0,0),(-1,-1),3),
        ("LEFTPADDING", (0,0),(-1,-1), 0),
        ("ROWBACKGROUNDS",(0,0),(-1,-1),[C_WHITE, C_LIGHT]),
        ("LINEBELOW",   (0,-1),(-1,-1), 0.3, C_BORDER),
    ]))
    story.append(info_t)
    story.append(Spacer(1, 5*mm))

    # ── SHËRBIMET ─────────────────────────────────────────────────────────
    story.append(Paragraph(L["services"].upper(), sty_label))
    story.append(HRFlowable(width="100%", thickness=0.5, color=C_BORDER, spaceAfter=3))
    for line in (services_html_rows or "—").split("\n"):
        line = line.strip()
        if line:
            story.append(Paragraph(f"• {line}" if not line.startswith("•") else line, sty_svc))
    story.append(Spacer(1, 4*mm))

    # ── OPSIONET ──────────────────────────────────────────────────────────
    story.append(Paragraph(L["extras"].upper(), sty_label))
    story.append(HRFlowable(width="100%", thickness=0.5, color=C_BORDER, spaceAfter=3))
    for line in (extras_html_rows or "—").split("\n"):
        line = line.strip()
        if line:
            story.append(Paragraph(f"• {line}" if not line.startswith("•") else line, sty_svc))
    story.append(Spacer(1, 5*mm))

    # ── TOTALI ────────────────────────────────────────────────────────────
    story.append(Paragraph(L["total"].upper(), sty_label))
    story.append(HRFlowable(width="100%", thickness=0.5, color=C_BORDER, spaceAfter=3))

    _paid_lbl   = L["paid"]
    _rem_lbl    = L["remaining"]
    _total_lbl  = L["total"]

    tot_data = [
        [Paragraph(f"{L['paytype']}:", sty_bold), Paragraph(pay_type_label, sty_normal)],
        [Paragraph(f"{_total_lbl}:", sty_grand_lbl), Paragraph(f"{total_price:,.0f} LEK", sty_grand_val)],
        [Paragraph(f"{_paid_lbl}:", sty_bold), Paragraph(f"{paid_amount:,.0f} LEK ✓", sty_paid_val)],
    ]
    if remaining and float(remaining) > 0:
        tot_data.append([Paragraph(f"{_rem_lbl}:", sty_bold), Paragraph(f"{remaining:,.0f} LEK", sty_rem_val)])

    tot_t = Table(tot_data, colWidths=[col_w*0.45, col_w*0.55])
    tot_t.setStyle(TableStyle([
        ("FONTNAME",     (0,0),(-1,-1),"Helvetica"),
        ("TOPPADDING",   (0,0),(-1,-1),4),
        ("BOTTOMPADDING",(0,0),(-1,-1),4),
        ("LEFTPADDING",  (0,0),(-1,-1),0),
        ("BACKGROUND",   (0,1),(-1,1), C_LIGHT),
        ("LINEABOVE",    (0,1),(-1,1), 0.5, C_PRIMARY),
        ("LINEBELOW",    (0,1),(-1,1), 0.5, C_PRIMARY),
        ("ROWBACKGROUNDS",(0,0),(-1,-1),[C_WHITE, C_LIGHT, C_WHITE, C_WHITE]),
    ]))
    story.append(tot_t)
    story.append(Spacer(1, 8*mm))

    # ── FOOTER ────────────────────────────────────────────────────────────
    story.append(HRFlowable(width="100%", thickness=0.5, color=C_BORDER, spaceAfter=4))
    _co = {
        "sq": "Rental 13  ·  Plazh, Durrës, Shqipëri  ·  +355 69 978 8808  ·  rental.13durres@gmail.com",
        "en": "Rental 13  ·  Plazh, Durrës, Albania  ·  +355 69 978 8808  ·  rental.13durres@gmail.com",
        "it": "Rental 13  ·  Plazh, Durrës, Albania  ·  +355 69 978 8808  ·  rental.13durres@gmail.com",
    }.get(lang, "Rental 13  ·  Plazh, Durrës  ·  +355 69 978 8808  ·  rental.13durres@gmail.com")
    story.append(Paragraph(_co, sty_footer))

    doc.build(story)
    buf.seek(0)
    return invoice_number, buf.read()


def email_i18n(lang: str):
    lang = lang if lang in ("sq", "en", "it") else "sq"
    if lang == "it":
        return {
            "per_day": "L/giorno",
            "no_services": "Nessun servizio selezionato",
        }
    if lang == "en":
        return {
            "per_day": "L/day",
            "no_services": "No services selected",
        }
    return {
        "per_day": "L/ditë",
        "no_services": "Asnjë shërbim i zgjedhur",
    }


# login_required vjen nga flask_login (importuar sipër)


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("admin_logged_in"):
            return redirect("/admin/login")
        return f(*args, **kwargs)
    return decorated


def _calc_totals(car, services):
    services_total = 0
    for s in services:
        if "total" in s:
            services_total += float(s["total"])
        else:
            price = float(s.get("pricePerDay", s.get("price", 0)))
            days = int(s.get("days", 1))
            qty = int(s.get("qty", 1))
            services_total += price * days * qty
    car_total = float(car["total"]) if car else 0
    return car_total, services_total, services_total + car_total


def get_user_by_email(email):
    """
    Kthen një dict nga tabela `users` ose None nëse email-i nuk ekziston.
    Përdor të njëjtën DB si login/register.
    """
    db = get_users_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM users WHERE email = %s", (email,))
        user = cursor.fetchone()
    finally:
        db.close()
    return user


def set_user_password(user, new_password):
    """
    Përditëson fjalëkalimin e përdoruesit (hash-uar) në tabelën `users`.
    `user` është dict i kthyer nga get_user_by_email.
    """
    hashed = generate_password_hash(new_password)
    db = get_users_db()
    try:
        cursor = db.cursor()
        cursor.execute(
            "UPDATE users SET password = %s WHERE id = %s",
            (hashed, user["id"]),
        )
        db.commit()
    finally:
        db.close()


def superadmin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not session.get("superadmin_logged_in"):
            return redirect("/superadmin/login")
        return f(*args, **kwargs)
    return decorated
# ─── EMAIL HELPERS ────────────────────────────────────────────────────────────

def _email_wrap(header_label, header_title, header_sub, body_html, footer_text, accent="#1a73e8"):
    """Wrapper UNIX-modern për çdo email të EkoRent."""
    return f"""<!DOCTYPE html>
<html lang="sq">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>{header_title}</title></head>
<body style="margin:0;padding:0;background:#f0f4f8;font-family:'Courier New',Courier,monospace;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#f0f4f8;padding:32px 16px;">
<tr><td align="center">
<table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid #dde3ef;box-shadow:0 4px 32px rgba(26,115,232,0.09);">
  <tr><td style="background:{accent};padding:28px 32px;">
    <p style="margin:0 0 8px;font-size:10px;font-weight:700;letter-spacing:2.5px;text-transform:uppercase;color:rgba(255,255,255,0.55);">&gt;&nbsp;{header_label}</p>
    <h1 style="margin:0 0 5px;font-size:21px;font-weight:700;color:#ffffff;letter-spacing:-0.3px;font-family:'Courier New',Courier,monospace;">{header_title}</h1>
    <p style="margin:0;font-size:13px;color:rgba(255,255,255,0.65);font-family:'Courier New',Courier,monospace;">{header_sub}</p>
  </td></tr>
  <tr><td style="padding:32px 32px 24px;">
    {body_html}
  </td></tr>
  <tr><td style="background:#f8faff;border-top:1px solid #dde3ef;padding:14px 32px;text-align:center;">
    <p style="margin:0;font-size:11px;color:#a0aab8;letter-spacing:0.5px;font-family:'Courier New',Courier,monospace;">{footer_text}</p>
  </td></tr>
</table>
</td></tr>
</table>
</body></html>"""


def _esec(title, rows_html, accent="#1a73e8"):
    return f"""<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:18px;border:1px solid #dde3ef;border-radius:10px;overflow:hidden;">
  <tr><td style="background:#f4f7fb;padding:9px 16px;border-bottom:1px solid #dde3ef;">
    <p style="margin:0;font-size:10px;font-weight:700;letter-spacing:2px;text-transform:uppercase;color:{accent};font-family:'Courier New',Courier,monospace;">$ {title}</p>
  </td></tr>
  <tr><td style="padding:2px 0;">
    <table width="100%" cellpadding="0" cellspacing="0">{rows_html}</table>
  </td></tr>
</table>"""


def _erow(label, value, vc="#1a1a2e"):
    return (
        f'''<tr>'''
        f'''<td style="padding:9px 16px;font-size:13px;color:#5a6070;width:42%;border-bottom:1px solid #f4f7fb;font-family:'Courier New',Courier,monospace;">— {label}</td>'''
        f'''<td style="padding:9px 16px;font-size:13px;font-weight:600;color:{vc};border-bottom:1px solid #f4f7fb;font-family:'Courier New',Courier,monospace;">{value}</td>'''
        f'''</tr>'''
    )


def send_reset_email(email, token):
    """Dërgon email për reset password — dizajn UNIX modern."""
    reset_url = url_for("reset_password", token=token, _external=True)
    lang = get_lang()

    if lang == "it":
        subject  = "Reimposta password — Eko Rent"
        lbl      = "SICUREZZA ACCOUNT"
        title    = "Reimposta la password"
        sub      = "Link valido per 1 ora"
        greeting = "Ciao,"
        txt      = "Hai richiesto di reimpostare la password. Il link scade tra <strong>1 ora</strong>."
        btn      = "Reimposta Password &rarr;"
        note     = "Se non hai richiesto questa operazione, ignora questa email."
        footer   = "&copy; 2026 Eko Rent &mdash; Tutti i diritti riservati"
    elif lang == "en":
        subject  = "Reset your password — Eko Rent"
        lbl      = "ACCOUNT SECURITY"
        title    = "Reset your password"
        sub      = "Link valid for 1 hour"
        greeting = "Hello,"
        txt      = "You requested a password reset. The link expires in <strong>1 hour</strong>."
        btn      = "Reset Password &rarr;"
        note     = "If you didn't request this, you can safely ignore this email."
        footer   = "&copy; 2026 Eko Rent &mdash; All rights reserved"
    else:
        subject  = "Rivendos fjalëkalimin — Eko Rent"
        lbl      = "SIGURIA E LLOGARISË"
        title    = "Rivendos fjalëkalimin"
        sub      = "Linku është i vlefshëm për 1 orë"
        greeting = "Përshëndetje,"
        txt      = "Keni kërkuar rivendosjen e fjalëkalimit. Linku skadon pas <strong>1 ore</strong>."
        btn      = "Rivendos Fjalëkalimin &rarr;"
        note     = "Nëse nuk e keni kërkuar ju, thjesht injoroje këtë email."
        footer   = "&copy; 2026 Eko Rent &mdash; Të gjitha të drejtat e rezervuara"

    body = (
        f'''<p style="margin:0 0 6px;font-size:15px;color:#1a1a2e;font-weight:700;font-family:'Courier New',monospace;">{greeting}</p>'''
        f'''<p style="margin:0 0 26px;font-size:14px;color:#5a6070;line-height:1.75;font-family:Arial,sans-serif;">{txt}</p>'''
        f'''<table cellpadding="0" cellspacing="0" style="margin:0 0 28px;">'''
        f'''  <tr><td style="background:#1a73e8;border-radius:8px;">'''
        f'''    <a href="{reset_url}" style="display:inline-block;padding:14px 34px;font-size:12px;font-weight:700;font-family:'Courier New',monospace;letter-spacing:1.2px;text-transform:uppercase;color:#ffffff;text-decoration:none;">{btn}</a>'''
        f'''  </td></tr>'''
        f'''</table>'''
        f'''<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:20px;border:1px solid #dde3ef;border-radius:8px;overflow:hidden;">'''
        f'''  <tr><td style="background:#f4f7fb;padding:9px 16px;border-bottom:1px solid #dde3ef;">'''
        f'''    <p style="margin:0;font-size:10px;font-weight:700;letter-spacing:2px;text-transform:uppercase;color:#a0aab8;font-family:'Courier New',monospace;">// LINK DIREKT</p>'''
        f'''  </td></tr>'''
        f'''  <tr><td style="padding:12px 16px;">'''
        f'''    <a href="{reset_url}" style="font-size:11px;color:#1a73e8;word-break:break-all;text-decoration:none;font-family:'Courier New',monospace;">{reset_url}</a>'''
        f'''  </td></tr>'''
        f'''</table>'''
        f'''<table width="100%" cellpadding="0" cellspacing="0" style="border:1px solid rgba(26,115,232,0.15);border-radius:8px;background:#f4f8ff;">'''
        f'''  <tr><td style="padding:14px 16px;">'''
        f'''    <p style="margin:0;font-size:12px;color:#5a6070;line-height:1.6;font-family:Arial,sans-serif;">&#128274;&nbsp;{note}</p>'''
        f'''  </td></tr>'''
        f'''</table>'''
    )

    html_body = _email_wrap(lbl, title, sub, body, footer, accent="#1a73e8")
    try:
        msg = Message(subject=subject, recipients=[email], html=html_body)
        mail.send(msg)
    except Exception as e:
        print(f"RESET LINK për {email}: {reset_url}")
        print(f"Send reset email error: {e}")

# ─── ROUTES ───────────────────────────────────────────────────────────────────




@app.route("/")
def index():
    db = get_cars_db()
    cursor = db.cursor(dictionary=True)

    cursor.execute("SELECT * FROM services")
    services = cursor.fetchall()

    try:
        cursor.execute("SELECT * FROM reviews WHERE approved=1 ORDER BY created_at DESC LIMIT 6")
        reviews = cursor.fetchall()
    except Exception:
        reviews = []

    db.close()
    return render_template("index.html", services=services, reviews=reviews)


@app.route("/submit-review", methods=["POST"])
def submit_review():
    name    = request.form.get("name", "").strip()
    stars   = int(request.form.get("stars", 5))
    comment = request.form.get("comment", "").strip()
    if name and comment and stars in range(1, 6):
        db = get_cars_db()
        try:
            cursor = db.cursor()
            cursor.execute(
                "INSERT INTO reviews (name, stars, comment, approved) VALUES (%s,%s,%s,1)",
                (name, stars, comment)
            )
            db.commit()
        except Exception:
            pass
        finally:
            db.close()
    return redirect(url_for("index") + "#reviews")

@app.route("/services")
def services_page():
    db = get_cars_db()
    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT * FROM services ORDER BY recommended ASC, id ASC")
    services = cursor.fetchall()
    db.close()
    return render_template("services.html", services=services)

@app.route("/service/<int:service_id>")
def service_detail(service_id):
    db = get_cars_db()
    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT * FROM services WHERE id = %s", (service_id,))
    service = cursor.fetchone()
    db.close()
    if not service:
        return redirect(url_for("index"))
    return render_template("service_detail.html", service=service)

@app.route("/about")
def about():
    return render_template("about.html")

@app.route("/contact")
def contact():
    return render_template("contact.html")


# ─── AUTH ─────────────────────────────────────────────────────────────────────

@app.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def register():
    if request.method == "POST":
        username = request.form.get("username")
        email = request.form.get("email")
        password = request.form.get("password")

        if not username or not email or not password:
            flash("All fields are required!", "error")
            return redirect(url_for("register"))

        hashed_password = generate_password_hash(password)
        db = get_users_db()
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute("SELECT * FROM users WHERE email = %s", (email,))
            if cursor.fetchone():
                flash("Email already registered!", "error")
                return redirect(url_for("register"))
            cursor.execute(
                "INSERT INTO users (username, email, password) VALUES (%s, %s, %s)",
                (username, email, hashed_password)
            )
            db.commit()
        finally:
            db.close()

        flash("Registration successful! Please login.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
@limiter.limit("20 per hour")
def login():
    if request.method == "POST":
        email = request.form.get("email")
        password = request.form.get("password")

        if not email or not password:
            flash("All fields are required", "error")
            return redirect(url_for("login"))

        db = get_users_db()
        try:
            cursor = db.cursor(dictionary=True)
            cursor.execute("SELECT * FROM users WHERE email = %s", (email,))
            user = cursor.fetchone()
        finally:
            db.close()

        if user and check_password_hash(user["password"], password):
            user_obj = User(user)
            login_user(user_obj)
            session['username'] = user['username']
            return redirect(url_for("index"))
        else:
            flash("Wrong email or password", "error")
            return redirect(url_for("login"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    from flask_login import logout_user
    logout_user()
    session.pop("user_id", None)
    session.pop("username", None)
    flash("You have been logged out successfully", "success")
    return redirect(url_for("index"))

@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email')
        user = get_user_by_email(email)
        if not user:
            flash('Email nuk u gjet', 'error')
            return redirect(url_for('forgot_password'))
        token = serializer.dumps(email, salt='password-reset-salt')
        send_reset_email(email, token)
        flash('Nëse email ekziston, u dërgua një link për reset.', 'info')
        return redirect(url_for('login'))  # ose faqja që do ti
    return render_template('forgot_password.html')

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    try:
        email = serializer.loads(token, salt='password-reset-salt', max_age=3600)  # 1 orë
    except Exception:
        flash('Link i pavlefshëm ose i skaduar', 'error')
        return redirect(url_for('login'))
    user = get_user_by_email(email)
    if not user:
        flash('Përdoruesi nuk u gjet', 'error')
        return redirect(url_for('login'))
    if request.method == 'POST':
        new_password = request.form.get('password')
        confirm_password = request.form.get('confirm_password')
        if new_password != confirm_password:
            flash('Fjalëkalimet nuk përputhen', 'error')
            return redirect(request.url)
        set_user_password(user, new_password)
        flash('Fjalëkalimi u ndryshua me sukses', 'success')
        return redirect(url_for('login'))
    return render_template('reset_password.html', email=email)

@app.route("/dashboard")
@login_required
def dashboard():
    db_users = get_users_db()
    db_cars  = get_cars_db()
    try:
        # Merr userin
        cursor_u = db_users.cursor(dictionary=True)
        cursor_u.execute("SELECT * FROM users WHERE id = %s", (current_user.id,))
        user = cursor_u.fetchone()
        cursor_u.close()

        # Merr rezervimet e userit sipas email
        cursor_c = db_cars.cursor(dictionary=True)
        cursor_c.execute("""
            SELECT r.*, c.brand, c.model, c.photos
            FROM reservations r
            JOIN cars c ON r.car_id = c.id
            WHERE r.email = %s
            ORDER BY r.id DESC
            LIMIT 10
        """, (user['email'],))
        recent_reservations = cursor_c.fetchall()

        total_res   = len(recent_reservations)
        paid_res    = sum(1 for r in recent_reservations if r.get('status') == 'paid')
        total_spent = sum(float(r['total_price'] or 0) for r in recent_reservations if r.get('status') == 'paid')
        cursor_c.close()

    finally:
        db_users.close()
        db_cars.close()

    return render_template("dashboard.html",
        user=user,
        recent_reservations=recent_reservations,
        total_res=total_res,
        paid_res=paid_res,
        total_spent=total_spent
    )


# ─── CARS ─────────────────────────────────────────────────────────────────────

@app.route("/dashboard/update-profile", methods=["POST"])
@login_required
def update_profile():
    username = request.form.get("username")
    email    = request.form.get("email")
    phone    = request.form.get("phone")
    license_number = request.form.get("license_number")

    db = get_users_db()
    try:
        cursor = db.cursor()
        cursor.execute("""
            UPDATE users SET username=%s, email=%s
            WHERE id=%s
        """, (username, email, current_user.id))
        db.commit()
    finally:
        db.close()

    flash("Profili u përditësua me sukses!", "success")
    return redirect(url_for("dashboard"))


@app.route("/dashboard/change-password", methods=["POST"])
@login_required
def change_password():
    old_password     = request.form.get("old_password")
    new_password     = request.form.get("new_password")
    confirm_password = request.form.get("confirm_password")

    if new_password != confirm_password:
        flash("Fjalëkalimet e reja nuk përputhen!", "error")
        return redirect(url_for("dashboard"))

    db = get_users_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM users WHERE id=%s", (current_user.id,))
        user = cursor.fetchone()

        if not check_password_hash(user["password"], old_password):
            flash("Fjalëkalimi i vjetër është i gabuar!", "error")
            return redirect(url_for("dashboard"))

        cursor.execute(
            "UPDATE users SET password=%s WHERE id=%s",
            (generate_password_hash(new_password), current_user.id)
        )
        db.commit()
    finally:
        db.close()

    flash("Fjalëkalimi u ndryshua me sukses!", "success")
    return redirect(url_for("dashboard"))


@app.route("/cars")
def cars():
    start_date_str = request.args.get("start_date")
    end_date_str   = request.args.get("end_date")
    pickup_time    = request.args.get("pickup_time", "")
    dropoff_time   = request.args.get("dropoff_time", "")
    driver_age     = request.args.get("driver_age", "")

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM cars ORDER BY price_per_day ASC")
        cars_list = cursor.fetchall()

        if start_date_str and end_date_str:
            try:
                start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").date()
                end_dt   = datetime.strptime(end_date_str,   "%Y-%m-%d").date()
                pickup_t_q  = request.args.get("pickup_time", "")
                dropoff_t_q = request.args.get("dropoff_time", "")
                num_days = calc_days_with_time(start_dt, end_dt, pickup_t_q, dropoff_t_q)
            except ValueError:
                start_dt = end_dt = None
                num_days = 1

            if start_dt and end_dt:
                cursor.execute("""
                    SELECT car_id
                    FROM reservations
                    WHERE status IN ('paid','cash')
                      AND NOT (end_date < %s OR start_date > %s)
                """, (start_date_str, end_date_str))
                booked_car_ids = {row["car_id"] for row in cursor.fetchall()}
                _is_seasonal = get_seasonal_rule(start_dt) is not None
                for car in cars_list:
                    car["is_available"]    = car["id"] not in booked_car_ids
                    car["num_days"]        = num_days
                    car["effective_price"] = get_effective_price(car, start_dt, end_dt)
                    car["is_seasonal"]     = _is_seasonal
            else:
                for car in cars_list:
                    car["is_available"]    = True
                    car["num_days"]        = 1
                    car["effective_price"] = get_effective_price(car)
                    car["is_seasonal"]     = False
        else:
            for car in cars_list:
                car["is_available"]    = (car.get("status") != "reserved")
                car["num_days"]        = 1
                car["effective_price"] = get_effective_price(car)
                car["is_seasonal"]     = False

    finally:
        db.close()

    cars_list.sort(key=lambda c: (0 if c["is_available"] else 1, c["effective_price"]))

    return render_template(
        "for.html",
        cars             = cars_list,
        start_date       = start_date_str or "",
        end_date         = end_date_str   or "",
        pickup_time      = pickup_time,
        dropoff_time     = dropoff_time,
        driver_age       = driver_age,
        pickup_location  = request.args.get("pickup_location", ""),
        dropoff_location = request.args.get("dropoff_location", ""),
        rate             = 100,
    )


@app.route("/car/<int:car_id>")
def car_detail(car_id):
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM cars WHERE id = %s", (car_id,))
        car = cursor.fetchone()
    finally:
        db.close()

    location_labels = {
        'aeroporti': '✈ Aeroporti i Tiranës',
        'porti':     '⚓ Porti i Durrësit',
        'hotel':     '🏨 Hotel',
        'zyra':      '🏢 Zyra Rental 13',
    }
    pickup_loc  = request.args.get('pickup_location',  '')
    dropoff_loc = request.args.get('dropoff_location', '')

    _sd = request.args.get('start_date', '')
    _ed = request.args.get('end_date', '')
    if car:
        car["effective_price"] = get_effective_price(car, _sd or None, _ed or None)
        car["is_seasonal"]     = get_seasonal_rule(_sd or None) is not None
    return render_template(
        "car_detail.html",
        car=car,
        pickup_location=pickup_loc,
        dropoff_location=dropoff_loc,
        pickup_location_label=location_labels.get(pickup_loc, pickup_loc),
        dropoff_location_label=location_labels.get(dropoff_loc, dropoff_loc),
        start_date=_sd,
        end_date=_ed,
        pickup_time=request.args.get('pickup_time', ''),
        dropoff_time=request.args.get('dropoff_time', ''),
        driver_age=request.args.get('driver_age', '25'),
        rate=100,
    )


@app.route("/reserve/<int:car_id>", methods=["GET", "POST"])
def reserve(car_id):

    conn = get_cars_db()
    cursor = conn.cursor(dictionary=True)

    # Merr makinën
    cursor.execute("SELECT * FROM cars WHERE id = %s", (car_id,))
    car = cursor.fetchone()

    if not car:
        cursor.close()
        conn.close()
        flash("Makina nuk u gjet!", "error")
        return redirect(url_for("cars"))

    # Merr shërbimet
    cursor.execute("SELECT * FROM services")
    services = cursor.fetchall()

    # Merr datat e rezervuara — vetëm paid i tregon si të zëna
    cursor.execute("""
        SELECT start_date, end_date
        FROM reservations
        WHERE car_id = %s
        AND status IN ('paid','cash')
    """, (car_id,))

    reservations = cursor.fetchall()

    booked_dates = [
        {
            "from": r["start_date"].strftime("%Y-%m-%d"),
            "to": r["end_date"].strftime("%Y-%m-%d")
        }
        for r in reservations
    ]

    if request.method == "POST":

        start_date = request.form.get("start_date")
        end_date = request.form.get("end_date")
        first_name = request.form.get("first_name")
        last_name = request.form.get("last_name")
        phone = request.form.get("phone")
        license_id = request.form.get("license_number")
        driver_age = request.form.get("driver_age", "25")
        selected_service_ids = request.form.getlist("service_id")
        pickup_time = request.form.get("pickup_time")
        dropoff_time = request.form.get("dropoff_time")
        pickup_location = request.form.get("pickup_location")
        dropoff_location = request.form.get("dropoff_location")

        if not all([start_date, end_date, first_name, last_name, phone, license_id]):
            flash("Plotëso të gjitha fushat!", "error")
            return redirect(request.url)

        # Kontroll konflikt — vetëm 'paid' bllokon datat
        cursor.execute("""
            SELECT id FROM reservations
            WHERE car_id = %s
            AND status IN ('paid','cash')
            AND NOT (end_date < %s OR start_date > %s)
        """, (car_id, start_date, end_date))

        if cursor.fetchone():
            flash("Kjo periudhë është e rezervuar!", "error")
            return redirect(request.url)

        # Llogarit numrin e ditëve
        try:
            from datetime import date as _date
            _sd = _date.fromisoformat(str(start_date))
            _ed = _date.fromisoformat(str(end_date))
            days = max(1, (_ed - _sd).days)
        except Exception:
            days = 1

        # Kontroll minimum 2 ditë
        if days < 2:
            flash("Minimumi i rezervimit është 2 ditë. Për 1 ditë na kontaktoni në WhatsApp.", "error")
            return redirect(request.url)

        # Ndërto services JSON që të shfaqet në admin edhe para pagesës
        selected_services_list = []
        if selected_service_ids:
            try:
                selected_ids_int = {int(x) for x in selected_service_ids}
            except Exception:
                selected_ids_int = set()
            for s in services:
                if s.get("id") in selected_ids_int:
                    try:
                        _s_price = float(s.get("price") or 0)
                        _s_name  = s.get("name","")
                        _s_basic = _s_name.lower() == "basic"
                        _s_days  = 1 if _s_basic else days
                        _s_total = _s_price * _s_days
                        selected_services_list.append({
                            "id":    s.get("id"),
                            "name":  _s_name,
                            "price": _s_price,
                            "days":  _s_days,
                            "total": _s_total,
                        })
                    except Exception:
                        selected_services_list.append({
                            "id":    s.get("id"),
                            "name":  s.get("name"),
                            "price": s.get("price") or 0,
                            "days":  days,
                            "total": float(s.get("price") or 0) * days,
                        })
        services_json_pending = json.dumps(selected_services_list)

        # ── Ruaj të dhënat e formularit në session (pa INSERT në DB) ──────────
        user_email = current_user.email if current_user.is_authenticated else request.form.get("email", "")

        form_lang = (request.form.get("lang") or "").strip().lower()
        if form_lang not in SUPPORTED_LANGS:
            form_lang = get_lang()
        else:
            session["lang"] = form_lang

        session["pending_reservation"] = {
            "car_id":           car_id,
            "first_name":       first_name,
            "last_name":        last_name,
            "phone":            phone,
            "license_number":   license_id,
            "driver_age":       driver_age,
            "start_date":       str(start_date),
            "end_date":         str(end_date),
            "pickup_time":      pickup_time or "",
            "dropoff_time":     dropoff_time or "",
            "pickup_location":  pickup_location or "",
            "dropoff_location": dropoff_location or "",
            "email":            user_email,
            "lang":             form_lang,
            "services":         services_json_pending,
        }
        session.modified = True

        # Ruaj shërbimin e zgjedhur në session (cart)
        if selected_service_ids:
            session["services_cart"] = [int(sid) for sid in selected_service_ids]
        else:
            session["services_cart"] = []

        # Ruaj extras në session
        km_option       = request.form.get("km_option", "limited")
        extra_fee_lek   = int(float(request.form.get("extra_fee_usd", 0) or 0))
        delivery_svc    = request.form.get("delivery_service", "none")
        has_childseat   = bool(request.form.get("extra_childseat"))
        has_driver2     = bool(request.form.get("extra_driver2"))
        has_carwash     = bool(request.form.get("extra_carwash"))
        has_crossborder = bool(request.form.get("extra_crossborder"))
        # Lexo çmimin e lokacionit nga DB (jo nga forma — i sigurt)
        _locs = get_locations()
        _p_slug = _slug_from_location_name(pickup_location or "", _locs)
        _d_slug = _slug_from_location_name(dropoff_location or "", _locs)
        _pickup_fee  = float(_locs.get(_p_slug, {}).get("pickup_fee",  0))
        _dropoff_fee = float(_locs.get(_d_slug, {}).get("dropoff_fee", 0))
        location_fee = int(_pickup_fee + _dropoff_fee)

        # Lexo tarifat individuale direkt nga forma (janë saktë nga JS — në LEK)
        # Fallback te DB vetëm nëse forma nuk dërgoi vlerë fare (-1)
        # DB ruan EUR (p.sh. 25), kështu × 100 → LEK
        _form_pickup_fee  = float(request.form.get("pickup_fee_lek",  -1) or -1)
        _form_dropoff_fee = float(request.form.get("dropoff_fee_lek", -1) or -1)
        if _form_pickup_fee  < 0: _form_pickup_fee  = _pickup_fee  * 100
        if _form_dropoff_fee < 0: _form_dropoff_fee = _dropoff_fee * 100

        _extras_data = {
            "km_option":     km_option,
            "extra_fee_lek": extra_fee_lek,
            "delivery_svc":  delivery_svc,
            "location_fee":  _form_pickup_fee + _form_dropoff_fee,
            "pickup_fee":    _form_pickup_fee,
            "dropoff_fee":   _form_dropoff_fee,
            "childseat":     has_childseat,
            "driver2":       has_driver2,
            "carwash":       has_carwash,
            "crossborder":   has_crossborder,
        }
        session["extras_cart"] = _extras_data
        session.modified = True

        cursor.close()
        conn.close()

        return redirect(url_for("checkout"))

    cursor.close()
    conn.close()

    _pre_sd = request.args.get("start_date", "")
    _pre_ed = request.args.get("end_date",   "")
    if car:
        car["effective_price"] = get_effective_price(car, _pre_sd or None, _pre_ed or None)
        car["is_seasonal"]     = get_seasonal_rule(_pre_sd or None) is not None

    # Merr rregullin sezonal aktiv për JS
    _seasonal_rule = None
    try:
        _db2 = get_cars_db()
        _c2  = _db2.cursor(dictionary=True)
        _c2.execute("SELECT * FROM seasonal_rules WHERE is_active=1 LIMIT 1")
        _seasonal_rule = _c2.fetchone()
        _db2.close()
    except:
        pass

    # ── Të gjitha shërbimet extra nga DB (dinamike) ──
    extra_services = get_extra_services()

    return render_template(
        "reservation.html",
        car                  = car,
        locations            = get_locations(),
        booked_dates         = booked_dates,
        services             = services,
        extra_services       = extra_services,
        pre_start_date       = _pre_sd,
        pre_end_date         = _pre_ed,
        pre_pickup_time      = request.args.get("pickup_time",      ""),
        pre_dropoff_time     = request.args.get("dropoff_time",     ""),
        pre_pickup_location  = request.args.get("pickup_location",  ""),
        pre_dropoff_location = request.args.get("dropoff_location", ""),
        pre_driver_age       = request.args.get("driver_age",       "25"),
        seasonal_rule        = _seasonal_rule,
    )

# ─── CHECKOUT ────────────────────────────────────────────────────────────────


@app.route("/checkout")
def checkout():
    from datetime import date as _date, datetime as _datetime

    # ── Lexo të dhënat nga session ────────────────────────────────────────
    pend = session.get("pending_reservation")
    if not pend:
        flash("Sesioni skadoi. Ju lutem filloni rezervimin nga e para.", "error")
        return redirect(url_for("cars"))

    # ── Merr makinën nga DB ───────────────────────────────────────────────
    conn   = get_cars_db()
    cursor = conn.cursor(dictionary=True)
    cursor.execute("SELECT * FROM cars WHERE id = %s", (pend["car_id"],))
    car = cursor.fetchone()
    if not car:
        cursor.close(); conn.close()
        flash("Makina nuk u gjet!", "error")
        return redirect(url_for("cars"))

    # Ndërtoj një objekt "reservation" fiktiv nga session për template
    def _todate(s):
        if isinstance(s, str):
            return _datetime.strptime(s, "%Y-%m-%d").date()
        return s

    reservation = dict(pend)
    reservation["start_date"]    = _todate(pend["start_date"])
    reservation["end_date"]      = _todate(pend["end_date"])
    reservation["brand"]         = car["brand"]
    reservation["model"]         = car["model"]
    reservation["price_per_day"] = car["price_per_day"]
    reservation["seasonal_price"]= car.get("seasonal_price")
    reservation["photos"]        = car.get("photos")
    reservation["plate"]         = car.get("plate")
    reservation["id"]            = None  # nuk ka ID ende — nuk është në DB

    # ── Ditët ──────────────────────────────────────────────────────────────
    start = reservation["start_date"]
    end   = reservation["end_date"]
    pickup_t  = reservation.get("pickup_time")  or ""
    dropoff_t = reservation.get("dropoff_time") or ""
    days = calc_days_with_time(start, end, pickup_t, dropoff_t)

    base_price_eur = float(car.get("price_per_day") or 0)
    _seas_rule     = get_seasonal_rule(start)
    is_seasonal    = _seas_rule is not None

    if is_seasonal:
        _seas_price = car.get("seasonal_price")
        if _seas_price and float(_seas_price) > 0:
            _effective_eur = float(_seas_price)
        else:
            _multiplier    = float(_seas_rule.get("multiplier", 1.0))
            _effective_eur = round(base_price_eur * _multiplier, 2)
    else:
        _effective_eur = base_price_eur

    car_total_before_discount = _effective_eur * days

    # ── Zbritje për rezervime të gjata ────────────────────────────────────────
    if days >= 20:
        discount_rate = 0.20
    elif days >= 14:
        discount_rate = 0.15
    else:
        discount_rate = 0.0

    discount_amount = round(car_total_before_discount * discount_rate, 2)
    car_total       = car_total_before_discount - discount_amount

    base_price_lek     = round(base_price_eur * 100)
    seasonal_price_lek = round(_effective_eur * 100) if is_seasonal else None

    # ── Shërbimet nga session ─────────────────────────────────────────────
    raw_svcs = pend.get("services") or "[]"
    if isinstance(raw_svcs, str):
        try:   raw_svcs = json.loads(raw_svcs)
        except: raw_svcs = []

    services       = []
    services_total = 0.0
    service_ids    = [s.get("id") for s in raw_svcs if s.get("id")]

    if service_ids:
        fmt = ",".join(["%s"] * len(service_ids))
        cursor.execute(
            f"SELECT * FROM services WHERE id IN ({fmt})",
            tuple(service_ids)
        )
        db_svc_map = {s["id"]: s for s in cursor.fetchall()}

        for raw in raw_svcs:
            sid  = raw.get("id")
            live = db_svc_map.get(sid, {})
            name = live.get("name") or raw.get("name", "")
            price    = float(live.get("price") or raw.get("price") or 0)
            is_basic = name.lower() == "basic"
            s_days   = 1 if is_basic else days
            s_total  = price * s_days
            services_total += s_total
            services.append({
                "name":       name,
                "i18n_key":   service_i18n_key(name),
                "price":      price,
                "days":       s_days,
                "total":      s_total,
                "is_onetime": is_basic,
            })

    # ── Extras nga session ────────────────────────────────────────────────
    extras = session.get("extras_cart", {})

    km_option       = extras.get("km_option",   "limited")
    has_childseat   = extras.get("childseat",   False)
    has_driver2     = extras.get("driver2",     False)
    has_carwash     = extras.get("carwash",     False)
    has_crossborder = extras.get("crossborder", False)
    pickup_fee_indiv  = float(extras.get("pickup_fee",  -1))
    dropoff_fee_indiv = float(extras.get("dropoff_fee", -1))

    # Tarifat e lokacionit — fallback me re-lookup nëse mungojnë
    if pickup_fee_indiv < 0 or dropoff_fee_indiv < 0:
        _locs = get_locations()
        _ps   = _slug_from_location_name(str(reservation.get("pickup_location")  or ""), _locs)
        _ds   = _slug_from_location_name(str(reservation.get("dropoff_location") or ""), _locs)
        pickup_fee_indiv  = float(_locs.get(_ps, {}).get("pickup_fee",  0)) * 100
        dropoff_fee_indiv = float(_locs.get(_ds, {}).get("dropoff_fee", 0)) * 100

    location_fee = pickup_fee_indiv + dropoff_fee_indiv

    # Çmimet LIVE të opsioneve shtesë
    km_svc        = get_service_by_names(["Km Pa Limit",        "Unlimited Km"])
    drv2_svc      = get_service_by_names(["Shofer i Dytë",      "Second Driver"])
    child_svc     = get_service_by_names(["Sixholi i Fëmijëve", "Child Seat", "Karrige Fëmijësh"])
    carwash_svc   = get_service_by_names(["Larje Makine",        "Car Wash"])
    crossbord_svc = get_service_by_names(["Kalim Kufiri",        "Cross Border"])

    KM_PRICE     = float(km_svc["price"])        if km_svc        and km_svc.get("price")        else 5.5
    DRV2_PRICE   = float(drv2_svc["price"])      if drv2_svc      and drv2_svc.get("price")      else 44.0
    CHILD_PRICE  = float(child_svc["price"])     if child_svc     and child_svc.get("price")     else 5.0
    CW_PRICE     = float(carwash_svc["price"])   if carwash_svc   and carwash_svc.get("price")   else 10.0
    CB_PRICE     = float(crossbord_svc["price"]) if crossbord_svc and crossbord_svc.get("price") else 40.0

    extras_list = []
    extra_fee   = 0.0

    if km_option == "unlimited":
        km_fee = KM_PRICE * days
        extra_fee += km_fee
        km_name = km_svc["name"] if km_svc else "Km Pa Limit"
        extras_list.append({"name": km_name, "i18n_key": service_i18n_key(km_name),
                             "price": KM_PRICE, "days": days, "total": km_fee})
    if has_driver2:
        extra_fee += DRV2_PRICE
        d2_name = drv2_svc["name"] if drv2_svc else "Shofer i Dytë"
        extras_list.append({"name": d2_name, "i18n_key": service_i18n_key(d2_name),
                             "price": DRV2_PRICE, "days": 1, "total": DRV2_PRICE})
    if has_childseat:
        ch_fee  = CHILD_PRICE * days
        extra_fee += ch_fee
        ch_name = child_svc["name"] if child_svc else "Karrige Fëmijësh"
        extras_list.append({"name": ch_name, "i18n_key": service_i18n_key(ch_name),
                             "price": CHILD_PRICE, "days": days, "total": ch_fee})
    if has_carwash:
        _cw_actual = 0.0 if days >= 5 else CW_PRICE
        extra_fee += _cw_actual
        cw_name = carwash_svc["name"] if carwash_svc else "Larje Makine"
        extras_list.append({"name": cw_name, "i18n_key": service_i18n_key(cw_name),
                             "price": _cw_actual, "days": 1, "total": _cw_actual,
                             "is_free": days >= 5})
    if has_crossborder:
        extra_fee += CB_PRICE
        cb_name = crossbord_svc["name"] if crossbord_svc else "Kalim Kufiri"
        extras_list.append({"name": cb_name, "i18n_key": service_i18n_key(cb_name),
                             "price": CB_PRICE, "days": 1, "total": CB_PRICE})

    cursor.close()
    conn.close()

    # Depozitë 400€ nëse nuk ka sigurim
    insurance_deposit = 0.0
    if not service_ids:
        insurance_deposit = 400.0
        extras_list.append({"name": "Depozitë Sigurimi", "i18n_key": None,
                             "price": 400.0, "days": 1, "total": 400.0, "is_deposit": True})

    subtotal    = car_total + services_total + extra_fee + location_fee + insurance_deposit
    amount_due  = round(subtotal * 0.15, 2)

    # ── Konverto të gjitha EUR → LEK (×100) për template ──────────────────
    RATE = 100  # 1 EUR = 100 LEK (çmimet ruhen si EUR/100 në DB)
    car_total_lek         = round(car_total         * RATE, 0)
    discount_amount_lek   = round(discount_amount   * RATE, 0)
    discount_rate_pct     = int(discount_rate * 100)
    services_total_lek    = round(services_total    * RATE, 0)
    extra_fee_lek         = round(extra_fee         * RATE, 0)
    insurance_deposit_lek = round(insurance_deposit * RATE, 0)
    # location_fee është tashmë LEK (ruhet si LEK në extras_cart)
    location_fee_lek      = location_fee
    pickup_fee_lek        = pickup_fee_indiv
    dropoff_fee_lek       = dropoff_fee_indiv
    # Totali i saktë LEK = të gjitha zërat
    total_lek             = car_total_lek + services_total_lek + extra_fee_lek + location_fee_lek  # Pa insurance_deposit — paguhet gjatë marrjes
    # Depozita 15% llogaritet nga total_lek (jo nga subtotal EUR)
    amount_due_lek        = round(total_lek * 0.15, 0)

    # ── Ruaj total_lek në session (do INSERT kur klienti zgjedh pagesën) ──
    session["pending_total_lek"] = total_lek
    session.modified = True

    # Ekstra lista — shumëzo price dhe total me RATE
    for e in extras_list:
        if not e.get('is_deposit'):
            e['price'] = round(float(e['price']) * RATE, 0)
            e['total'] = round(float(e['total']) * RATE, 0)
        else:
            e['price'] = round(float(e['price']) * RATE, 0)
            e['total'] = round(float(e['total']) * RATE, 0)
    # Shërbime — shumëzo price dhe total me RATE
    for s in services:
        s['price'] = round(float(s['price']) * RATE, 0)
        s['total'] = round(float(s['total']) * RATE, 0)

    # Kursi info (për shfaqje EUR ekuivalenti)
    FIXED_RATE = 95.5  # 1 EUR = 95.5 LEK (kurs fiks për shfaqje)

    return render_template(
        "checkout.html",
        reservation       = reservation,
        days              = days,
        car_total         = car_total_lek,
        services          = services,
        services_total    = services_total_lek,
        extras_list       = extras_list,
        extras_total      = extra_fee_lek,  # Pa insurance_deposit — shfaqet veçmas
        location_total    = location_fee_lek,
        insurance_deposit = insurance_deposit_lek,
        subtotal          = total_lek,
        amount_due        = amount_due_lek,
        total_price       = total_lek,
        pickup_fee        = pickup_fee_lek,
        dropoff_fee       = dropoff_fee_lek,
        lang              = get_lang(),
        rate              = FIXED_RATE,
        subtotal_eur      = round(total_lek / FIXED_RATE, 2),
        amount_due_eur    = round(amount_due_lek / FIXED_RATE, 2),
        car_total_eur     = round(car_total_lek / FIXED_RATE, 2),
        discount_amount   = discount_amount_lek,
        discount_rate_pct = discount_rate_pct,
    )


@app.route("/pay-cash", methods=["POST"])
def pay_cash():
    """Klienti zgjedh pagesën në dorë — INSERT në DB dhe email admin."""
    from datetime import datetime as _dt3

    _is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or                request.content_type == 'application/json' or                request.headers.get('Accept','').startswith('application/json')

    pend = session.get("pending_reservation")
    if not pend:
        if _is_ajax:
            return jsonify({"ok": False, "error": "Sesioni skadoi"}), 400
        flash("Sesioni skadoi. Ju lutem filloni rezervimin nga e para.", "error")
        return redirect(url_for("cars"))

    def _todate(s):
        if isinstance(s, str): return _dt3.strptime(s, "%Y-%m-%d").date()
        return s

    start = _todate(pend["start_date"])
    end   = _todate(pend["end_date"])
    total_lek = float(session.get("pending_total_lek") or 0)

    conn   = get_cars_db()
    cursor = conn.cursor(dictionary=True)

    # Kontrollo konflikt
    cursor.execute("""
        SELECT id FROM reservations
        WHERE car_id = %s AND status IN ('paid','cash')
        AND NOT (end_date < %s OR start_date > %s)
    """, (pend["car_id"], start, end))
    if cursor.fetchone():
        cursor.close(); conn.close()
        flash("Kjo periudhë është e rezervuar! Ju lutem zgjidhni data të tjera.", "error")
        return redirect(url_for("cars"))

    cursor.execute("""
        INSERT INTO reservations
        (car_id, first_name, last_name, phone, license_number, start_date, end_date, status,
         pickup_time, dropoff_time, pickup_location, dropoff_location, email, lang, services,
         driver_age, extras, total_price, payment_type)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'cash',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'cash')
    """, (
        pend["car_id"], pend["first_name"], pend["last_name"], pend["phone"],
        pend["license_number"], start, end,
        pend.get("pickup_time") or "", pend.get("dropoff_time") or "",
        pend.get("pickup_location") or "", pend.get("dropoff_location") or "",
        pend.get("email") or "", pend.get("lang") or "sq",
        pend.get("services") or "[]", pend.get("driver_age") or "25",
        json.dumps(session.get("extras_cart") or {}), total_lek
    ))
    conn.commit()
    reservation_id = cursor.lastrowid

    cursor.execute("SELECT brand, model FROM cars WHERE id=%s", (pend["car_id"],))
    _car2 = cursor.fetchone() or {}

    res = dict(pend)
    res["id"]    = reservation_id
    res["brand"] = _car2.get("brand", "")
    res["model"] = _car2.get("model", "")

    # ── Merr të dhënat e plota për email ────────────────────────────────────
    import json as _jcash
    _cash_extras = session.get("extras_cart") or {}
    _cash_lang   = pend.get("lang") or "sq"
    if _cash_lang not in ("sq","en","it"): _cash_lang = "sq"

    _cash_svc_raw = pend.get("services") or "[]"
    try:    _cash_svc_list = _jcash.loads(_cash_svc_raw) if isinstance(_cash_svc_raw,str) else _cash_svc_raw
    except: _cash_svc_list = []

    _cash_days = calc_days_with_time(
        start,
        end,
        pend.get("pickup_time") or "",
        pend.get("dropoff_time") or "",
    )
    _cash_car_name  = f"{_car2.get('brand','')} {_car2.get('model','')}".strip()
    _cash_client    = f"{pend['first_name']} {pend['last_name']}"
    _cash_email     = pend.get("email","")
    _cash_phone     = pend.get("phone","—")
    _cash_license   = pend.get("license_number","—")
    _cash_age       = pend.get("driver_age","—")
    _cash_pickup_t  = pend.get("pickup_time") or "—"
    _cash_dropoff_t = pend.get("dropoff_time") or "—"
    _cash_pickup_l  = _loc_display(pend.get("pickup_location") or "", _cash_lang)
    _cash_dropoff_l = _loc_display(pend.get("dropoff_location") or "", _cash_lang)
    _cash_start     = start
    _cash_end       = end
    _cash_km_opt    = _cash_extras.get("km_option","limited")

    # Shërbime rows
    _cash_svc_rows = ""
    for _cs in _cash_svc_list:
        _csp  = float(_cs.get("price",0))*100
        _csd  = int(_cs.get("days",1))
        _csn  = _cs.get("name","")
        _cst  = float(_cs.get("total",0))*100
        _is_b = _csn.lower()=="basic"
        _det  = f"{_csp:.0f} LEK (fikse)" if _is_b else f"{_csp:.0f} LEK/ditë × {_csd} ditë = {_cst:.0f} LEK"
        _cash_svc_rows += f'<tr><td style="padding:6px 0;color:#888;width:55%;">• {_csn}</td><td style="color:#ffc107;">{_det}</td></tr>'
    if not _cash_svc_rows:
        # Admin e sheh si rresht informativ (nuk i shtohet totalit)
        _cash_svc_rows = '<tr><td colspan="2" style="color:#f59e0b;padding:8px 0;font-weight:600;">⚠️ Pa paketë sigurimi — kërkohet depozitë 40,000 LEK (≈400€) gjatë marrjes</td></tr>'

    # Extras rows + totals
    _km_svc_c   = get_service_by_names(["Km Pa Limit","Unlimited Km"])
    _d2_svc_c   = get_service_by_names(["Shofer i Dytë","Second Driver"])
    _ch_svc_c   = get_service_by_names(["Karrige Fëmijësh","Child Seat","Sixholi i Fëmijëve"])
    _cw_svc_c   = get_service_by_names(["Larje Makine","Car Wash"])
    _cb_svc_c   = get_service_by_names(["Kalim Kufiri","Cross Border"])
    _KM_C  = float(_km_svc_c["price"])*100 if _km_svc_c and _km_svc_c.get("price") else 550.0
    _D2_C  = float(_d2_svc_c["price"])*100 if _d2_svc_c and _d2_svc_c.get("price") else 4400.0
    _CH_C  = float(_ch_svc_c["price"])*100 if _ch_svc_c and _ch_svc_c.get("price") else 500.0
    _CW_C  = float(_cw_svc_c["price"])*100 if _cw_svc_c and _cw_svc_c.get("price") else 1000.0
    _CB_C  = float(_cb_svc_c["price"])*100 if _cb_svc_c and _cb_svc_c.get("price") else 4000.0
    _loc_fee_c = float(_cash_extras.get("location_fee",0))

    _cash_ext_rows = ""
    _cash_ext_tot  = 0.0
    if _cash_km_opt == "unlimited":
        _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;width:55%;">• Km Pa Limit</td><td style="color:#1a73e8;font-weight:600;">{_KM_C:.0f} LEK/ditë × {_cash_days} ditë = {_KM_C*_cash_days:.0f} LEK</td></tr>'
        _cash_ext_tot  += _KM_C * _cash_days
    if _cash_extras.get("driver2"):
        _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;">• Shofer i Dytë</td><td style="color:#1a73e8;font-weight:600;">{_D2_C:.0f} LEK (fikse)</td></tr>'
        _cash_ext_tot  += _D2_C
    if _cash_extras.get("childseat"):
        _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;">• Karrige Fëmijësh</td><td style="color:#e8b84b;">{_CH_C:.0f} LEK/ditë × {_cash_days} ditë = {_CH_C*_cash_days:.0f} LEK</td></tr>'
        _cash_ext_tot  += _CH_C * _cash_days
    if _cash_extras.get("carwash"):
        if _cash_days >= 5:
            _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;">• Larje Makine</td><td style="color:#16a34a;">Falas ✓ (5+ ditë)</td></tr>'
        else:
            _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;">• Larje Makine</td><td style="color:#e8b84b;">{_CW_C:.0f} LEK (fikse)</td></tr>'
            _cash_ext_tot  += _CW_C
    if _cash_extras.get("crossborder"):
        _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;">• Kalim Kufiri</td><td style="color:#e8b84b;">{_CB_C:.0f} LEK (fikse)</td></tr>'
        _cash_ext_tot  += _CB_C
    if _loc_fee_c > 0:
        _lk = _cash_extras.get("delivery_svc","")
        _ll = "Dorëzim në Hotel" if _lk=="hotel" else "Dorëzim në Aeroport" if _lk=="airport" else "Dorëzim"
        _cash_ext_rows += f'<tr><td style="padding:6px 0;color:#888;">• {_ll}</td><td style="color:#1a73e8;font-weight:600;">{_loc_fee_c:.0f} LEK</td></tr>'
        _cash_ext_tot  += _loc_fee_c
    if not _cash_ext_rows:
        _cash_ext_rows = '<tr><td colspan="2" style="color:#555;padding:6px 0;">—</td></tr>'

    # ── EMAIL ADMIN — CASH ────────────────────────────────────────────────────
    try:
        _adm_cash_rows = (
            _erow("Emri",            _cash_client,  "#1a1a2e") +
            _erow("Telefon",         _cash_phone) +
            _erow("Email",           _cash_email) +
            _erow("Nr. Patentë",     _cash_license) +
            _erow("Mosha",           f"{_cash_age} vjeç") +
            _erow("Makina",          _cash_car_name, "#1a73e8") +
            _erow("Data Marrjes",    f"{_cash_start}" + (f"  —  {_cash_pickup_t}" if _cash_pickup_t!="—" else ""), "#1a73e8") +
            _erow({"sq":"Vendi Marrjes","en":"Pickup Location","it":"Luogo ritiro"}.get(_cash_lang,"Vendi Marrjes"), _cash_pickup_l) +
            _erow("Data Dorëzimit",  f"{_cash_end}" + (f"  —  {_cash_dropoff_t}" if _cash_dropoff_t!="—" else ""), "#1a73e8") +
            _erow({"sq":"Vendi Dorëzimit","en":"Drop-off Location","it":"Luogo restituzione"}.get(_cash_lang,"Vendi Dorëzimit"), _cash_dropoff_l) +
            _erow("Ditë",            str(_cash_days)) +
            _erow("Km Opsioni",      "Km Pa Limit ✓" if _cash_km_opt=="unlimited" else "150 km/ditë")
        )
        _pay_cash_rows = (
            _erow("Lloji Pagesës",   "💵 CASH — Paguhet gjatë marrjes", "#d97706") +
            _erow("Total Shërbime",  f"{sum(float(s.get('total',0))*100 for s in _cash_svc_list):.0f} LEK") +
            _erow("Total Opsione",   f"{_cash_ext_tot:.0f} LEK") +
            _erow("TOTALI",          f"{total_lek:.0f} LEK", "#d97706")
        )
        _link_cash = f'''<a href="http://ekorentauto.com/admin/reservation/{reservation_id}" style="display:inline-block;margin-top:16px;padding:11px 24px;background:#d97706;color:#fff;border-radius:8px;font-size:11px;font-weight:700;font-family:'Courier New',monospace;letter-spacing:1px;text-transform:uppercase;text-decoration:none;">Shiko Admin Panel →</a>'''
        cash_admin_html = _email_wrap(
            f"REZERVIM #{reservation_id} — CASH",
            _cash_client,
            f"{_cash_car_name} · {_cash_start} → {_cash_end}",
            _esec("$ TË DHËNAT & REZERVIMI", _adm_cash_rows, "#d97706") +
            _esec("$ SIGURIMI / SHËRBIME",   f'<table style="width:100%;border-collapse:collapse;font-size:14px;">{_cash_svc_rows}</table>', "#ffc107") +
            _esec("$ OPSIONE SHTESË",        f'<table style="width:100%;border-collapse:collapse;font-size:14px;">{_cash_ext_rows}</table>', "#d97706") +
            _esec("$ PAGESA",                _pay_cash_rows, "#d97706") +
            _link_cash,
            "© 2026 Rental 13 — Admin Panel",
            accent="#d97706"
        )
        msg_adm = Message(
            sender=os.getenv("GMAIL_USER"),
            subject=f"💵 Cash #{reservation_id} — {_cash_client} — {_cash_car_name}",
            recipients=[ADMIN_EMAIL],
            html=cash_admin_html
        )
        mail.send(msg_adm)
    except Exception as e:
        import traceback; print(f"Cash admin email error: {e}"); traceback.print_exc()

    # ── EMAIL USER — CASH ─────────────────────────────────────────────────────
    if _cash_email:
        try:
            _n_c = {
                "sq": {"km":"Km Pa Limit","drv2":"Shofer i Dytë","child":"Karrige Fëmijësh","carwash":"Larje Makine","crossborder":"Kalim Kufiri","hotel":"Dorëzim në Hotel","airport":"Dorëzim në Aeroport","delivery":"Dorëzim"},
                "en": {"km":"Unlimited Km","drv2":"Second Driver","child":"Child Seat","carwash":"Car Wash","crossborder":"Cross Border","hotel":"Hotel Delivery","airport":"Airport Delivery","delivery":"Delivery"},
                "it": {"km":"Km Illimitati","drv2":"Secondo Guidatore","child":"Seggiolino Bambino","carwash":"Lavaggio Auto","crossborder":"Passaggio Confine","hotel":"Consegna Hotel","airport":"Consegna Aeroporto","delivery":"Consegna"},
            }.get(_cash_lang,{})
            _pdl = {"sq":"ditë","en":"day","it":"giorno"}.get(_cash_lang,"ditë")
            _fxl = {"sq":"fikse","en":"fixed","it":"fisso"}.get(_cash_lang,"fikse")

            _user_ext_rows_c = ""
            if _cash_km_opt == "unlimited":
                _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;width:55%;">• {_n_c.get("km","Km Pa Limit")}</td><td style="color:#1a73e8;font-weight:600;">{_KM_C:.0f} LEK/{_pdl} × {_cash_days} {_pdl} = {_KM_C*_cash_days:.0f} LEK</td></tr>'
            if _cash_extras.get("driver2"):
                _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;">• {_n_c.get("drv2","Shofer i Dytë")}</td><td style="color:#1a73e8;font-weight:600;">{_D2_C:.0f} LEK ({_fxl})</td></tr>'
            if _cash_extras.get("childseat"):
                _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;">• {_n_c.get("child","Karrige Fëmijësh")}</td><td style="color:#e8b84b;">{_CH_C:.0f} LEK/{_pdl} × {_cash_days} {_pdl} = {_CH_C*_cash_days:.0f} LEK</td></tr>'
            if _cash_extras.get("carwash"):
                if _cash_days >= 5:
                    _fr_c = {"sq":"Falas","en":"Free","it":"Gratuito"}.get(_cash_lang,"Falas")
                    _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;">• {_n_c.get("carwash","Larje Makine")}</td><td style="color:#16a34a;font-weight:600;">{_fr_c} ✓ (5+ {_pdl})</td></tr>'
                else:
                    _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;">• {_n_c.get("carwash","Larje Makine")}</td><td style="color:#1a73e8;font-weight:600;">{_CW_C:.0f} LEK ({_fxl})</td></tr>'
            if _cash_extras.get("crossborder"):
                _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;">• {_n_c.get("crossborder","Kalim Kufiri")}</td><td style="color:#1a73e8;font-weight:600;">{_CB_C:.0f} LEK ({_fxl})</td></tr>'
            if _loc_fee_c > 0:
                _lkc = _cash_extras.get("delivery_svc","")
                _llc = _n_c.get("hotel") if _lkc=="hotel" else _n_c.get("airport") if _lkc=="airport" else _n_c.get("delivery","Dorëzim")
                _user_ext_rows_c += f'<tr><td style="padding:6px 0;color:#888;">• {_llc}</td><td style="color:#1a73e8;font-weight:600;">{_loc_fee_c:.0f} LEK</td></tr>'
            if not _user_ext_rows_c:
                _user_ext_rows_c = '<tr><td colspan="2" style="color:#555;padding:6px 0;">—</td></tr>'

            if _cash_lang == "it":
                _lc = {"subject":f"✅ Prenotazione confermata — {_cash_car_name} ({_cash_start} → {_cash_end})","greeting":f"Ciao <strong>{_cash_client}</strong>,","intro":"La tua prenotazione è confermata. Pagherai in contanti al momento del ritiro.","car":"🚗 AUTO","pickup":"Ritiro","pickup_loc":"Luogo ritiro","dropoff":"Restituzione","dropoff_loc":"Luogo restituzione","days_lbl":"Giorni","ppd":"Prezzo/giorno","ins":"🛡️ SERVIZI","extras":"⚙️ OPZIONI","pay":"💳 PAGAMENTO","pay_type":"Tipo","pay_lbl":"Contanti al ritiro","car_tot":"Totale auto","svc_tot":"Totale servizi","ext_tot":"Totale extra","total":"TOTALE","footer":f"© 2026 Rental 13 · Grazie!"}
            elif _cash_lang == "en":
                _lc = {"subject":f"✅ Booking confirmed — {_cash_car_name} ({_cash_start} → {_cash_end})","greeting":f"Hi <strong>{_cash_client}</strong>,","intro":"Your booking is confirmed. You will pay cash upon pickup.","car":"🚗 CAR","pickup":"Pickup","pickup_loc":"Pickup location","dropoff":"Drop-off","dropoff_loc":"Drop-off location","days_lbl":"Days","ppd":"Price/day","ins":"🛡️ SERVICES","extras":"⚙️ EXTRAS","pay":"💳 PAYMENT","pay_type":"Type","pay_lbl":"Cash at pickup","car_tot":"Car total","svc_tot":"Services total","ext_tot":"Extras total","total":"TOTAL","footer":f"© 2026 Rental 13 · Thank you!"}
            else:
                _lc = {"subject":f"✅ Rezervimi Konfirmuar — {_cash_car_name} ({_cash_start} → {_cash_end})","greeting":f"Përshëndetje <strong>{_cash_client}</strong>,","intro":"Rezervimi juaj u konfirmua. Do të paguani cash gjatë marrjes së makinës.","car":"🚗 MAKINA","pickup":"Data Marrjes","pickup_loc":"Vendi Marrjes","dropoff":"Data Dorëzimit","dropoff_loc":"Vendi Dorëzimit","days_lbl":"Ditë","ppd":"Çmimi/ditë","ins":"🛡️ SIGURIMI / SHËRBIME","extras":"⚙️ OPSIONE SHTESË","pay":"💳 PAGESA","pay_type":"Lloji","pay_lbl":"💵 Cash gjatë marrjes","car_tot":"Total Makina","svc_tot":"Total Shërbime","ext_tot":"Total Opsione","total":"TOTALI","footer":f"© 2026 Rental 13 · Faleminderit!"}

            _ppd_c = int(float(pend.get("price_per_day",0))*100) if pend.get("price_per_day") else 0

            _pul = _loc_display(pend.get("pickup_location") or "", _cash_lang)
            _drl = _loc_display(pend.get("dropoff_location") or "", _cash_lang)
            _car_rows_c = (
                _erow(_lc["car"],         f"<strong>{_cash_car_name}</strong>", "#1a73e8") +
                _erow(_lc["pickup"],      f"{_cash_start}" + (f" — {_cash_pickup_t}" if _cash_pickup_t!="—" else ""), "#1a73e8") +
                _erow(_lc["pickup_loc"],  _pul) +
                _erow(_lc["dropoff"],     f"{_cash_end}" + (f" — {_cash_dropoff_t}" if _cash_dropoff_t!="—" else ""), "#1a73e8") +
                _erow(_lc["dropoff_loc"], _drl) +
                _erow(_lc["days_lbl"],    str(_cash_days)) +
                (_erow(_lc["ppd"],        f"{_ppd_c:,} LEK") if _ppd_c else "")
            )
            def _mk_svc_row_c(s):
                _n = s.get("name","")
                _p = float(s.get("price",0))*100
                _d = int(s.get("days",1))
                _t = float(s.get("total",0))*100
                _det = f"{_p:.0f} LEK (fikse)" if _n.lower()=="basic" else f"{_p:.0f} LEK/ditë × {_d} ditë = {_t:.0f} LEK"
                return f'<tr><td style="padding:6px 0;color:#888;width:55%;">• {_n}</td><td style="color:#ffc107;">{_det}</td></tr>'
            if _cash_svc_list:
                _svc_rows_c  = ''.join([_mk_svc_row_c(s) for s in _cash_svc_list])
                _svc_tot_c   = sum(float(s.get('total',0))*100 for s in _cash_svc_list)
                _dep_notice_c = ''
            else:
                # Pa shërbim → lajmërim depozite (jo rresht faturë)
                _svc_rows_c  = '<tr><td colspan="2" style="color:#555;padding:6px 0;font-style:italic;">' + {"sq":"Asnjë paketë sigurimi","en":"No insurance package","it":"Nessun pacchetto assicurativo"}.get(_cash_lang,"—") + '</td></tr>'
                _svc_tot_c   = 0.0
                _dep_notice_c = (
                    '<div style="margin:16px 0;padding:14px 16px;background:#fffbeb;border:1px solid #fde68a;border-radius:10px;border-left:4px solid #f59e0b;">'
                    '<div style="font-size:13px;font-weight:700;color:#92400e;margin-bottom:6px;">⚠️ ' + {"sq":"Depozitë Sigurimi e Kërkuar","en":"Security Deposit Required","it":"Deposito Cauzione Richiesto"}.get(_cash_lang,"Depozitë Sigurimi") + '</div>'
                    '<div style="font-size:12px;color:#78350f;line-height:1.7;">' + {"sq":"Meqë nuk keni zgjedhur një paketë sigurimi, do të kërkohet një <strong>depozitë sigurimi prej 40,000 LEK (≈400€)</strong> gjatë marrjes. Kjo shumë kthehet plotësisht pas dorëzimit të makinës në gjendje të mirë.","en":"Since no insurance package was selected, a <strong>security deposit of 40,000 LEK (≈€400)</strong> will be required at vehicle pickup. This amount is fully refunded upon return in good condition.","it":"Poiché non è stato selezionato alcun pacchetto assicurativo, sarà richiesto un <strong>deposito cauzione di 40.000 LEK (≈€400)</strong> al momento del ritiro. L'importo viene rimborsato integralmente alla restituzione."}.get(_cash_lang,"") + '</div>'
                    '</div>'
                )
            _pay_rows_c = (
                _erow(_lc["pay_type"],  _lc["pay_lbl"], "#d97706") +
                _erow(_lc["svc_tot"],   f"{_svc_tot_c:.0f} LEK") +
                (_erow(_lc["ext_tot"],  f"{_cash_ext_tot:.0f} LEK") if _cash_ext_tot > 0 else "") +
                _erow(_lc["total"],     f"{total_lek:.0f} LEK", "#d97706")
            )
            _contact_c = (
                '<table width="100%" cellpadding="0" cellspacing="0" style="margin-top:8px;background:#f4f7fb;border:1px solid #dde3ef;border-radius:10px;overflow:hidden;">'
                '<tr><td style="padding:16px 20px;font-size:12px;color:#5a6070;font-family:courier new,monospace;line-height:2;">'
                '📞 <strong style="color:#1a1a2e;">+355 69 978 8808</strong><br>📍 Plazh, Durrës, Shqipëri<br>✉️ rental.13durres@gmail.com'
                '</td></tr></table>'
            )
            _body_c = (
                f'<p style="margin:0 0 22px;font-size:14px;color:#5a6070;line-height:1.7;font-family:courier new,monospace;">{_lc["greeting"]}<br>{_lc["intro"]}</p>' +
                _esec(_lc["car"],    _car_rows_c) +
                _esec(_lc["ins"],    f'<table style="width:100%;border-collapse:collapse;font-size:14px;">{_svc_rows_c}</table>') +
                _dep_notice_c +
                _esec(_lc["extras"], f'<table style="width:100%;border-collapse:collapse;font-size:14px;">{_user_ext_rows_c}</table>') +
                _esec(_lc["pay"],    _pay_rows_c, "#d97706") +
                _contact_c
            )
            user_cash_html = _email_wrap(
                f"REZERVIM #{reservation_id}",
                "Rental 13",
                f"{_cash_car_name} · {_cash_start} → {_cash_end}",
                _body_c,
                _lc["footer"],
                accent="#1a73e8"
            )
            msg_usr = Message(
                sender=os.getenv("GMAIL_USER"),
                subject=_lc["subject"],
                recipients=[_cash_email],
                html=user_cash_html
            )
            mail.send(msg_usr)
        except Exception as e:
            import traceback; print(f"Cash user email error: {e}"); traceback.print_exc()

    cursor.close()
    conn.close()
    session.pop("pending_reservation", None)
    session.pop("pending_total_lek", None)
    session.pop("extras_cart", None)
    session.pop("services_cart", None)
    if _is_ajax:
        return jsonify({"ok": True, "reservation_id": reservation_id})
    return render_template("cash_pending.html", reservation=res)


@app.route("/payment-success-cash")
def payment_success_cash():
    """Faqja success pas pagesës cash."""
    return render_template("success_cash.html")


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        username = request.form["username"]
        password = request.form["password"]

        admin_user = os.getenv("ADMIN_USERNAME", "admin")
        admin_pass = os.getenv("ADMIN_PASSWORD")

        if username == admin_user and password == admin_pass:
            session["admin_logged_in"] = True
            return redirect("/admin/dashboard")
        else:
            return render_template("admin_login.html", error="Login i pasaktë")

    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_logged_in", None)
    return redirect("/admin/login")


@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    from datetime import date as _date
    import json as _json
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        today = _date.today().strftime("%Y-%m-%d")

        # Total revenue (15% e të ardhurave)
        cursor.execute("SELECT COALESCE(SUM(total_price), 0) AS total FROM reservations WHERE status IN ('paid','cash')")
        total_revenue = float(cursor.fetchone()["total"]) * 0.15

        # Total rezervime
        cursor.execute("SELECT COUNT(*) AS cnt FROM reservations WHERE status IN ('paid','cash')")
        total_reservations = cursor.fetchone()["cnt"]

        # Pagesa të kryera
        cursor.execute("SELECT COUNT(*) AS cnt FROM reservations WHERE status IN ('paid','cash')")
        paid_reservations = cursor.fetchone()["cnt"]

        # Total makina
        cursor.execute("SELECT COUNT(*) AS cnt FROM cars")
        total_cars = cursor.fetchone()["cnt"]

        # Pending nuk shfaqet më — vetëm paid/cash
        pending_res = 0

        # Rezervimet e fundit
        cursor.execute("""
            SELECT r.id, r.first_name, r.last_name, r.start_date, r.end_date,
                   r.total_price, r.status, c.brand, c.model
            FROM reservations r
            JOIN cars c ON r.car_id = c.id
            ORDER BY r.id DESC
            LIMIT 8
        """)
        recent_reservations = cursor.fetchall()

    finally:
        db.close()

    return render_template("admin_dashboard.html",
        total_revenue=total_revenue,
        total_reservations=total_reservations,
        paid_reservations=paid_reservations,
        total_cars=total_cars,
        recent_reservations=recent_reservations,
        pending_res=pending_res,
        rate=100,
    )


@app.route("/admin/users")
@admin_required
def admin_users():
    db_users = get_users_db()
    db_cars  = get_cars_db()
    try:
        cursor_u = db_users.cursor(dictionary=True)
        cursor_u.execute("SELECT id, username, email FROM users ORDER BY id DESC")
        users = cursor_u.fetchall()

        # Merr të gjitha rezervimet me detaje makine për çdo user (sipas email)
        cursor_c = db_cars.cursor(dictionary=True)
        cursor_c.execute("""
            SELECT
                r.id, r.email, r.phone, r.license_number,
                r.start_date, r.end_date,
                r.pickup_time, r.dropoff_time,
                r.pickup_location, r.dropoff_location,
                r.status, r.total_price, r.payment_type, r.services,
                c.brand, c.model, c.id AS car_id
            FROM reservations r
            JOIN cars c ON r.car_id = c.id
            ORDER BY r.id DESC
        """)
        all_reservations = cursor_c.fetchall()

    finally:
        db_users.close()
        db_cars.close()

    # Grupo rezervimet sipas email
    from collections import defaultdict
    res_by_email = defaultdict(list)
    for r in all_reservations:
        res_by_email[r["email"]].append(r)

    for u in users:
        u["reservations"] = res_by_email.get(u["email"], [])
        paid = [r for r in u["reservations"] if r.get("status") == "paid"]
        u["total_res"] = len(u["reservations"])
        u["paid_res"]  = len(paid)
        u["spent"]     = sum(float(r["total_price"] or 0) for r in paid)

    return render_template("admin_users.html",
        users=users,
        total_users=len(users)
    )


@app.route("/admin/users/delete/<int:user_id>", methods=["POST"])
@admin_required
def admin_delete_user(user_id):
    db = get_users_db()
    try:
        cursor = db.cursor()
        cursor.execute("DELETE FROM users WHERE id = %s", (user_id,))
        db.commit()
    finally:
        db.close()
    flash("Përdoruesi u fshi!", "success")
    return redirect(url_for("admin_users"))


def _auto_expire_reservations(cursor, db):
    """
    Fshi automatikisht rezervimet e skaduara (paid/cash) me end_date <= sot
    dhe kthe makinën si 'available' nëse nuk ka rezervime tjera aktive.
    Thirret në çdo route admin+superadmin dhe nga background thread çdo orë.
    """
    from datetime import date as _date
    today = _date.today().strftime("%Y-%m-%d")

    # Gjej të gjitha rezervimet e skaduara (paid + cash)
    cursor.execute("""
        SELECT id, car_id FROM reservations
        WHERE status IN ('paid', 'cash')
        AND end_date < %s
    """, (today,))
    expired = cursor.fetchall()

    for res in expired:
        res_id = res["id"]
        car_id = res["car_id"]

        # Fshi rezervimin
        cursor.execute("DELETE FROM reservations WHERE id = %s", (res_id,))

        # Kthe makinën available nëse nuk ka rezervime tjera aktive
        cursor.execute("""
            SELECT COUNT(*) AS cnt FROM reservations
            WHERE car_id = %s
            AND status IN ('paid', 'cash')
            AND end_date >= %s
        """, (car_id, today))
        aktive = cursor.fetchone()["cnt"]

        if aktive == 0:
            cursor.execute(
                "UPDATE cars SET status = 'available' WHERE id = %s", (car_id,)
            )

    if expired:
        db.commit()


def _background_auto_expire():
    """Background thread — ekzekuton auto-expire çdo orë automatikisht."""
    import time
    time.sleep(30)  # Prit që app të nisë
    while True:
        try:
            db = get_cars_db()
            cur = db.cursor(dictionary=True)
            _auto_expire_reservations(cur, db)
            cur.close()
            db.close()
        except Exception as e:
            print(f"[auto-expire] error: {e}")
        time.sleep(3600)  # çdo orë


# Fillo background thread për auto-expire çdo orë
_expire_thread = threading.Thread(target=_background_auto_expire, daemon=True)
_expire_thread.start()


@app.route("/admin/reservations")
@admin_required
def admin_reservations():

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)

        # Siguro kolonat
        for _c, _t in [("extras","JSON"), ("driver_age","INT"), ("notes","TEXT")]:
            try:
                cursor.execute(f"ALTER TABLE reservations ADD COLUMN {_c} {_t}")
                db.commit()
            except Exception:
                pass

        # ── AUTO-EXPIRE: fshi rezervimet e skaduara dhe kthe makinat si të lira ──
        _auto_expire_reservations(cursor, db)

        query = """
            SELECT 
                r.id,
                r.first_name,
                r.last_name,
                r.email,
                r.phone,
                r.license_number,
                r.driver_age,
                r.start_date,
                r.end_date,
                r.total_price,
                r.payment_type,
                r.pickup_time,
                r.dropoff_time,
                r.pickup_location,
                r.dropoff_location,
                r.services,
                r.extras,
                r.notes,
                r.status,
                r.photo AS customer_photo,
                c.brand,
                c.model,
                c.photos,
                c.plate
            FROM reservations r
            JOIN cars c ON r.car_id = c.id
            WHERE r.status IN ('paid','cash','confirmed')
            ORDER BY r.id DESC
        """

        cursor.execute(query)
        reservations = cursor.fetchall()

    finally:
        db.close()

    import json as _jr

    # Emrat e shërbimeve që janë opsione shtesë (jo sigurim)
    EXTRA_NAMES = {
        "km pa limit","unlimited km",
        "shofer i dytë","second driver",
        "sixholi i fëmijëve","child seat","karrige fëmijësh",
        "larje makine","car wash",
        "kalim kufiri","cross border",
    }

    for r in reservations:
        # Parse services
        raw = r.get("services")
        r["services_parsed"] = []
        if raw and raw not in ("[]","null","",None):
            try:
                parsed = _jr.loads(raw)
                # Filtro vetëm shërbimet e sigurimit
                r["services_parsed"] = [s for s in parsed
                    if s.get("name","").lower() not in EXTRA_NAMES]
            except Exception:
                pass

        # Parse extras nga kolona extras
        raw_ext = r.get("extras")
        ep = {}
        if raw_ext and raw_ext not in ("null","",None):
            try:
                ep = _jr.loads(raw_ext) if isinstance(raw_ext, str) else (raw_ext or {})
            except Exception:
                pass

        # Fallback: nëse extras kolona është bosh, nxirr nga services JSON
        if not ep and raw and raw not in ("[]","null","",None):
            try:
                all_svcs = _jr.loads(raw)
                for s in all_svcs:
                    nm = s.get("name","").lower()
                    if "km pa limit" in nm or "unlimited km" in nm:
                        ep["km_option"] = "unlimited"
                    elif "shofer" in nm or "second driver" in nm:
                        ep["driver2"] = True
                    elif "karrige" in nm or "sixholi" in nm or "child seat" in nm:
                        ep["childseat"] = True
                    elif "larje" in nm or "car wash" in nm:
                        ep["carwash"] = True
                    elif "kalim" in nm or "cross border" in nm:
                        ep["crossborder"] = True
            except Exception:
                pass

        r["extras_parsed"] = ep
        pt = r.get("payment_type","")
        r["payment_label"] = {"deposit":"Depozitë 15%","full":"E Plotë","cash":"Cash"}.get(pt, pt or "—")
        # Kontrollo nëse rezervimi bie brenda sezonit
        r["is_seasonal"] = get_seasonal_rule(r.get("start_date")) is not None

    return render_template("admin_reservations.html", reservations=reservations, rate=100)


@app.route("/admin/reservations/poll")
@admin_required
def admin_reservations_poll():
    """
    Kthen max reservation id që të bëjmë refresh vetëm kur ka rezervim të ri.
    """
    db = get_cars_db()
    try:
        cursor = db.cursor()
        cursor.execute("SELECT COALESCE(MAX(id), 0) FROM reservations")
        (max_id,) = cursor.fetchone()
    finally:
        db.close()
    return jsonify({"max_id": int(max_id or 0)})

@app.route("/admin/reservation/<int:reservation_id>")
@admin_required
def admin_reservation_detail(reservation_id):
    import json as _json

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        for _cn, _ct in [("extras","JSON"), ("driver_age","INT")]:
            try:
                cursor.execute(f"ALTER TABLE reservations ADD COLUMN {_cn} {_ct}")
                db.commit()
            except Exception:
                pass
        cursor.execute("""
            SELECT r.*, c.brand, c.model, c.photos, c.price_per_day
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.id = %s
        """, (reservation_id,))
        reservation = cursor.fetchone()
    finally:
        db.close()

    if not reservation:
        return redirect(url_for("admin_reservations"))

    EXTRA_NAMES = {
        "km pa limit","unlimited km","shofer i dytë","second driver",
        "sixholi i fëmijëve","child seat","karrige fëmijësh",
        "larje makine","car wash","kalim kufiri","cross border",
    }

    # Parse services — vetëm sigurim
    raw = reservation.get("services")
    reservation["services_parsed"] = []
    if raw and raw not in ("[]","null","",None):
        try:
            reservation["services_parsed"] = [
                s for s in _json.loads(raw)
                if s.get("name","").lower() not in EXTRA_NAMES
            ]
        except Exception:
            pass

    # Parse extras
    raw_ext = reservation.get("extras")
    extras_parsed = {}
    if raw_ext and raw_ext not in ("null","",None):
        try:
            extras_parsed = _json.loads(raw_ext) if isinstance(raw_ext, str) else (raw_ext or {})
        except Exception:
            pass

    # Fallback nga services JSON nëse extras kolona është bosh
    if not extras_parsed and raw and raw not in ("[]","null","",None):
        try:
            for s in _json.loads(raw):
                nm = s.get("name","").lower()
                if "km pa limit" in nm or "unlimited km" in nm:
                    extras_parsed["km_option"] = "unlimited"
                elif "shofer" in nm or "second driver" in nm:
                    extras_parsed["driver2"] = True
                elif "karrige" in nm or "sixholi" in nm or "child seat" in nm:
                    extras_parsed["childseat"] = True
                elif "larje" in nm or "car wash" in nm:
                    extras_parsed["carwash"] = True
                elif "kalim" in nm or "cross border" in nm:
                    extras_parsed["crossborder"] = True
        except Exception:
            pass

    # Ditët
    from datetime import date as _date
    start = reservation["start_date"]
    end   = reservation["end_date"]
    if hasattr(start,"date"): start = start.date()
    if hasattr(end,  "date"): end   = end.date()
    days      = max((end - start).days, 1)
    car_total = get_effective_price(reservation) * days * 100
    svc_total = sum(float(s.get("total",0)) for s in reservation["services_parsed"]) * 100

    # Extras display
    km_svc_a      = get_service_by_names(["Km Pa Limit","Unlimited Km"])
    drv2_svc_a    = get_service_by_names(["Shofer i Dytë","Second Driver"])
    child_svc_a   = get_service_by_names(["Sixholi i Fëmijëve","Child Seat","Karrige Fëmijësh"])
    carwash_svc_a = get_service_by_names(["Larje Makine","Car Wash"])
    crossb_svc_a  = get_service_by_names(["Kalim Kufiri","Cross Border"])

    KM_P  = float(km_svc_a["price"])      * 100 if km_svc_a      and km_svc_a.get("price")      else 550.0
    D2_P  = float(drv2_svc_a["price"])    * 100 if drv2_svc_a    and drv2_svc_a.get("price")    else 4400.0
    CH_P  = float(child_svc_a["price"])   * 100 if child_svc_a   and child_svc_a.get("price")   else 500.0
    CW_P  = float(carwash_svc_a["price"]) * 100 if carwash_svc_a and carwash_svc_a.get("price") else 1000.0
    CB_P  = float(crossb_svc_a["price"])  * 100 if crossb_svc_a  and crossb_svc_a.get("price")  else 4000.0

    extras_display = []
    if extras_parsed.get("km_option") == "unlimited":
        extras_display.append({"name":"Km Pa Limit",      "price":KM_P, "days":days,"total":KM_P*days, "per_day":True})
    if extras_parsed.get("driver2"):
        extras_display.append({"name":"Shofer i Dytë",    "price":D2_P, "days":1,  "total":D2_P,       "per_day":False})
    if extras_parsed.get("childseat"):
        extras_display.append({"name":"Karrige Fëmijësh", "price":CH_P, "days":days,"total":CH_P*days, "per_day":True})
    if extras_parsed.get("carwash"):
        extras_display.append({"name":"Larje Makine",     "price":CW_P, "days":1,  "total":CW_P,       "per_day":False})
    if extras_parsed.get("crossborder"):
        extras_display.append({"name":"Kalim Kufiri",     "price":CB_P, "days":1,  "total":CB_P,       "per_day":False})

    loc_fee   = float(extras_parsed.get("location_fee", 0))
    ext_total = sum(e["total"] for e in extras_display)
    if reservation.get("total_price"):
        try:
            grand_total = float(reservation["total_price"])
            if 0 < grand_total < 1000:
                grand_total *= 100
        except Exception:
            grand_total = car_total + svc_total + ext_total + loc_fee
    else:
        grand_total = car_total + svc_total + ext_total + loc_fee

    pt = reservation.get("payment_type") or ""

    # Kalkulo shumat e paguar dhe të mbetura
    if pt == "deposit":
        paid_amount = round(grand_total * 0.15)
        remaining   = round(grand_total * 0.85)
    elif pt in ("full", "cash"):
        paid_amount = grand_total
        remaining   = 0
    else:
        paid_amount = 0
        remaining   = grand_total

    return render_template(
        "admin_reservation_detail.html",
        r=reservation,
        days=days,
        car_total=car_total,
        svc_total=svc_total,
        extras_display=extras_display,
        extras_parsed=extras_parsed,
        ext_total=ext_total,
        loc_fee=loc_fee,
        grand_total=grand_total,
        payment_type=pt,
        payment_label={"deposit":"Depozitë 15%","full":"E Plotë","cash":"Cash"}.get(pt, pt or "—"),
        paid_amount=paid_amount,
        remaining=remaining,
        rate=100,
    )

@app.route("/admin/reservation/<int:reservation_id>/contract")
@admin_required
def admin_contract_view(reservation_id):
    import json as _json

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        # Shto kolonat e kontratës nëse nuk ekzistojnë
        for col in [("contract_photo_1", "VARCHAR(255)"), ("contract_photo_2", "VARCHAR(255)"),
                    ("km_out", "VARCHAR(50)"), ("km_in", "VARCHAR(50)"),
                    ("plate", "VARCHAR(30)"), ("deposit_amount", "VARCHAR(50)")]:
            try:
                cursor.execute(f"ALTER TABLE reservations ADD COLUMN {col[0]} {col[1]} DEFAULT NULL")
                db.commit()
            except Exception:
                pass
        cursor.execute("""
            SELECT r.*, c.brand, c.model, c.photos, c.price_per_day
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.id = %s
        """, (reservation_id,))
        reservation = cursor.fetchone()
    finally:
        db.close()

    if not reservation:
        return redirect(url_for("admin_reservations"))

    EXTRA_NAMES = {
        "km pa limit","unlimited km","shofer i dytë","second driver",
        "sixholi i fëmijëve","child seat","karrige fëmijësh",
        "larje makine","car wash","kalim kufiri","cross border",
    }

    raw = reservation.get("services")
    reservation["services_parsed"] = []
    if raw and raw not in ("[]", "null", "", None):
        try:
            reservation["services_parsed"] = [
                s for s in _json.loads(raw)
                if s.get("name", "").lower() not in EXTRA_NAMES
            ]
        except Exception:
            pass

    raw_ext = reservation.get("extras")
    extras_parsed = {}
    if raw_ext and raw_ext not in ("null", "", None):
        try:
            extras_parsed = _json.loads(raw_ext) if isinstance(raw_ext, str) else (raw_ext or {})
        except Exception:
            pass

    if not extras_parsed and raw and raw not in ("[]", "null", "", None):
        try:
            for s in _json.loads(raw):
                nm = s.get("name", "").lower()
                if "km pa limit" in nm or "unlimited km" in nm:
                    extras_parsed["km_option"] = "unlimited"
                elif "shofer" in nm or "second driver" in nm:
                    extras_parsed["driver2"] = True
                elif "karrige" in nm or "sixholi" in nm or "child seat" in nm:
                    extras_parsed["childseat"] = True
                elif "larje" in nm or "car wash" in nm:
                    extras_parsed["carwash"] = True
                elif "kalim" in nm or "cross border" in nm:
                    extras_parsed["crossborder"] = True
        except Exception:
            pass

    from datetime import date as _date
    start = reservation["start_date"]
    end   = reservation["end_date"]
    if hasattr(start, "date"): start = start.date()
    if hasattr(end,   "date"): end   = end.date()
    days      = max((end - start).days, 1)
    car_total = get_effective_price(reservation) * days * 100
    svc_total = sum(float(s.get("total", 0)) for s in reservation["services_parsed"]) * 100

    km_svc_a      = get_service_by_names(["Km Pa Limit", "Unlimited Km"])
    drv2_svc_a    = get_service_by_names(["Shofer i Dytë", "Second Driver"])
    child_svc_a   = get_service_by_names(["Sixholi i Fëmijëve", "Child Seat", "Karrige Fëmijësh"])
    carwash_svc_a = get_service_by_names(["Larje Makine", "Car Wash"])
    crossb_svc_a  = get_service_by_names(["Kalim Kufiri", "Cross Border"])

    KM_P = float(km_svc_a["price"])      * 100 if km_svc_a      and km_svc_a.get("price")      else 550.0
    D2_P = float(drv2_svc_a["price"])    * 100 if drv2_svc_a    and drv2_svc_a.get("price")    else 4400.0
    CH_P = float(child_svc_a["price"])   * 100 if child_svc_a   and child_svc_a.get("price")   else 500.0
    CW_P = float(carwash_svc_a["price"]) * 100 if carwash_svc_a and carwash_svc_a.get("price") else 1000.0
    CB_P = float(crossb_svc_a["price"])  * 100 if crossb_svc_a  and crossb_svc_a.get("price")  else 4000.0

    extras_display = []
    if extras_parsed.get("km_option") == "unlimited":
        extras_display.append({"name": "Km Pa Limit",      "price": KM_P, "days": days, "total": KM_P * days, "per_day": True})
    if extras_parsed.get("driver2"):
        extras_display.append({"name": "Shofer i Dytë",    "price": D2_P, "days": 1,    "total": D2_P,        "per_day": False})
    if extras_parsed.get("childseat"):
        extras_display.append({"name": "Karrige Fëmijësh", "price": CH_P, "days": days, "total": CH_P * days, "per_day": True})
    if extras_parsed.get("carwash"):
        extras_display.append({"name": "Larje Makine",     "price": CW_P, "days": 1,    "total": CW_P,        "per_day": False})
    if extras_parsed.get("crossborder"):
        extras_display.append({"name": "Kalim Kufiri",     "price": CB_P, "days": 1,    "total": CB_P,        "per_day": False})

    loc_fee   = float(extras_parsed.get("location_fee", 0))
    ext_total = sum(e["total"] for e in extras_display)
    if reservation.get("total_price"):
        try:
            grand_total = float(reservation["total_price"])
            if 0 < grand_total < 1000:
                grand_total *= 100
        except Exception:
            grand_total = car_total + svc_total + ext_total + loc_fee
    else:
        grand_total = car_total + svc_total + ext_total + loc_fee

    # Fuel percentage nga fusha fuel (nëse ekziston) ose default 50%
    fuel_map = {"E": 0, "1/4": 25, "1/2": 50, "3/4": 75, "F": 100}
    fuel_val = reservation.get("fuel_level") or "1/2"
    fuel_pct = fuel_map.get(fuel_val, 50)

    return render_template(
        "admin_contract_view.html",
        r=reservation,
        days=days,
        car_total=car_total,
        svc_total=svc_total,
        extras_display=extras_display,
        extras_parsed=extras_parsed,
        ext_total=ext_total,
        loc_fee=loc_fee,
        grand_total=grand_total,
        fuel_pct=fuel_pct,
    )


@app.route("/superadmin/reservation/<int:reservation_id>/contract")
@superadmin_required
def superadmin_contract_view(reservation_id):
    """E njëjta kontratë si admin — aksesibël nga superadmin."""
    return admin_contract_view(reservation_id)


@app.route("/admin/delete-reservation/<int:id>", methods=["POST"])
@admin_required
def delete_reservation(id):

    db = get_cars_db()
    try:
        cursor = db.cursor()
        cursor.execute("DELETE FROM reservations WHERE id = %s", (id,))
        db.commit()
    finally:
        db.close()

    return redirect(url_for("admin_reservations"))


@app.route("/superadmin/delete-reservation/<int:id>", methods=["POST"])
@superadmin_required
def superadmin_delete_reservation(id):
    """Fshi rezervimin nga superadmin — e njëjta logjikë si admin."""
    from datetime import date as _date
    today = _date.today().strftime("%Y-%m-%d")

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)

        # Merr car_id para fshirjes
        cursor.execute("SELECT car_id FROM reservations WHERE id = %s", (id,))
        row = cursor.fetchone()

        # Fshi rezervimin
        cursor.execute("DELETE FROM reservations WHERE id = %s", (id,))

        # Kthe makinën si të lirë nëse nuk ka rezervime aktive tjera
        if row:
            car_id = row["car_id"]
            cursor.execute("""
                SELECT COUNT(*) AS cnt FROM reservations
                WHERE car_id = %s
                AND status IN ('paid', 'cash')
                AND end_date >= %s
            """, (car_id, today))
            aktive = cursor.fetchone()["cnt"]
            if aktive == 0:
                cursor.execute(
                    "UPDATE cars SET status = 'available' WHERE id = %s", (car_id,)
                )

        db.commit()
    finally:
        db.close()

    flash("Rezervimi u fshi dhe makina u kthye si e disponueshme.", "success")
    return redirect("/superadmin/reservations")


@app.route("/admin/services")
@admin_required
def admin_services():
    db = get_cars_db()
    cursor = db.cursor(dictionary=True)
    cursor.execute("""
        SELECT * FROM services
        ORDER BY
            FIELD(COALESCE(service_type,'insurance'), 'insurance', 'extra'),
            recommended DESC,
            id ASC
    """)
    services = cursor.fetchall()
    db.close()
    locations = list(get_locations(active_only=False).values())
    return render_template("admin_services.html", services=services, locations=locations)

@app.route("/admin/service/add", methods=["GET", "POST"])
@admin_required
def add_service():
    if request.method == "POST":
        service_type = request.form.get("service_type", "insurance")
        name         = request.form["name"].strip()
        description  = request.form.get("description", "").strip()
        recommended  = 1 if request.form.get("recommended") else 0
        if service_type == "extra":
            price       = float(request.form.get("price_extra", 0) or 0)
            excess      = request.form.get("excess_extra", "—")
            recommended = 0
            slug        = request.form.get("slug", "").strip().lower().replace(" ", "_") or None
        else:
            price  = float(request.form.get("price", 0) or 0)
            excess = request.form.get("excess", "").strip()
            slug   = None
        db = get_cars_db()
        cursor = db.cursor()
        cursor.execute("""
            INSERT INTO services (name, description, excess, price, recommended, service_type, slug)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (name, description, excess, price, recommended, service_type, slug))
        db.commit()
        db.close()
        flash(f"{'Opsioni' if service_type == 'extra' else 'Shërbimi'} «{name}» u shtua!", "success")
        tab = "?tab=extra" if service_type == "extra" else ""
        return redirect(url_for("admin_services") + tab)
    return render_template("add_service.html")

@app.route("/admin/service/delete/<int:service_id>", methods=["POST"])
@admin_required
def delete_service(service_id):
    db = get_cars_db()
    try:
        cursor = db.cursor()
        cursor.execute("DELETE FROM services WHERE id = %s", (service_id,))
        db.commit()
    finally:
        db.close()
    flash("Shërbimi u fshi!", "success")
    return redirect(url_for("admin_services"))

@app.route("/admin/service/edit/<int:service_id>", methods=["GET", "POST"])
@admin_required
def edit_service(service_id):
    db = get_cars_db()
    cursor = db.cursor(dictionary=True)
    if request.method == "POST":
        service_type = request.form.get("service_type", "insurance")
        name         = request.form["name"].strip()
        description  = request.form.get("description", "").strip()
        price_raw    = float(request.form.get("price", 0) or 0)
        # Modal dërgon LEK, DB ruan EUR/100 — konverto
        price        = price_raw / 100.0
        excess       = request.form.get("excess", "").strip()
        recommended  = 1 if request.form.get("recommended") else 0
        slug         = request.form.get("slug", "").strip().lower().replace(" ", "_") or None
        if service_type == "extra":
            recommended = 0
        cursor.execute("""
            UPDATE services
            SET name=%s, description=%s, excess=%s, price=%s, recommended=%s, service_type=%s, slug=%s
            WHERE id=%s
        """, (name, description, excess, price, recommended, service_type, slug, service_id))
        db.commit()
        db.close()
        flash(f"«{name}» u përditësua!", "success")
        tab = "?tab=extra" if service_type == "extra" else ""
        return redirect(url_for("admin_services") + tab)
    cursor.execute("SELECT * FROM services WHERE id=%s", (service_id,))
    service = cursor.fetchone()
    db.close()
    if not service:
        flash("Shërbimi nuk u gjet.", "error")
        return redirect(url_for("admin_services"))
    if not service.get("service_type"):
        excluded = {"Km Pa Limit","Unlimited Km","Sixholi i Fëmijëve",
                    "Child Seat","Sixholi Fëmijëve","Karrige Fëmijësh","Shofer i Dytë","Second Driver",
                    "Larje Makine","Car Wash","Kalim Kufiri","Cross Border"}
        service["service_type"] = "extra" if service["name"] in excluded else "insurance"
    return render_template("edit_service.html", service=service)





@app.route("/admin/location/add", methods=["POST"])
@admin_required
def add_location():
    name        = request.form["name"].strip()
    slug        = request.form["slug"].strip().lower().replace(" ", "_")
    pickup_fee  = float(request.form.get("pickup_fee", 0) or 0)
    dropoff_fee = float(request.form.get("dropoff_fee", 0) or 0)
    db = get_cars_db()
    cursor = db.cursor()
    try:
        cursor.execute("""
            INSERT INTO locations (name, slug, pickup_fee, dropoff_fee, is_active, sort_order)
            VALUES (%s, %s, %s, %s, 1, (SELECT COALESCE(MAX(l2.sort_order),0)+1 FROM locations l2))
        """, (name, slug, pickup_fee, dropoff_fee))
        db.commit()
        flash(f"Lokacioni «{name}» u shtua!", "success")
    except Exception as e:
        db.rollback()
        flash(f"Gabim: {e}", "error")
    finally:
        db.close()
    return redirect(url_for("admin_services") + "?tab=locations")


@app.route("/admin/location/edit/<int:location_id>", methods=["POST"])
@admin_required
def edit_location(location_id):
    name        = request.form["name"].strip()
    pickup_fee  = float(request.form.get("pickup_fee", 0) or 0)
    dropoff_fee = float(request.form.get("dropoff_fee", 0) or 0)
    db = get_cars_db()
    cursor = db.cursor()
    cursor.execute("""
        UPDATE locations SET name=%s, pickup_fee=%s, dropoff_fee=%s WHERE id=%s
    """, (name, pickup_fee, dropoff_fee, location_id))
    db.commit()
    db.close()
    flash(f"«{name}» u përditësua!", "success")
    return redirect(url_for("admin_services") + "?tab=locations")


@app.route("/admin/location/toggle/<int:location_id>", methods=["POST"])
@admin_required
def toggle_location(location_id):
    db = get_cars_db()
    cursor = db.cursor(dictionary=True)
    cursor.execute("SELECT name, is_active FROM locations WHERE id=%s", (location_id,))
    loc = cursor.fetchone()
    if loc:
        new_status = 0 if loc["is_active"] else 1
        cursor.execute("UPDATE locations SET is_active=%s WHERE id=%s", (new_status, location_id))
        db.commit()
        state = "aktivizuar" if new_status else "çaktivizuar"
        flash(f"«{loc['name']}» u {state}!", "success")
    db.close()
    return redirect(url_for("admin_services") + "?tab=locations")


@app.route("/admin/cars")
@admin_required
def admin_cars():
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM cars")
        cars = cursor.fetchall()
    finally:
        db.close()
    for car in cars:
        car["effective_price"] = get_effective_price(car)
    return render_template("admin_cars.html", cars=cars, rate=100)


@app.route("/admin/cars/add", methods=["GET", "POST"])
@admin_required
def admin_add_car():
    if request.method == "POST":
        brand = request.form["brand"]
        model = request.form["model"]
        year = request.form["year"]
        price = request.form["price_per_day"]
        transmission = request.form["transmission"]
        fuel = request.form["fuel"]
        seats = request.form["seats"]

        photo_filenames = []
        for file in request.files.getlist('photos'):
            if file and file.filename != '' and allowed_file(file.filename):
                filename = secure_filename(file.filename)
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                name, ext = os.path.splitext(filename)
                unique_filename = f"{name}_{timestamp}{ext}"
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_filename))
                photo_filenames.append(unique_filename)

        photos_str = ','.join(photo_filenames) if photo_filenames else None

        db = get_cars_db()
        try:
            cursor = db.cursor()
            cursor.execute("""
                INSERT INTO cars (brand, model, year, price_per_day, transmission, fuel, seats, is_available, photos)
                VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s)
            """, (brand, model, year, price, transmission, fuel, seats, photos_str))
            db.commit()
        finally:
            db.close()

        return redirect(url_for("admin_cars"))

    return render_template("admin_add_car.html")

@app.route("/admin/calendar")
@admin_required
def admin_calendar():
    from datetime import date as _date
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        today = _date.today().strftime("%Y-%m-%d")

        # ── AUTO-EXPIRE: fshi rezervimet e skaduara dhe kthe makinat si të lira ──
        _auto_expire_reservations(cursor, db)

        # Total rezervime
        cursor.execute("SELECT COUNT(*) AS cnt FROM reservations WHERE status IN ('paid','cash')")
        total_reservations = cursor.fetchone()["cnt"]

        # Aktive sot
        cursor.execute("""
            SELECT COUNT(*) AS cnt FROM reservations
            WHERE status IN ('paid','cash')
            AND start_date <= %s AND end_date >= %s
        """, (today, today))
        active_now = cursor.fetchone()["cnt"]

        # Makina aktive sot (unike)
        cursor.execute("""
            SELECT COUNT(DISTINCT car_id) AS cnt FROM reservations
            WHERE status IN ('paid','cash')
            AND start_date <= %s AND end_date >= %s
        """, (today, today))
        active_cars = cursor.fetchone()["cnt"]

    finally:
        db.close()

    return render_template("admin_calendar.html",
        total_reservations=total_reservations,
        active_now=active_now,
        active_cars=active_cars
    )


@app.route("/admin/calendar-data")
@admin_required
def calendar_data():

    conn = get_cars_db()
    cursor = conn.cursor(dictionary=True)

    cursor.execute("""
        SELECT r.start_date, r.end_date,
               r.first_name, r.last_name, r.phone,
               r.pickup_time, r.dropoff_time,
               r.pickup_location, r.dropoff_location,
               CONCAT(c.brand, ' ', c.model) AS car_name,
               c.plate
        FROM reservations r
        JOIN cars c ON r.car_id = c.id
        WHERE r.status IN ('paid', 'cash')
        ORDER BY r.start_date ASC
    """)

    reservations = cursor.fetchall()

    cursor.close()
    conn.close()

    # Ngjyra unike per cdo makine
    car_colors = {}
    palette = [
        "#ffbf00", "#4caf50", "#2196f3", "#e91e63",
        "#9c27b0", "#00bcd4", "#ff5722", "#607d8b",
        "#8bc34a", "#ff9800", "#3f51b5", "#009688"
    ]

    events = []

    for r in reservations:
        car = r["car_name"]
        if car not in car_colors:
            car_colors[car] = palette[len(car_colors) % len(palette)]

        start = r["start_date"]
        end   = r["end_date"]
        if hasattr(start, "strftime"):
            start = start.strftime("%Y-%m-%d")
        if hasattr(end, "strftime"):
            # FullCalendar end date është exclusive — shto 1 ditë
            from datetime import timedelta, date as _date
            end_dt = r["end_date"] if isinstance(r["end_date"], _date) else r["end_date"].date()
            end = (end_dt + timedelta(days=1)).strftime("%Y-%m-%d")

        events.append({
            "title": car,
            "start": start,
            "end":   end,
            "backgroundColor": car_colors[car],
            "extendedProps": {
                "car":              car,
                "plate":            r.get("plate") or "",
                "name":             r["first_name"] + " " + r["last_name"],
                "phone":            r["phone"],
                "pickup_location":  r.get("pickup_location") or "—",
                "dropoff_location": r.get("dropoff_location") or "—",
                "pickup_time":      r.get("pickup_time") or "",
                "dropoff_time":     r.get("dropoff_time") or "",
            }
        })

    return jsonify(events)


@app.route("/admin/available-calendar")
@admin_required
def admin_available_calendar():
    from datetime import date as _date
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        today = _date.today().strftime("%Y-%m-%d")

        # ── AUTO-EXPIRE: fshi rezervimet e skaduara dhe kthe makinat si të lira ──
        _auto_expire_reservations(cursor, db)

        cursor.execute("SELECT COUNT(*) AS cnt FROM cars")
        total_cars = cursor.fetchone()["cnt"]

        cursor.execute("""
            SELECT COUNT(*) AS cnt FROM cars
            WHERE id NOT IN (
                SELECT car_id FROM reservations
                WHERE status IN ('paid','cash')
                AND start_date <= %s AND end_date >= %s
            )
        """, (today, today))
        free_today = cursor.fetchone()["cnt"]

    finally:
        db.close()

    return render_template("admin_available_calendar.html",
        total_cars=total_cars,
        free_today=free_today
    )


@app.route("/admin/available-calendar-data")
@admin_required
def available_calendar_data():
    from datetime import date as _date, timedelta
    from collections import defaultdict

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)

        cursor.execute("SELECT id, brand, model, plate FROM cars ORDER BY brand, model")
        all_cars = cursor.fetchall()

        cursor.execute("""
            SELECT car_id, start_date, end_date
            FROM reservations
            WHERE status IN ('paid','cash')
            ORDER BY car_id, start_date
        """)
        reservations = cursor.fetchall()

    finally:
        db.close()

    booked = defaultdict(list)
    for r in reservations:
        s = r["start_date"] if isinstance(r["start_date"], _date) else r["start_date"].date()
        e = r["end_date"]   if isinstance(r["end_date"],   _date) else r["end_date"].date()
        booked[r["car_id"]].append((s, e))

    palette = [
        "#4caf50","#66bb6a","#81c784","#26a69a","#00bcd4",
        "#43a047","#2e7d32","#00897b","#0097a7","#388e3c"
    ]

    today     = _date.today()
    end_range = today + timedelta(days=365)
    events    = []

    for idx, car in enumerate(all_cars):
        car_id   = car["id"]
        car_name = f"{car['brand']} {car['model']}"
        color    = palette[idx % len(palette)]
        intervals  = sorted(booked.get(car_id, []), key=lambda x: x[0])
        free_start = today

        for (b_start, b_end) in intervals:
            if free_start < b_start:
                events.append({
                    "title": car_name,
                    "start": free_start.strftime("%Y-%m-%d"),
                    "end":   b_start.strftime("%Y-%m-%d"),
                    "backgroundColor": color,
                    "extendedProps": {"car": car_name, "plate": car.get("plate") or ""}
                })
            if b_end >= free_start:
                free_start = b_end + timedelta(days=1)

        if free_start <= end_range:
            events.append({
                "title": car_name,
                "start": free_start.strftime("%Y-%m-%d"),
                "end":   (end_range + timedelta(days=1)).strftime("%Y-%m-%d"),
                "backgroundColor": color,
                "extendedProps": {"car": car_name, "plate": car.get("plate") or ""}
            })

    return jsonify(events)

# ─── SHTO KËtë ROUTE NË app.py ────────────────────────────────────────────────
# Vendose pas routes të tjera admin, p.sh. pas /admin/calendar

@app.route("/admin/daily-pickups")
@admin_required
def admin_daily_pickups():
    from datetime import date as _date

    # Merr datën nga query param ose sot
    date_str = request.args.get("date", _date.today().strftime("%Y-%m-%d"))

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)

        # Vetëm rezervimet që NISIN në datën e zgjedhur
        cursor.execute("""
            SELECT
                r.id,
                r.first_name,
                r.last_name,
                r.email,
                r.phone,
                r.license_number,
                r.start_date,
                r.end_date,
                r.pickup_time,
                r.dropoff_time,
                r.pickup_location,
                r.dropoff_location,
                r.total_price,
                r.payment_type,
                r.status,
                r.services,
                c.brand,
                c.model,
                c.photos,
                c.id AS car_id
            FROM reservations r
            JOIN cars c ON r.car_id = c.id
            WHERE DATE(r.start_date) = %s
            AND r.status IN ('paid','cash')
            ORDER BY r.pickup_time ASC, r.id ASC
        """, (date_str,))

        pickups = cursor.fetchall()

    finally:
        db.close()

    # Stats
    total     = len(pickups)
    confirmed   = sum(1 for r in pickups if r.get("status") == "paid")
    cash_count  = sum(1 for r in pickups if r.get("status") == "cash")
    pending     = 0

    return render_template(
        "admin_daily_pickups.html",
        pickups=pickups,
        date_str=date_str,
        total=total,
        confirmed=confirmed,
        cash_count=cash_count,
        pending=pending,
        rate=100,
    )

@app.route("/superadmin/daily-pickups")
@superadmin_required
def superadmin_daily_pickups():
    from datetime import date as _date
    date_str = request.args.get("date", _date.today().strftime("%Y-%m-%d"))
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("""
            SELECT r.id, r.first_name, r.last_name, r.email, r.phone,
                r.license_number, r.start_date, r.end_date,
                r.pickup_time, r.dropoff_time, r.pickup_location, r.dropoff_location,
                r.total_price, r.payment_type, r.status, r.services,
                c.brand, c.model, c.photos, c.id AS car_id, c.plate
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE DATE(r.start_date) = %s AND r.status IN ('paid','cash')
            ORDER BY r.pickup_time ASC, r.id ASC
        """, (date_str,))
        pickups = cursor.fetchall()
        import json as _jdp
        EXTRA_NAMES = {"km pa limit","unlimited km","shofer i dytë","second driver",
                       "sixholi i fëmijëve","child seat","karrige fëmijësh",
                       "larje makine","car wash","kalim kufiri","cross border"}
        for r in pickups:
            raw = r.get("services")
            r["services_parsed"] = []
            if raw and raw not in ("[]","null","",None):
                try:
                    parsed = _jdp.loads(raw)
                    r["services_parsed"] = [s for s in parsed if s.get("name","").lower() not in EXTRA_NAMES]
                except: pass
    finally:
        db.close()
    total      = len(pickups)
    confirmed  = sum(1 for r in pickups if r.get("status") == "paid")
    cash_count = sum(1 for r in pickups if r.get("status") == "cash")
    return render_template("superadmin_daily_pickups.html",
        pickups=pickups, date_str=date_str,
        total=total, confirmed=confirmed, cash_count=cash_count)


@app.route("/admin/cars/edit/<int:car_id>", methods=["GET", "POST"])
@admin_required
def admin_edit_car(car_id):
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)

        if request.method == "POST":
            brand        = request.form["brand"]
            model        = request.form["model"]
            year         = request.form["year"]
            price        = request.form["price_per_day"]
            transmission = request.form["transmission"]
            fuel         = request.form["fuel"]
            seats        = request.form["seats"]
            status       = "available" if request.form.get("status") else "reserved"
            plate        = request.form.get("plate", "").strip().upper()

            cursor.execute("SELECT photos FROM cars WHERE id=%s", (car_id,))
            car_data = cursor.fetchone()
            existing_photos = car_data['photos'].split(',') if car_data and car_data['photos'] else []

            for photo in request.form.getlist('delete_photos'):
                if photo in existing_photos:
                    existing_photos.remove(photo)
                    try:
                        file_path = os.path.join(app.config['UPLOAD_FOLDER'], photo)
                        if os.path.exists(file_path):
                            os.remove(file_path)
                    except Exception as e:
                        print(f"Error deleting file {photo}: {e}")

            new_photos = []
            for file in request.files.getlist('photos'):
                if file and file.filename != '' and allowed_file(file.filename):
                    filename = secure_filename(file.filename)
                    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                    name, ext = os.path.splitext(filename)
                    unique_filename = f"{name}_{timestamp}_{car_id}{ext}"
                    file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_filename))
                    new_photos.append(unique_filename)

            all_photos = existing_photos + new_photos
            photos_str = ','.join(all_photos) if all_photos else None

            cursor.execute("""
                UPDATE cars
                SET brand=%s, model=%s, year=%s, price_per_day=%s,
                    transmission=%s, fuel=%s, seats=%s, status=%s, photos=%s, plate=%s
                WHERE id=%s
            """, (brand, model, year, price, transmission, fuel, seats, status, photos_str, plate or None, car_id))
            db.commit()
            flash("✅ Makina u përditësua!", "success")
            return redirect(url_for("admin_cars"))

        cursor.execute("SELECT * FROM cars WHERE id=%s", (car_id,))
        car = cursor.fetchone()
    finally:
        db.close()

    return render_template("admin_edit_car.html", car=car)


@app.route("/admin/cars/delete/<int:car_id>")
@admin_required
def admin_delete_car(car_id):
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute(
            "SELECT COUNT(*) AS cnt FROM reservations WHERE car_id=%s AND status IN ('paid','cash')",
            (car_id,)
        )
        if cursor.fetchone()["cnt"] > 0:
            flash("⛔ Kjo makinë ka rezervime aktive dhe nuk mund të fshihet.", "error")
            return redirect(url_for("admin_cars"))
        cursor.execute("DELETE FROM cars WHERE id=%s", (car_id,))
        db.commit()
        flash("✅ Makina u fshi me sukses.", "success")
    finally:
        db.close()
    return redirect(url_for("admin_cars"))

@app.route("/admin/reservation/<int:reservation_id>/pdf")
@admin_required
def generate_reservation_pdf(reservation_id):
    import json as _json
    from reportlab.platypus import Table, TableStyle, HRFlowable, KeepTogether
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT, TA_CENTER
    from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate
    from reportlab.lib import colors as rl_colors

    # ─── DB fetch ────────────────────────────────────────────────────────────────
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("""
            SELECT r.*, c.brand, c.model, c.price_per_day
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.id = %s
        """, (reservation_id,))
        reservation = cursor.fetchone()
    finally:
        db.close()

    if not reservation:
        return "Rezervimi nuk u gjet.", 404

    # ─── Computed values (mirrors admin_reservation_detail logic) ────────────────
    EXTRA_NAMES = {
        "km pa limit", "unlimited km", "shofer i dytë", "second driver",
        "sixholi i fëmijëve", "child seat", "karrige fëmijësh",
        "larje makine", "car wash", "kalim kufiri", "cross border",
    }

    raw = reservation.get("services")
    services_parsed = []
    if raw and raw not in ("[]", "null", "", None):
        try:
            services_parsed = [
                s for s in _json.loads(raw)
                if s.get("name", "").lower() not in EXTRA_NAMES
            ]
        except Exception:
            pass

    raw_ext = reservation.get("extras")
    extras_parsed = {}
    if raw_ext and raw_ext not in ("null", "", None):
        try:
            extras_parsed = _json.loads(raw_ext) if isinstance(raw_ext, str) else (raw_ext or {})
        except Exception:
            pass
    if not extras_parsed and raw and raw not in ("[]", "null", "", None):
        try:
            for s in _json.loads(raw):
                nm = s.get("name", "").lower()
                if "km pa limit" in nm or "unlimited km" in nm:
                    extras_parsed["km_option"] = "unlimited"
                elif "shofer" in nm or "second driver" in nm:
                    extras_parsed["driver2"] = True
                elif "karrige" in nm or "sixholi" in nm or "child seat" in nm:
                    extras_parsed["childseat"] = True
                elif "larje" in nm or "car wash" in nm:
                    extras_parsed["carwash"] = True
                elif "kalim" in nm or "cross border" in nm:
                    extras_parsed["crossborder"] = True
        except Exception:
            pass

    start = reservation["start_date"]
    end   = reservation["end_date"]
    if hasattr(start, "date"): start = start.date()
    if hasattr(end,   "date"): end   = end.date()
    days      = max((end - start).days, 1)
    car_total = get_effective_price(reservation) * days * 100
    svc_total = sum(float(s.get("total", 0)) for s in services_parsed) * 100

    km_svc_a      = get_service_by_names(["Km Pa Limit", "Unlimited Km"])
    drv2_svc_a    = get_service_by_names(["Shofer i Dytë", "Second Driver"])
    child_svc_a   = get_service_by_names(["Sixholi i Fëmijëve", "Child Seat", "Karrige Fëmijësh"])
    carwash_svc_a = get_service_by_names(["Larje Makine", "Car Wash"])
    crossb_svc_a  = get_service_by_names(["Kalim Kufiri", "Cross Border"])

    KM_P = float(km_svc_a["price"])      * 100 if km_svc_a      and km_svc_a.get("price")      else 550.0
    D2_P = float(drv2_svc_a["price"])    * 100 if drv2_svc_a    and drv2_svc_a.get("price")    else 4400.0
    CH_P = float(child_svc_a["price"])   * 100 if child_svc_a   and child_svc_a.get("price")   else 500.0
    CW_P = float(carwash_svc_a["price"]) * 100 if carwash_svc_a and carwash_svc_a.get("price") else 1000.0
    CB_P = float(crossb_svc_a["price"])  * 100 if crossb_svc_a  and crossb_svc_a.get("price")  else 4000.0

    extras_display = []
    if extras_parsed.get("km_option") == "unlimited":
        extras_display.append({"name": "Km Pa Limit",      "price": KM_P, "days": days, "total": KM_P * days, "per_day": True})
    if extras_parsed.get("driver2"):
        extras_display.append({"name": "Shofer i Dytë",    "price": D2_P, "days": 1,    "total": D2_P,         "per_day": False})
    if extras_parsed.get("childseat"):
        extras_display.append({"name": "Karrige Fëmijësh", "price": CH_P, "days": days, "total": CH_P * days, "per_day": True})
    if extras_parsed.get("carwash"):
        extras_display.append({"name": "Larje Makine",     "price": CW_P, "days": 1,    "total": CW_P,         "per_day": False})
    if extras_parsed.get("crossborder"):
        extras_display.append({"name": "Kalim Kufiri",     "price": CB_P, "days": 1,    "total": CB_P,         "per_day": False})

    loc_fee    = float(extras_parsed.get("location_fee", 0))
    ext_total  = sum(e["total"] for e in extras_display)
    if reservation.get("total_price"):
        try:
            grand_total = float(reservation["total_price"])
            if 0 < grand_total < 1000:
                grand_total *= 100
        except Exception:
            grand_total = car_total + svc_total + ext_total + loc_fee
    else:
        grand_total = car_total + svc_total + ext_total + loc_fee

    invoice_number = f"INV-{datetime.now().year}-{reservation['id']:05d}"

    # ─── Colours & design constants ──────────────────────────────────────────────
    C_PRIMARY   = rl_colors.HexColor("#1a73e8")
    C_PRIMARY_L = rl_colors.HexColor("#e8f1ff")
    C_GREEN     = rl_colors.HexColor("#16a34a")
    C_GREEN_L   = rl_colors.HexColor("#f0fdf4")
    C_AMBER     = rl_colors.HexColor("#d97706")
    C_DARK      = rl_colors.HexColor("#1a1a2e")
    C_MUTED     = rl_colors.HexColor("#5a6070")
    C_BORDER    = rl_colors.HexColor("#dde3ef")
    C_BG        = rl_colors.HexColor("#f4f7fb")
    C_WHITE     = rl_colors.white

    # ─── Styles ──────────────────────────────────────────────────────────────────
    def _style(name, **kwargs):
        defaults = dict(fontName="Helvetica", fontSize=10, leading=14,
                        textColor=C_DARK, alignment=TA_LEFT)
        defaults.update(kwargs)
        return ParagraphStyle(name, **defaults)

    sty_h1        = _style("H1",    fontName="Helvetica-Bold", fontSize=22, textColor=C_PRIMARY, leading=26)
    sty_sub       = _style("Sub",   fontName="Helvetica",      fontSize=10, textColor=C_MUTED,   leading=14)
    sty_inv       = _style("Inv",   fontName="Helvetica-Bold", fontSize=9,  textColor=C_MUTED,   leading=12, alignment=TA_RIGHT)
    sty_sec       = _style("Sec",   fontName="Helvetica-Bold", fontSize=8,  textColor=C_PRIMARY, leading=11, spaceAfter=4)
    sty_label     = _style("Lbl",   fontName="Helvetica",      fontSize=9,  textColor=C_MUTED,   leading=13)
    sty_value     = _style("Val",   fontName="Helvetica-Bold", fontSize=9,  textColor=C_DARK,    leading=13, alignment=TA_RIGHT)
    sty_value_b   = _style("ValB",  fontName="Helvetica-Bold", fontSize=9,  textColor=C_PRIMARY, leading=13, alignment=TA_RIGHT)
    sty_th        = _style("TH",    fontName="Helvetica-Bold", fontSize=8,  textColor=C_MUTED,   leading=11)
    sty_td        = _style("TD",    fontName="Helvetica",      fontSize=9,  textColor=C_DARK,    leading=13)
    sty_td_b      = _style("TDB",   fontName="Helvetica-Bold", fontSize=9,  textColor=C_PRIMARY, leading=13, alignment=TA_RIGHT)
    sty_td_green  = _style("TDG",   fontName="Helvetica-Bold", fontSize=9,  textColor=C_GREEN,   leading=13, alignment=TA_RIGHT)
    sty_total_lbl = _style("TotL",  fontName="Helvetica",      fontSize=9,  textColor=C_MUTED,   leading=13)
    sty_total_val = _style("TotV",  fontName="Helvetica-Bold", fontSize=9,  textColor=C_DARK,    leading=13, alignment=TA_RIGHT)
    sty_grand_lbl = _style("GrL",   fontName="Helvetica-Bold", fontSize=10, textColor=C_GREEN,   leading=14)
    sty_grand_val = _style("GrV",   fontName="Helvetica-Bold", fontSize=20, textColor=C_GREEN,   leading=24, alignment=TA_RIGHT)
    sty_footer    = _style("Foot",  fontName="Helvetica",      fontSize=7,  textColor=C_MUTED,   leading=10, alignment=TA_CENTER)
    sty_qr_lbl    = _style("QrL",   fontName="Helvetica-Bold", fontSize=8,  textColor=C_MUTED,   leading=11, alignment=TA_CENTER)

    PAGE_W, PAGE_H = A4
    MARGIN = 0.6 * inch
    CONTENT_W = PAGE_W - 2 * MARGIN

    # ─── QR Code ─────────────────────────────────────────────────────────────────
    qr_text = "\n".join([
        f"REZERVIM #{reservation['id']}",
        f"Klienti: {reservation['first_name']} {reservation['last_name']}",
        f"Makina: {reservation['brand']} {reservation['model']}",
        f"Marrja: {start}",
        f"Dorëzimi: {end}",
        f"Total: {round(grand_total)} LEK",
        f"Statusi: {reservation.get('status','pending')}",
    ])
    import qrcode as _qrcode
    qr_obj = _qrcode.QRCode(error_correction=_qrcode.constants.ERROR_CORRECT_M, box_size=6, border=2)
    qr_obj.add_data(qr_text)
    qr_obj.make(fit=True)
    qr_img_pil = qr_obj.make_image(fill_color="#1a1a2e", back_color="white")
    qr_buf = io.BytesIO()
    qr_img_pil.save(qr_buf, format="PNG")
    qr_buf.seek(0)
    qr_rl = Image(qr_buf, 1.4 * inch, 1.4 * inch)

    # ─── Helper: section divider ──────────────────────────────────────────────────
    def section_label(text):
        return [
            Spacer(1, 0.18 * inch),
            Paragraph(text.upper(), sty_sec),
            HRFlowable(width="100%", thickness=1, color=C_BORDER, spaceAfter=4),
        ]

    # ─── Helper: info table (label | value) ──────────────────────────────────────
    def info_table(rows, col_widths=None):
        if col_widths is None:
            col_widths = [CONTENT_W * 0.42, CONTENT_W * 0.58]
        data = [[Paragraph(k, sty_label), Paragraph(v, sty_value)] for k, v in rows]
        t = Table(data, colWidths=col_widths)
        t.setStyle(TableStyle([
            ("VALIGN",      (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING",  (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LINEBELOW",   (0, 0), (-1, -2), 0.5, C_BORDER),
            ("BACKGROUND",  (0, 0), (-1, -1), C_WHITE),
        ]))
        return t

    # ─── Build elements ───────────────────────────────────────────────────────────
    elements = []

    # ── HEADER: logo text + invoice info ──
    status_map  = {"paid": "✓ Paguar", "pending": "⏳ Në Pritje", "cash": "💵 Cash", "cancelled": "✗ Anuluar"}
    status_text = status_map.get(reservation.get("status", "pending"), reservation.get("status", "—"))
    pt_map      = {"deposit": "Depozitë 15%", "full": "Pagesë e Plotë", "cash": "Para në Dorë"}
    pt_text     = pt_map.get(reservation.get("payment_type", ""), "—")

    header_left = [
        Paragraph("RENTAL 13", sty_h1),
        Paragraph("Konfirmim Rezervimi", sty_sub),
        Spacer(1, 0.06 * inch),
        Paragraph(f"Durrës, Shqipëri · rental13.al", sty_sub),
    ]
    header_right = [
        Paragraph(f"<b>{invoice_number}</b>", sty_inv),
        Paragraph(f"Data: {datetime.now().strftime('%d/%m/%Y')}", sty_inv),
        Paragraph(f"Statusi: {status_text}", sty_inv),
        Paragraph(f"Pagesa: {pt_text}", sty_inv),
    ]

    header_tbl = Table(
        [[header_left, header_right]],
        colWidths=[CONTENT_W * 0.55, CONTENT_W * 0.45]
    )
    header_tbl.setStyle(TableStyle([
        ("VALIGN",  (0, 0), (-1, -1), "TOP"),
        ("ALIGN",   (1, 0), (1, 0),   "RIGHT"),
        ("BACKGROUND", (0, 0), (-1, -1), C_WHITE),
    ]))
    elements.append(header_tbl)
    elements.append(Spacer(1, 0.08 * inch))
    elements.append(HRFlowable(width="100%", thickness=2, color=C_PRIMARY, spaceAfter=0))
    elements.append(Spacer(1, 0.04 * inch))

    # ── TWO-COLUMN: client info + car/dates ──
    client_rows = [
        ("Emri & Mbiemri",   f"{reservation['first_name']} {reservation['last_name']}"),
        ("Email",             reservation.get("email") or "—"),
        ("Telefon",           reservation.get("phone") or "—"),
        ("Nr. Patentë",       reservation.get("license_number") or "—"),
        ("Mosha",             f"{reservation.get('driver_age') or '—'} vjeç" if reservation.get("driver_age") else "—"),
    ]
    car_rows = [
        ("Makina",            f"{reservation['brand']} {reservation['model']}"),
        ("Çmimi / ditë",      f"{int(get_effective_price(reservation) * 100)} LEK"),
        ("Numri i ditëve",    f"{days} ditë"),
        ("Marrja",            f"{start}" + (f"  {reservation.get('pickup_time')}" if reservation.get("pickup_time") else "")),
        ("Dorëzimi",          f"{end}"   + (f"  {reservation.get('dropoff_time')}" if reservation.get("dropoff_time") else "")),
        ("Vendi marrjes",     reservation.get("pickup_location")  or "—"),
        ("Vendi dorëzimit",   reservation.get("dropoff_location") or "—"),
    ]
    if loc_fee > 0:
        car_rows.append(("Tarifa lokacionit", f"{int(loc_fee)} LEK"))

    CW2 = CONTENT_W / 2 - 6
    L_W = [CW2 * 0.48, CW2 * 0.52]
    R_W = [CW2 * 0.50, CW2 * 0.50]

    def mini_info(rows, widths):
        data = [[Paragraph(k, sty_label), Paragraph(v, sty_value_b)] for k, v in rows]
        t = Table(data, colWidths=widths)
        t.setStyle(TableStyle([
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING",    (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LINEBELOW",     (0, 0), (-1, -2), 0.5, C_BORDER),
        ]))
        return t

    def section_card(title, dot_color, inner_table):
        title_row = Table(
            [[Paragraph("", ParagraphStyle("dot")), Paragraph(title.upper(), sty_sec)]],
            colWidths=[10, CW2 - 10]
        )
        title_row.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), C_BG),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ]))
        outer = Table(
            [[title_row], [inner_table]],
            colWidths=[CW2]
        )
        outer.setStyle(TableStyle([
            ("BOX",        (0, 0), (-1, -1), 0.75, C_BORDER),
            ("BACKGROUND", (1, 0), (-1, -1), C_WHITE),
            ("TOPPADDING",    (0, 1), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 0),
            ("LEFTPADDING",   (0, 1), (-1, -1), 0),
            ("RIGHTPADDING",  (0, 1), (-1, -1), 0),
        ]))
        return outer

    left_card  = mini_info(client_rows, L_W)
    right_card = mini_info(car_rows,    R_W)

    two_col = Table(
        [[left_card, Spacer(12, 1), right_card]],
        colWidths=[CW2, 12, CW2]
    )
    two_col.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))

    elements += section_label("Informacioni i Klientit & Makinës")
    elements.append(two_col)

    # ── SERVICES TABLE ──
    if services_parsed:
        elements += section_label("Sigurimi / Shërbime")
        svc_data = [[
            Paragraph("SHËRBIMI",   sty_th),
            Paragraph("ÇMIMI",      sty_th),
            Paragraph("DITË",       sty_th),
            Paragraph("TOTAL",      ParagraphStyle("THR", parent=sty_th, alignment=TA_RIGHT)),
        ]]
        for s in services_parsed:
            price_lek = int(float(s.get("price", 0)) * 100)
            total_lek = int(float(s.get("total", 0)) * 100)
            per_day   = "" if s.get("is_onetime") else "/ditë"
            svc_data.append([
                Paragraph(s.get("name", "—"), sty_td),
                Paragraph(f"{price_lek} LEK{per_day}", sty_td_b),
                Paragraph("1×" if s.get("is_onetime") else str(days), sty_td),
                Paragraph(f"{total_lek} LEK", sty_td_green),
            ])
        svc_tbl = Table(svc_data, colWidths=[CONTENT_W * 0.40, CONTENT_W * 0.22, CONTENT_W * 0.13, CONTENT_W * 0.25])
        svc_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, 0), C_BG),
            ("LINEBELOW",     (0, 0), (-1, 0), 0.75, C_BORDER),
            ("LINEBELOW",     (0, 1), (-1, -1), 0.4, C_BORDER),
            ("TOPPADDING",    (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING",   (0, 0), (-1, -1), 8),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
            ("BOX",           (0, 0), (-1, -1), 0.75, C_BORDER),
        ]))
        elements.append(svc_tbl)

    # ── EXTRAS TABLE ──
    if extras_display:
        elements += section_label("Opsione Shtesë")
        ext_data = [[
            Paragraph("OPSIONI",   sty_th),
            Paragraph("ÇMIMI",     sty_th),
            Paragraph("DITË",      sty_th),
            Paragraph("TOTAL",     ParagraphStyle("THRX", parent=sty_th, alignment=TA_RIGHT)),
        ]]
        for e in extras_display:
            sfx = "/ditë" if e["per_day"] else " (fikse)"
            ext_data.append([
                Paragraph(e["name"], sty_td),
                Paragraph(f"{int(e['price'])} LEK{sfx}", sty_td_b),
                Paragraph(str(e["days"]) if e["per_day"] else "1×", sty_td),
                Paragraph(f"{int(e['total'])} LEK", sty_td_green),
            ])
        ext_tbl = Table(ext_data, colWidths=[CONTENT_W * 0.40, CONTENT_W * 0.22, CONTENT_W * 0.13, CONTENT_W * 0.25])
        ext_tbl.setStyle(TableStyle([
            ("BACKGROUND",    (0, 0), (-1, 0), C_BG),
            ("LINEBELOW",     (0, 0), (-1, 0), 0.75, C_BORDER),
            ("LINEBELOW",     (0, 1), (-1, -1), 0.4, C_BORDER),
            ("TOPPADDING",    (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ("LEFTPADDING",   (0, 0), (-1, -1), 8),
            ("RIGHTPADDING",  (0, 0), (-1, -1), 8),
            ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
            ("BOX",           (0, 0), (-1, -1), 0.75, C_BORDER),
        ]))
        elements.append(ext_tbl)

    # ── TOTALI FINAL + QR ──
    elements += section_label("Totali Final")

    total_rows_data = []
    total_rows_data.append([Paragraph("Total makina", sty_total_lbl),
                             Paragraph(f"{int(car_total)} LEK", sty_total_val)])
    if svc_total > 0:
        total_rows_data.append([Paragraph("Shërbime / Sigurimi", sty_total_lbl),
                                 Paragraph(f"{int(svc_total)} LEK", sty_total_val)])
    if ext_total > 0:
        total_rows_data.append([Paragraph("Opsione shtesë", sty_total_lbl),
                                 Paragraph(f"{int(ext_total)} LEK", sty_total_val)])
    if loc_fee > 0:
        total_rows_data.append([Paragraph("Tarifa lokacionit", sty_total_lbl),
                                 Paragraph(f"{int(loc_fee)} LEK",
                                           ParagraphStyle("TotAmber", parent=sty_total_val, textColor=C_AMBER))])

    totals_left = Table(total_rows_data, colWidths=[CONTENT_W * 0.28, CONTENT_W * 0.18])
    totals_left.setStyle(TableStyle([
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING",    (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW",     (0, 0), (-1, -2), 0.4, C_BORDER),
    ]))

    grand_data = [
        [Paragraph("TOTAL I PAGUAR", ParagraphStyle("GL", parent=sty_grand_lbl, fontSize=8))],
        [Paragraph(f"{int(grand_total)} LEK", sty_grand_val)],
        [Paragraph(f"{reservation['brand']} {reservation['model']} · {days} ditë",
                   ParagraphStyle("GS", parent=sty_footer, textColor=C_GREEN, fontSize=8))],
    ]
    grand_tbl = Table(grand_data, colWidths=[CONTENT_W * 0.28])
    grand_tbl.setStyle(TableStyle([
        ("BACKGROUND",    (0, 0), (-1, -1), C_GREEN_L),
        ("TOPPADDING",    (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING",   (0, 0), (-1, -1), 12),
        ("RIGHTPADDING",  (0, 0), (-1, -1), 12),
        ("BOX",           (0, 0), (-1, -1), 1.5, rl_colors.HexColor("#bbf7d0")),
        ("LINEABOVE",     (0, 0), (-1, 0),  2.0, C_GREEN),
        ("ALIGN",         (0, 0), (-1, -1), "LEFT"),
    ]))

    qr_label_data = [
        [qr_rl],
        [Paragraph(f"#{reservation['id']}", ParagraphStyle("QID", parent=sty_qr_lbl, fontSize=12,
                                                            textColor=C_PRIMARY, fontName="Helvetica-Bold"))],
        [Paragraph("Skano për konfirmim", sty_qr_lbl)],
    ]
    qr_tbl = Table(qr_label_data, colWidths=[CONTENT_W * 0.22])
    qr_tbl.setStyle(TableStyle([
        ("ALIGN",         (0, 0), (-1, -1), "CENTER"),
        ("VALIGN",        (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING",    (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("BOX",           (0, 0), (-1, -1), 0.75, C_BORDER),
    ]))

    spacer_w = CONTENT_W - (CONTENT_W * 0.28 + CONTENT_W * 0.28 + CONTENT_W * 0.22)
    bottom_row = Table(
        [[totals_left, Spacer(spacer_w * 0.5, 1), grand_tbl, Spacer(spacer_w * 0.5, 1), qr_tbl]],
        colWidths=[CONTENT_W * 0.28, spacer_w * 0.5, CONTENT_W * 0.28, spacer_w * 0.5, CONTENT_W * 0.22]
    )
    bottom_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    elements.append(bottom_row)

    # ── FOOTER ──
    elements.append(Spacer(1, 0.3 * inch))
    elements.append(HRFlowable(width="100%", thickness=0.5, color=C_BORDER))
    elements.append(Spacer(1, 0.06 * inch))
    elements.append(Paragraph(
        f"Rental 13 · Durrës, Shqipëri · rental13.al · {invoice_number} · "
        f"Gjeneruar: {datetime.now().strftime('%d/%m/%Y %H:%M')}",
        sty_footer
    ))

    # ─── Build & send ────────────────────────────────────────────────────────────
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4,
        leftMargin=MARGIN, rightMargin=MARGIN,
        topMargin=MARGIN, bottomMargin=MARGIN,
        title=f"Rezervim #{reservation['id']}",
        author="Rental 13",
    )
    doc.build(elements)
    buffer.seek(0)

    return send_file(
        buffer,
        as_attachment=True,
        download_name=f"{invoice_number}.pdf",
        mimetype="application/pdf"
    )


# Shto kolonat e reja nese nuk ekzistojne
# ─── KURSI LIVE EUR/ALL ───────────────────────────────────────────────────────

_rate_cache = {"rate": None, "ts": 0}
_FALLBACK_RATE = 109.5   # LEK/EUR — fallback nëse API dështon
_CACHE_TTL     = 600     # 10 minuta


def get_live_eur_all_rate() -> float:
    """Merr kursin live EUR→ALL. Cache 10 min server-side."""
    import time
    now = time.time()
    if _rate_cache["rate"] and now - _rate_cache["ts"] < _CACHE_TTL:
        return _rate_cache["rate"]
    try:
        r = requests.get(
            "https://api.exchangerate-api.com/v4/latest/EUR",
            timeout=5
        )
        r.raise_for_status()
        rate = float(r.json()["rates"]["ALL"])
        _rate_cache["rate"] = rate
        _rate_cache["ts"]   = now
        return rate
    except Exception as e:
        app.logger.warning(f"[ExchangeRate] fallback: {e}")
        return _rate_cache["rate"] or _FALLBACK_RATE


@app.route("/api/exchange-rate")
def api_exchange_rate():
    """Endpoint publik — klienti e thirr për badge live."""
    rate = 100
    return jsonify({"rate": rate, "from": "EUR", "to": "ALL"})


def migrate_reservations():
    try:
        db = get_cars_db()
        cursor = db.cursor()
        migrations = [
            "ALTER TABLE reservations ADD COLUMN pickup_time VARCHAR(10)",
            "ALTER TABLE reservations ADD COLUMN dropoff_time VARCHAR(10)",
            "ALTER TABLE reservations ADD COLUMN pickup_location VARCHAR(255)",
            "ALTER TABLE reservations ADD COLUMN dropoff_location VARCHAR(255)",
            "ALTER TABLE reservations ADD COLUMN total_price DECIMAL(10,2)",
            "ALTER TABLE reservations ADD COLUMN payment_type VARCHAR(20)",
            "ALTER TABLE reservations ADD COLUMN services TEXT",
            "ALTER TABLE reservations ADD COLUMN lang VARCHAR(5)",
            "ALTER TABLE reservations ADD COLUMN driver_age VARCHAR(5) DEFAULT '25'",
        ]
        for sql in migrations:
            try:
                cursor.execute(sql)
                db.commit()
            except Exception:
                pass  # kolona ekziston tashme
        db.close()
    except Exception:
        pass

migrate_reservations()


def migrate_services():
    """Shton kolonën slug te tabela services dhe vendos slug-et për extras ekzistuese."""
    try:
        db = get_cars_db()
        cursor = db.cursor()
        # Shto kolonën slug nëse nuk ekziston
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN slug VARCHAR(50) DEFAULT NULL")
            db.commit()
        except Exception:
            pass  # kolona ekziston tashmë
        # Shto kolonën km_limit nëse nuk ekziston (për shërbimin me km të kufizuar)
        try:
            cursor.execute("ALTER TABLE services ADD COLUMN km_limit INT DEFAULT NULL")
            db.commit()
        except Exception:
            pass
        # Vendos slug-et për shërbimet ekzistuese bazuar në emrin e tyre
        slug_map = [
            (["Km Pa Limit", "Unlimited Km"],                                        "km_unlimited"),
            (["Karrige Fëmijësh", "Sixholi i Fëmijëve", "Sixholi Fëmijëve", "Child Seat"], "childseat"),
            (["Shofer i Dytë", "Second Driver"],                                     "driver2"),
            (["Larje Makine", "Car Wash"],                                           "carwash"),
            (["Kalim Kufiri", "Cross Border"],                                       "crossborder"),
        ]
        for names, slug in slug_map:
            for name in names:
                try:
                    cursor.execute(
                        "UPDATE services SET slug=%s WHERE name=%s AND (slug IS NULL OR slug='')",
                        (slug, name)
                    )
                    db.commit()
                except Exception:
                    pass
        db.close()
    except Exception:
        pass

migrate_services()


# ─── REVIEWS ──────────────────────────────────────────────────────────────────

@app.route("/admin/reviews")
@admin_required
def admin_reviews():
    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("SELECT * FROM reviews ORDER BY created_at DESC")
        reviews  = cursor.fetchall()
        total    = len(reviews)
        approved = sum(1 for r in reviews if r.get("approved", r.get("is_approved", 0)))
        pending  = total - approved
    finally:
        db.close()
    return render_template("admin_reviews.html",
                           reviews=reviews, total=total,
                           approved=approved, pending=pending)


@app.route("/admin/reviews/approve/<int:review_id>")
@admin_required
def admin_approve_review(review_id):
    db = get_cars_db()
    try:
        cursor = db.cursor()
        cursor.execute("UPDATE reviews SET approved=1 WHERE id=%s", (review_id,))
        db.commit()
    finally:
        db.close()
    return redirect(url_for("admin_reviews"))


@app.route("/admin/reviews/reject/<int:review_id>")
@admin_required
def admin_reject_review(review_id):
    db = get_cars_db()
    try:
        cursor = db.cursor()
        cursor.execute("UPDATE reviews SET approved=0 WHERE id=%s", (review_id,))
        db.commit()
    finally:
        db.close()
    return redirect(url_for("admin_reviews"))


@app.route("/admin/reviews/delete/<int:review_id>")
@admin_required
def admin_delete_review(review_id):
    db = get_cars_db()
    try:
        cursor = db.cursor()
        cursor.execute("DELETE FROM reviews WHERE id=%s", (review_id,))
        db.commit()
    finally:
        db.close()
    return redirect(url_for("admin_reviews"))


def migrate_reviews():
    try:
        db = get_cars_db()
        cursor = db.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reviews (
                id         INT AUTO_INCREMENT PRIMARY KEY,
                name       VARCHAR(120) NOT NULL,
                email      VARCHAR(200) DEFAULT NULL,
                stars      TINYINT      NOT NULL DEFAULT 5,
                comment    TEXT         NOT NULL,
                approved   TINYINT(1)   NOT NULL DEFAULT 0,
                created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
                INDEX idx_approved (approved),
                INDEX idx_created  (created_at)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """)
        db.commit()
        # Shto kolonën 'approved' nëse nuk ekziston (tabela e vjetër)
        try:
            cursor.execute("ALTER TABLE reviews ADD COLUMN approved TINYINT(1) NOT NULL DEFAULT 0")
            db.commit()
        except Exception:
            pass
        db.close()
    except Exception:
        pass

migrate_reviews()

@app.route("/superadmin/login", methods=["GET", "POST"])
def superadmin_login():
    sa_user   = os.getenv("SUPERADMIN_USERNAME", "superadmin")
    sa_pass   = os.getenv("SUPERADMIN_PASSWORD", "SuperAdmin2024!")
    totp_secret = os.getenv("SUPERADMIN_TOTP_SECRET", "")

    if request.method == "POST":
        step = request.form.get("step", "credentials")

        # ── STEP 1: username + password ──
        if step == "credentials":
            username = request.form.get("username", "")
            password = request.form.get("password", "")
            if username == sa_user and password == sa_pass:
                # Credentials OK — go to 2FA step
                session["sa_credentials_ok"] = True
                return render_template("superadmin_login.html", step="totp")
            else:
                return render_template("superadmin_login.html",
                    step="credentials", error="Username ose fjalëkalimi i gabuar")

        # ── STEP 2: TOTP code ──
        elif step == "totp":
            if not session.get("sa_credentials_ok"):
                return redirect("/superadmin/login")
            code = request.form.get("totp_code", "").strip().replace(" ", "")
            if not totp_secret:
                return render_template("superadmin_login.html", step="totp",
                    error="TOTP_SECRET nuk është konfiguruar në .env")
            totp = pyotp.TOTP(totp_secret)
            if totp.verify(code, valid_window=1):
                session.pop("sa_credentials_ok", None)
                session["superadmin_logged_in"] = True
                return redirect("/superadmin/dashboard")
            else:
                return render_template("superadmin_login.html", step="totp",
                    error="Kodi i gabuar — provo sërish")

    session.pop("sa_credentials_ok", None)
    return render_template("superadmin_login.html", step="credentials")


@app.route("/superadmin/setup-2fa")
def superadmin_setup_2fa():
    """Show QR code to setup Google Authenticator"""
    totp_secret = os.getenv("SUPERADMIN_TOTP_SECRET", "")
    if not totp_secret:
        return """<h2 style='font-family:monospace;padding:40px'>
        ❌ SUPERADMIN_TOTP_SECRET nuk është vendosur në passw.env!<br><br>
        Shto: <code>SUPERADMIN_TOTP_SECRET=KODIYT</code>
        </h2>"""
    sa_user = os.getenv("SUPERADMIN_USERNAME", "superadmin")
    totp = pyotp.TOTP(totp_secret)
    uri  = totp.provisioning_uri(name=sa_user, issuer_name="Rental13 SuperAdmin")

    import qrcode, io
    qr  = qrcode.make(uri)
    buf = io.BytesIO()
    qr.save(buf, format="PNG")
    buf.seek(0)
    import base64
    qr_b64 = base64.b64encode(buf.getvalue()).decode()

    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8">
<title>Setup 2FA — Rental 13</title>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;700&display=swap" rel="stylesheet">
<style>
  body{{font-family:'JetBrains Mono',monospace;background:#07090f;color:#c8d4e8;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}}
  .box{{background:#0b0d16;border:1px solid #151929;border-radius:12px;padding:40px;max-width:460px;width:90%;text-align:center}}
  .box img{{width:220px;border-radius:12px;border:2px solid #FF6B00;margin:20px 0}}
  h2{{color:#FF6B00;font-size:18px;margin-bottom:8px}}
  p{{color:#3d4466;font-size:12px;line-height:1.7;margin-bottom:12px}}
  .secret{{background:#070910;border:1px solid #1e2130;border-radius:6px;padding:12px;font-size:13px;color:#4db8ff;letter-spacing:2px;word-break:break-all;margin:14px 0}}
  .step{{background:#0f1119;border-left:3px solid #FF6B00;padding:10px 14px;text-align:left;border-radius:0 6px 6px 0;margin:8px 0;font-size:12px;color:#8892a4}}
  .step strong{{color:#fff}}
  a{{color:#FF6B00;font-size:12px;display:block;margin-top:20px;text-decoration:none}}
</style></head>
<body><div class="box">
  <h2>🔐 Setup Google Authenticator</h2>
  <p>Skano QR kodin me Google Authenticator</p>
  <img src="data:image/png;base64,{qr_b64}" alt="QR Code">
  <p>Ose shto manualisht:</p>
  <div class="secret">{totp_secret}</div>
  <div class="step"><strong>Hapi 1:</strong> Hap Google Authenticator</div>
  <div class="step"><strong>Hapi 2:</strong> Shtyp "+" → "Scan QR code"</div>
  <div class="step"><strong>Hapi 3:</strong> Skano kodin sipër</div>
  <div class="step"><strong>Hapi 4:</strong> Hyr në <a href="/superadmin/login" style="display:inline">/superadmin/login</a></div>
  <a href="/superadmin/login">← Kthehu tek Login</a>
</div></body></html>"""
 
 
@app.route("/superadmin/logout")
def superadmin_logout():
    session.pop("superadmin_logged_in", None)
    return redirect("/superadmin/login")
 
 
@app.route("/superadmin/dashboard")
@superadmin_required
def superadmin_dashboard():
    cars_db = get_cars_db()
    users_db = get_users_db()
    try:
        cc = cars_db.cursor(dictionary=True)
        uc = users_db.cursor(dictionary=True)
        _auto_expire_reservations(cc, cars_db)
        cc.execute("SELECT COUNT(*) AS cnt FROM cars")
        total_cars = cc.fetchone()["cnt"]
 
        cc.execute("SELECT COUNT(*) AS cnt FROM cars WHERE status = 'available' OR status IS NULL")
        available_cars = cc.fetchone()["cnt"]
 
        cc.execute("SELECT COUNT(*) AS cnt FROM reservations")
        total_reservations = cc.fetchone()["cnt"]
 
        cc.execute("SELECT 0 AS cnt")
        pending_reservations = cc.fetchone()["cnt"]
 
        cc.execute("SELECT COALESCE(SUM(total_price), 0) AS rev FROM reservations WHERE status IN ('paid','cash','confirmed')")
        total_revenue = cc.fetchone()["rev"] or 0
 
        uc.execute("SELECT COUNT(*) AS cnt FROM users")
        total_users = uc.fetchone()["cnt"]
 
        # Monthly revenue last 6 months
        cc.execute("""
            SELECT DATE_FORMAT(start_date, '%Y-%m') AS month,
                   COALESCE(SUM(total_price), 0) AS revenue,
                   COUNT(*) AS count
            FROM reservations
            WHERE start_date >= DATE_SUB(NOW(), INTERVAL 6 MONTH)
            GROUP BY month ORDER BY month ASC
        """)
        monthly_data = cc.fetchall()
 
        # Car status breakdown
        cc.execute("""
            SELECT COALESCE(status, 'available') AS status, COUNT(*) AS cnt
            FROM cars GROUP BY status
        """)
        car_status = cc.fetchall()
 
        # Recent reservations
        cc.execute("""
            SELECT r.id, r.first_name, r.last_name, r.start_date, r.end_date,
                   r.total_price, r.status, c.brand, c.model
            FROM reservations r
            JOIN cars c ON r.car_id = c.id
            ORDER BY r.id DESC LIMIT 8
        """)
        recent_reservations = cc.fetchall()
 
        # Top cars
        cc.execute("""
            SELECT c.brand, c.model, COUNT(r.id) AS bookings,
                   COALESCE(SUM(r.total_price), 0) AS revenue
            FROM cars c
            LEFT JOIN reservations r ON c.id = r.car_id
            GROUP BY c.id ORDER BY bookings DESC LIMIT 5
        """)
        top_cars = cc.fetchall()
 
    finally:
        cars_db.close()
        users_db.close()
 
    return render_template("superadmin_dashboard.html",
        total_cars=total_cars,
        available_cars=available_cars,
        total_reservations=total_reservations,
        pending_reservations=pending_reservations,
        pending_res=pending_reservations,
        total_revenue=total_revenue,
        total_users=total_users,
        monthly_data=monthly_data,
        car_status=car_status,
        recent_reservations=recent_reservations,
        top_cars=top_cars
    )
 
 

 
 

 
 

 
 
@app.route("/superadmin/fleet")
@superadmin_required
def superadmin_fleet():
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("""
            SELECT ca.*, 
                COUNT(r.id) AS total_bookings,
                COALESCE(SUM(r.total_price), 0) AS total_revenue,
                MAX(r.end_date) AS last_rented
            FROM cars ca
            LEFT JOIN reservations r ON ca.id = r.car_id
            GROUP BY ca.id ORDER BY ca.id DESC
        """)
        cars = c.fetchall()
    finally:
        db.close()
    for car in cars:
        car["effective_price"] = get_effective_price(car)
    return render_template("superadmin_fleet.html", cars=cars, rate=100)
 
 
@app.route("/superadmin/fleet/edit/<int:car_id>", methods=["GET", "POST"])
@superadmin_required
def superadmin_edit_car(car_id):
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        if request.method == "POST":
            brand        = request.form["brand"]
            model        = request.form["model"]
            year         = request.form["year"]
            # HTML dërgon LEK, DB ruan EUR (LEK/100)
            price_lek    = float(request.form.get("price_per_day", 0))
            price_eur    = round(price_lek / 100, 2)
            transmission = request.form["transmission"]
            fuel         = request.form["fuel"]
            seats        = request.form.get("seats", 5)
            status       = request.form.get("status", "available")
            plate        = request.form.get("plate", "").strip().upper()

            # Fotot ekzistuese
            c.execute("SELECT photos FROM cars WHERE id=%s", (car_id,))
            row = c.fetchone()
            existing = row["photos"].split(",") if row and row["photos"] else []

            # Fshi fotot e shënuara
            for ph in request.form.getlist("delete_photos"):
                ph = ph.strip()
                if ph in existing:
                    existing.remove(ph)
                    try:
                        fp = os.path.join(app.config["UPLOAD_FOLDER"], ph)
                        if os.path.exists(fp): os.remove(fp)
                    except: pass

            # Shto foto të reja
            new_photos = []
            for file in request.files.getlist("photos"):
                if file and file.filename and allowed_file(file.filename):
                    fname = secure_filename(file.filename)
                    ts    = datetime.now().strftime("%Y%m%d_%H%M%S")
                    name, ext = os.path.splitext(fname)
                    ufname = f"{name}_{ts}_{car_id}{ext}"
                    file.save(os.path.join(app.config["UPLOAD_FOLDER"], ufname))
                    new_photos.append(ufname)

            photos_str = ",".join(existing + new_photos) or None

            # Siguro kolona
            for col, typ in [("plate","VARCHAR(30)"), ("seasonal_price","DECIMAL(10,2)")]:
                try:
                    c.execute(f"ALTER TABLE cars ADD COLUMN {col} {typ} DEFAULT NULL")
                    db.commit()
                except: pass

            c.execute("""
                UPDATE cars SET brand=%s, model=%s, year=%s, price_per_day=%s,
                transmission=%s, fuel=%s, seats=%s, status=%s, plate=%s, photos=%s
                WHERE id=%s
            """, (brand, model, year, price_eur, transmission, fuel, seats,
                  status, plate or None, photos_str, car_id))
            db.commit()
            flash("✅ Makina u përditësua me sukses!", "success")
            return redirect("/superadmin/fleet")

        c.execute("SELECT * FROM cars WHERE id = %s", (car_id,))
        car = c.fetchone()
    finally:
        db.close()
    return render_template("superadmin_edit_car.html", car=car)
 
 
@app.route("/superadmin/fleet/delete/<int:car_id>", methods=["POST"])
@superadmin_required
def superadmin_delete_car(car_id):
    db = get_cars_db()
    try:
        cur = db.cursor(dictionary=True)
        cur.execute(
            "SELECT COUNT(*) AS cnt FROM reservations WHERE car_id=%s AND status IN ('paid','cash')",
            (car_id,)
        )
        if cur.fetchone()["cnt"] > 0:
            flash("⛔ Kjo makinë ka rezervime aktive dhe nuk mund të fshihet.", "error")
            return redirect("/superadmin/fleet")
        cur.execute("DELETE FROM cars WHERE id = %s", (car_id,))
        db.commit()
        flash("✅ Makina u fshi me sukses.", "success")
    finally:
        db.close()
    return redirect("/superadmin/fleet")
 
 


@app.route("/superadmin/reservations/import-csv", methods=["GET", "POST"])
@superadmin_required
def superadmin_import_csv():
    if request.method == "GET":
        return render_template("superadmin_import_csv.html")

    f = request.files.get("file")
    if not f or f.filename == "":
        flash("Zgjidh një file CSV ose Excel!", "error")
        return redirect("/superadmin/reservations/import-csv")

    filename = f.filename.lower()
    rows = []

    try:
        if filename.endswith(".csv"):
            import csv, io as _io
            content_bytes = f.read().decode("utf-8-sig")
            reader = csv.DictReader(_io.StringIO(content_bytes))
            rows = list(reader)
        elif filename.endswith((".xlsx", ".xls")):
            import openpyxl, io as _io
            wb = openpyxl.load_workbook(_io.BytesIO(f.read()), data_only=True)
            ws = wb.active
            headers = [str(cell.value).strip() if cell.value else "" for cell in ws[1]]
            for row in ws.iter_rows(min_row=2, values_only=True):
                if any(v is not None for v in row):
                    rows.append(dict(zip(headers, row)))
        else:
            flash("Format i pasupportuar. Përdor CSV ose XLSX.", "error")
            return redirect("/superadmin/reservations/import-csv")
    except Exception as e:
        flash(f"Gabim gjatë leximit të file: {e}", "error")
        return redirect("/superadmin/reservations/import-csv")

    if not rows:
        flash("File është bosh!", "error")
        return redirect("/superadmin/reservations/import-csv")

    db = get_cars_db()
    imported = 0
    errors = []

    try:
        c = db.cursor(dictionary=True)
        for i, row in enumerate(rows, 1):
            try:
                def g(key, default=""):
                    for k in row:
                        if k and k.strip().lower() == key.lower():
                            v = row[k]
                            return str(v).strip() if v is not None else default
                    return default

                car_id     = g("car_id") or g("car id") or g("makina_id")
                first_name = g("first_name") or g("emri") or g("first name")
                last_name  = g("last_name") or g("mbiemri") or g("last name")
                phone      = g("phone") or g("telefon")
                email      = g("email")
                license_nr = g("license_number") or g("patente") or g("license number")
                driver_age = g("driver_age") or g("mosha") or "25"
                start_date = g("start_date") or g("fillimi") or g("start date")
                end_date   = g("end_date") or g("mbarimi") or g("end date")
                pickup_loc = g("pickup_location") or g("marrja") or g("pickup location")
                dropoff_loc= g("dropoff_location") or g("dorezimi") or g("dropoff location")
                pickup_time= g("pickup_time") or g("ora_marrjes") or ""
                dropoff_time=g("dropoff_time") or g("ora_dorezimit") or ""
                status     = g("status") or "confirmed"
                total_price= g("total_price") or g("totali") or "0"
                notes      = g("notes") or g("shenime") or ""

                if not car_id or not first_name or not start_date or not end_date:
                    errors.append(f"Rreshti {i}: mungojnë car_id, emri ose datat")
                    continue

                # Konverto datat
                from datetime import datetime as _dt
                for fmt in ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"]:
                    try:
                        start_date = _dt.strptime(start_date, fmt).strftime("%Y-%m-%d")
                        break
                    except: pass
                for fmt in ["%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"]:
                    try:
                        end_date = _dt.strptime(end_date, fmt).strftime("%Y-%m-%d")
                        break
                    except: pass

                try:
                    total_price = float(str(total_price).replace(",", "."))
                except:
                    total_price = 0

                c.execute("""
                    INSERT INTO reservations
                    (car_id, first_name, last_name, phone, email, license_number, driver_age,
                     start_date, end_date, pickup_location, dropoff_location,
                     pickup_time, dropoff_time, status, total_price, notes, lang)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'sq')
                """, (car_id, first_name, last_name, phone, email, license_nr, driver_age,
                      start_date, end_date, pickup_loc, dropoff_loc,
                      pickup_time, dropoff_time, status, total_price, notes))
                imported += 1
            except Exception as e:
                errors.append(f"Rreshti {i}: {e}")

        db.commit()
    finally:
        db.close()

    if imported:
        flash(f"✅ U importuan {imported} rezervime me sukses!", "success")
    if errors:
        for err in errors[:5]:
            flash(f"⚠️ {err}", "error")

    return redirect("/superadmin/reservations")

@app.route("/superadmin/reservations")
@superadmin_required
def superadmin_reservations():
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        _auto_expire_reservations(c, db)
        status_filter = request.args.get("status", "")
        search = request.args.get("search", "")
        query = """
            SELECT r.*, c.brand, c.model, c.photos, c.plate
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.status IN ('paid','cash','confirmed')
        """
        params = []
        if status_filter:
            query += " AND r.status = %s"
            params.append(status_filter)
        if search:
            query += " AND (r.first_name LIKE %s OR r.last_name LIKE %s OR r.phone LIKE %s)"
            params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
        query += " ORDER BY r.id DESC"
        c.execute(query, params)
        reservations = c.fetchall()
        for r in reservations:
            r["is_seasonal"] = get_seasonal_rule(r.get("start_date")) is not None
    finally:
        db.close()
    return render_template("superadmin_reservations.html",
        reservations=reservations, status_filter=status_filter, search=search)
 
 
@app.route("/superadmin/reservation/<int:reservation_id>")
@superadmin_required
def superadmin_reservation_detail(reservation_id):
    import json as _json
    from datetime import date as _date

    db = get_cars_db()
    try:
        cursor = db.cursor(dictionary=True)
        cursor.execute("""
            SELECT r.*, c.brand, c.model, c.photos, c.price_per_day
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.id = %s
        """, (reservation_id,))
        reservation = cursor.fetchone()
    finally:
        db.close()

    if not reservation:
        return redirect("/superadmin/reservations")

    EXTRA_NAMES = {
        "km pa limit","unlimited km","shofer i dytë","second driver",
        "sixholi i fëmijëve","child seat","karrige fëmijësh",
        "larje makine","car wash","kalim kufiri","cross border",
    }

    raw = reservation.get("services")
    reservation["services_parsed"] = []
    if raw and raw not in ("[]","null","",None):
        try:
            reservation["services_parsed"] = [
                s for s in _json.loads(raw)
                if s.get("name","").lower() not in EXTRA_NAMES
            ]
        except Exception:
            pass

    raw_ext = reservation.get("extras")
    extras_parsed = {}
    if raw_ext and raw_ext not in ("null","",None):
        try:
            extras_parsed = _json.loads(raw_ext) if isinstance(raw_ext, str) else (raw_ext or {})
        except Exception:
            pass

    if not extras_parsed and raw and raw not in ("[]","null","",None):
        try:
            for s in _json.loads(raw):
                nm = s.get("name","").lower()
                if "km pa limit" in nm or "unlimited km" in nm:
                    extras_parsed["km_option"] = "unlimited"
                elif "shofer" in nm or "second driver" in nm:
                    extras_parsed["driver2"] = True
                elif "karrige" in nm or "sixholi" in nm or "child seat" in nm:
                    extras_parsed["childseat"] = True
                elif "larje" in nm or "car wash" in nm:
                    extras_parsed["carwash"] = True
                elif "kalim" in nm or "cross border" in nm:
                    extras_parsed["crossborder"] = True
        except Exception:
            pass

    start = reservation["start_date"]
    end   = reservation["end_date"]
    if hasattr(start,"date"): start = start.date()
    if hasattr(end,"date"):   end   = end.date()
    days      = max((end - start).days, 1)
    car_total = get_effective_price(reservation) * days * 100
    svc_total = sum(float(s.get("total",0)) for s in reservation["services_parsed"]) * 100

    km_svc    = get_service_by_names(["Km Pa Limit","Unlimited Km"])
    drv2_svc  = get_service_by_names(["Shofer i Dytë","Second Driver"])
    child_svc = get_service_by_names(["Sixholi i Fëmijëve","Child Seat","Karrige Fëmijësh"])
    cw_svc    = get_service_by_names(["Larje Makine","Car Wash"])
    cb_svc    = get_service_by_names(["Kalim Kufiri","Cross Border"])

    KM_P = float(km_svc["price"])    * 100 if km_svc    and km_svc.get("price")    else 550.0
    D2_P = float(drv2_svc["price"])  * 100 if drv2_svc  and drv2_svc.get("price")  else 4400.0
    CH_P = float(child_svc["price"]) * 100 if child_svc and child_svc.get("price") else 500.0
    CW_P = float(cw_svc["price"])    * 100 if cw_svc    and cw_svc.get("price")    else 1000.0
    CB_P = float(cb_svc["price"])    * 100 if cb_svc    and cb_svc.get("price")    else 4000.0

    extras_display = []
    if extras_parsed.get("km_option") == "unlimited":
        extras_display.append({"name":"Km Pa Limit",      "price":KM_P,"days":days,"total":KM_P*days,"per_day":True})
    if extras_parsed.get("driver2"):
        extras_display.append({"name":"Shofer i Dytë",    "price":D2_P,"days":1,  "total":D2_P,      "per_day":False})
    if extras_parsed.get("childseat"):
        extras_display.append({"name":"Karrige Fëmijësh", "price":CH_P,"days":days,"total":CH_P*days,"per_day":True})
    if extras_parsed.get("carwash"):
        extras_display.append({"name":"Larje Makine",     "price":CW_P,"days":1,  "total":CW_P,      "per_day":False})
    if extras_parsed.get("crossborder"):
        extras_display.append({"name":"Kalim Kufiri",     "price":CB_P,"days":1,  "total":CB_P,      "per_day":False})

    loc_fee    = float(extras_parsed.get("location_fee", 0))
    ext_total  = sum(e["total"] for e in extras_display)
    if reservation.get("total_price"):
        try:
            grand_total = float(reservation["total_price"])
            if 0 < grand_total < 1000:
                grand_total *= 100
        except Exception:
            grand_total = car_total + svc_total + ext_total + loc_fee
    else:
        grand_total = car_total + svc_total + ext_total + loc_fee

    pt = reservation.get("payment_type") or ""

    return render_template(
        "superadmin_reservation_detail.html",
        r=reservation,
        days=days,
        car_total=car_total,
        svc_total=svc_total,
        extras_display=extras_display,
        extras_parsed=extras_parsed,
        ext_total=ext_total,
        loc_fee=loc_fee,
        grand_total=grand_total,
        payment_type=pt,
        payment_label={"deposit":"Depozitë 15%","full":"E Plotë","cash":"Cash"}.get(pt, pt or "—"),
        rate=100,
    )


@app.route("/superadmin/reservations/update/<int:res_id>", methods=["POST"])
@superadmin_required
def superadmin_update_reservation(res_id):
    new_status = request.form.get("status")
    db = get_cars_db()
    try:
        c = db.cursor()
        c.execute("UPDATE reservations SET status = %s WHERE id = %s", (new_status, res_id))
        db.commit()
    finally:
        db.close()
    return redirect("/superadmin/reservations")


@app.route("/superadmin/reservation/<int:res_id>/update", methods=["POST"])
@superadmin_required
def superadmin_reservation_update_full(res_id):
    """Update i plotë i rezervimit nga faqja e detajeve."""
    first_name       = request.form.get("first_name", "").strip()
    last_name        = request.form.get("last_name", "").strip()
    phone            = request.form.get("phone", "").strip()
    email            = request.form.get("email", "").strip()
    license_number   = request.form.get("license_number", "").strip()
    driver_age       = request.form.get("driver_age", "").strip()
    start_date       = request.form.get("start_date", "")
    end_date         = request.form.get("end_date", "")
    pickup_location  = request.form.get("pickup_location", "").strip()
    dropoff_location = request.form.get("dropoff_location", "").strip()
    pickup_time      = request.form.get("pickup_time", "").strip()
    dropoff_time     = request.form.get("dropoff_time", "").strip()
    status           = request.form.get("status", "pending")
    payment_type     = request.form.get("payment_type", "")
    manual_total     = request.form.get("manual_total", "").strip()
    notes            = request.form.get("notes", "").strip()

    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        for col, typ in [("notes", "TEXT"), ("payment_type", "VARCHAR(20)")]:
            try:
                c.execute(f"ALTER TABLE reservations ADD COLUMN {col} {typ}")
                db.commit()
            except Exception:
                pass

        fields = {
            "first_name":       first_name,
            "last_name":        last_name,
            "phone":            phone,
            "email":            email,
            "license_number":   license_number,
            "driver_age":       driver_age or None,
            "start_date":       start_date,
            "end_date":         end_date,
            "pickup_location":  pickup_location,
            "dropoff_location": dropoff_location,
            "pickup_time":      pickup_time,
            "dropoff_time":     dropoff_time,
            "status":           status,
            "payment_type":     payment_type,
            "notes":            notes,
        }
        if manual_total:
            try:
                fields["total_price"] = float(manual_total)
            except ValueError:
                pass

        set_clause = ", ".join(f"{k}=%s" for k in fields)
        values = list(fields.values()) + [res_id]
        c.execute(f"UPDATE reservations SET {set_clause} WHERE id=%s", values)
        db.commit()
        flash(f"Rezervimi #{res_id} u përditësua me sukses!", "success")
    except Exception as e:
        flash(f"Gabim gjatë përditësimit: {e}", "error")
    finally:
        db.close()

    return redirect(f"/superadmin/reservation/{res_id}")


@app.route("/superadmin/statistics")
@superadmin_required
def superadmin_statistics():
    db = get_cars_db()
    users_db = get_users_db()
    try:
        c = db.cursor(dictionary=True)
        uc = users_db.cursor(dictionary=True)
 
        # Revenue by month (12 months)
        c.execute("""
            SELECT DATE_FORMAT(start_date, '%Y-%m') AS month,
                   COALESCE(SUM(total_price), 0) AS revenue,
                   COUNT(*) AS bookings
            FROM reservations
            WHERE start_date >= DATE_SUB(NOW(), INTERVAL 12 MONTH)
            GROUP BY month ORDER BY month ASC
        """)
        monthly = c.fetchall()
 
        # Top 5 most rented cars
        c.execute("""
            SELECT c.brand, c.model, COUNT(r.id) AS bookings,
                   COALESCE(SUM(r.total_price), 0) AS revenue
            FROM cars c LEFT JOIN reservations r ON c.id = r.car_id
            GROUP BY c.id ORDER BY bookings DESC LIMIT 5
        """)
        top_cars = c.fetchall()
 
        # Reservation status breakdown
        c.execute("""
            SELECT COALESCE(status, 'pending') AS status, COUNT(*) AS cnt
            FROM reservations GROUP BY status
        """)
        status_breakdown = c.fetchall()
 
        # Busiest months
        c.execute("""
            SELECT MONTH(start_date) AS month_num,
                   MONTHNAME(start_date) AS month_name,
                   COUNT(*) AS bookings
            FROM reservations
            GROUP BY month_num, month_name ORDER BY bookings DESC LIMIT 6
        """)
        busiest_months = c.fetchall()
 
        # User registrations per month
        try:
            uc.execute("""
                SELECT DATE_FORMAT(created_at, '%Y-%m') AS month, COUNT(*) AS cnt
                FROM users
                WHERE created_at >= DATE_SUB(NOW(), INTERVAL 6 MONTH)
                GROUP BY month ORDER BY month ASC
            """)
            user_growth = uc.fetchall()
        except:
            user_growth = []
 
        # Summary totals
        c.execute("SELECT COALESCE(SUM(total_price), 0) AS total FROM reservations WHERE status IN ('paid','cash','confirmed')")
        grand_total = c.fetchone()["total"] or 0
 
        c.execute("SELECT COUNT(*) AS cnt FROM reservations")
        grand_bookings = c.fetchone()["cnt"]
 
        avg_value = round(float(grand_total) / grand_bookings, 2) if grand_bookings > 0 else 0
 
    finally:
        db.close()
        users_db.close()
 
    return render_template("superadmin_statistics.html",
        monthly=monthly,
        top_cars=top_cars,
        status_breakdown=status_breakdown,
        busiest_months=busiest_months,
        user_growth=user_growth,
        grand_total=grand_total,
        grand_bookings=grand_bookings,
        avg_value=avg_value
    )
 
 
@app.route("/superadmin/finance")
@superadmin_required
def superadmin_finance():
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("""
            SELECT r.id, r.first_name, r.last_name, r.start_date, r.end_date,
                   r.total_price, r.payment_type, r.status, c.brand, c.model
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.status IN ('paid','cash','confirmed','cancelled')
            ORDER BY r.id DESC
        """)
        payments = c.fetchall()
    finally:
        db.close()

    def to_lek(v):
        v = float(v or 0)
        if v <= 0:  return 0
        return round(v / 100)  # total_price ruhet si LEK×100 në DB

    paid_total = cancelled_total = 0
    for p in payments:
        lek = to_lek(p.get("total_price"))
        p["total_price_lek"] = lek
        p["total_price"] = lek  # override për template
        if p["status"] in ("paid", "cash", "confirmed"):
            paid_total += lek
        elif p["status"] == "cancelled":
            cancelled_total += lek

    return render_template("superadmin_finance.html",
        payments=payments,
        paid_total=paid_total,
        pending_total=0,
        cancelled_total=cancelled_total,
        rate=1
    )
 
 
@app.route("/superadmin/settings", methods=["GET", "POST"])
@superadmin_required
def superadmin_settings():
    if request.method == "POST":
        # Save settings to env or DB as needed
        flash("Cilësimet u ruajtën!", "success")
        return redirect("/superadmin/settings")
    return render_template("superadmin_settings.html")
 
 
 
# ─── SUPERADMIN ADD CAR ───────────────────────────────────────────────────────
 
@app.route("/superadmin/fleet/add", methods=["GET", "POST"])
@superadmin_required
def superadmin_add_car():
    if request.method == "POST":
        brand        = request.form["brand"]
        model        = request.form["model"]
        year         = request.form["year"]
        price        = request.form["price_per_day"]
        transmission = request.form["transmission"]
        fuel         = request.form["fuel"]
        seats        = request.form["seats"]
        status       = request.form.get("status", "available")
 
        photo_filenames = []
        for file in request.files.getlist('photos'):
            if file and file.filename != '' and allowed_file(file.filename):
                filename = secure_filename(file.filename)
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                name, ext = os.path.splitext(filename)
                unique_filename = f"{name}_{timestamp}{ext}"
                file.save(os.path.join(app.config['UPLOAD_FOLDER'], unique_filename))
                photo_filenames.append(unique_filename)
 
        photos_str = ','.join(photo_filenames) if photo_filenames else None
 
        db = get_cars_db()
        try:
            c = db.cursor()
            c.execute("""
                INSERT INTO cars (brand, model, year, price_per_day, transmission, fuel, seats, status, photos)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (brand, model, year, price, transmission, fuel, seats, status, photos_str))
            db.commit()
        finally:
            db.close()
 
        return redirect("/superadmin/fleet")
 
    return render_template("superadmin_add_car.html")
 
 
# ─── SUPER ADMIN EXTRA ────────────────────────────────────────────────────────
 
@app.route("/superadmin/finance/export-csv")
@superadmin_required
def superadmin_export_csv():
    import csv
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("""
            SELECT r.id, r.first_name, r.last_name, r.phone,
                   r.start_date, r.end_date, r.total_price, r.payment_type, r.status,
                   c.brand, c.model
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.status IN ('paid','cash','confirmed','cancelled')
            ORDER BY r.id DESC
        """)
        rows = c.fetchall()
    finally:
        db.close()

    def _lek(v):
        v = float(v or 0)
        if v <= 0: return 0
        return round(v / 100)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID","Emri","Mbiemri","Telefoni","Fillimi","Mbarimi","Totali (LEK)","Lloji Pagese","Statusi","Marka","Modeli"])
    for r in rows:
        writer.writerow([r["id"], r["first_name"], r["last_name"], r["phone"],
                         r["start_date"], r["end_date"], _lek(r["total_price"]),
                         r.get("payment_type",""), r["status"], r["brand"], r["model"]])
    output.seek(0)
    from flask import Response
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment;filename=ekorent_rezervimet.csv"}
    )
 
 
@app.route("/superadmin/calendar")
@superadmin_required
def superadmin_calendar():
    db = get_cars_db()
    from datetime import date as _d
    try:
        c = db.cursor(dictionary=True)
        today = _d.today().strftime("%Y-%m-%d")
        _auto_expire_reservations(c, db)
        c.execute("SELECT COUNT(*) AS cnt FROM reservations WHERE status IN ('paid','cash','confirmed')")
        total_reservations = c.fetchone()["cnt"]
        c.execute("SELECT COUNT(*) AS cnt FROM reservations WHERE status IN ('paid','cash','confirmed') AND start_date <= %s AND end_date >= %s", (today, today))
        active_now = c.fetchone()["cnt"]
        c.execute("SELECT COUNT(DISTINCT car_id) AS cnt FROM reservations WHERE status IN ('paid','cash','confirmed') AND start_date <= %s AND end_date >= %s", (today, today))
        active_cars = c.fetchone()["cnt"]
    finally:
        db.close()
    return render_template("superadmin_calendar.html",
        total_reservations=total_reservations,
        active_now=active_now,
        active_cars=active_cars)
 
 
@app.route("/superadmin/calendar-data")
@superadmin_required
def superadmin_calendar_data():
    from datetime import date as _d
    conn = get_cars_db()
    cursor = conn.cursor(dictionary=True)
    # Auto-expire rezervimet e skaduara
    _auto_expire_reservations(cursor, conn)
    today_str = _d.today().strftime("%Y-%m-%d")
    cursor.execute("""
        SELECT r.start_date, r.end_date, r.first_name, r.last_name,
               r.phone, r.pickup_time, r.dropoff_time,
               r.pickup_location, r.dropoff_location,
               r.status, c.brand, c.model, c.plate
        FROM reservations r JOIN cars c ON r.car_id = c.id
        WHERE r.status IN ('paid','cash')
        AND r.end_date >= %s
        ORDER BY r.start_date
    """, (today_str,))
    reservations = cursor.fetchall()
    cursor.close()
    conn.close()
 
    colors = {
        "paid": "#00d4aa", "confirmed": "#6c63ff",
        "pending": "#ffd93d", "cancelled": "#ff6b6b",
        "cash": "#FF6B00"
    }
    events = []
    for r in reservations:
        status = r.get("status") or "pending"
        events.append({
            "title": f"{r['brand']} {r['model']} — {r['first_name']} {r['last_name']}",
            "start": r["start_date"].strftime("%Y-%m-%d"),
            "end": r["end_date"].strftime("%Y-%m-%d"),
            "backgroundColor": colors.get(status, "#8892a4"),
            "borderColor": colors.get(status, "#8892a4"),
            "extendedProps": {
                "car": f"{r['brand']} {r['model']}",
                "plate": r.get("plate") or "",
                "name": f"{r['first_name']} {r['last_name']}",
                "phone": r["phone"],
                "pickup_location":  r.get("pickup_location") or "—",
                "dropoff_location": r.get("dropoff_location") or "—",
                "pickup_time":      r.get("pickup_time") or "",
                "dropoff_time":     r.get("dropoff_time") or "",
                "status": status,
                "is_seasonal": get_seasonal_rule(r["start_date"]) is not None
            }
        })
    return jsonify(events)
 


@app.route("/superadmin/api/pending-count")
@superadmin_required
def superadmin_pending_count():
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("SELECT 0 AS cnt")
        count = c.fetchone()["cnt"]
    finally:
        db.close()
    return jsonify({"count": count})


@app.route("/superadmin/notifications")
@superadmin_required
def superadmin_notifications():
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("""
            SELECT r.*, c.brand, c.model, c.plate
            FROM reservations r JOIN cars c ON r.car_id = c.id
            WHERE r.status IN ('paid', 'cash', 'confirmed', 'cancelled')
            ORDER BY r.id DESC LIMIT 100
        """)
        notifications = c.fetchall()
    finally:
        db.close()
    return render_template("superadmin_notifications.html", notifications=notifications)


@app.route("/superadmin/notifications/poll")
@superadmin_required
def superadmin_notifications_poll():
    """Kthen max reservation id për auto-refresh detection."""
    db = get_cars_db()
    try:
        c = db.cursor()
        c.execute("SELECT COALESCE(MAX(id),0) FROM reservations WHERE status IN ('paid','cash','confirmed','cancelled')")
        max_id = c.fetchone()[0]
    finally:
        db.close()
    return jsonify({"max_id": max_id})


@app.route("/superadmin/logs")
@superadmin_required
def superadmin_logs():
    # Basic log from DB if exists, else empty
    logs = []
    try:
        db = get_cars_db()
        c = db.cursor(dictionary=True)
        c.execute("""
            SELECT 'RESERVATION' as action, 'system' as user,
                   CONCAT(first_name,' ',last_name,' - ',brand,' ',model) as detail,
                   start_date as timestamp
            FROM reservations r JOIN cars c ON r.car_id=c.id
            ORDER BY r.id DESC LIMIT 30
        """)
        logs = c.fetchall()
        db.close()
    except:
        pass
    return render_template("superadmin_logs.html", logs=logs)




# ─── SUPERADMIN SEASONAL PRICING ─────────────────────────────────────────────

@app.route("/superadmin/seasonal-pricing", methods=["GET", "POST"])
@superadmin_required
def superadmin_seasonal_pricing():
    from datetime import date as _d
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)

        # Siguro tabelën seasonal_rules dhe kolonën seasonal_price në cars
        try:
            c.execute("""
                CREATE TABLE IF NOT EXISTS seasonal_rules (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(100) DEFAULT 'Sezon',
                    start_month TINYINT NOT NULL,
                    start_day   TINYINT NOT NULL,
                    end_month   TINYINT NOT NULL,
                    end_day     TINYINT NOT NULL,
                    multiplier  DECIMAL(4,2) DEFAULT 1.30,
                    is_active   TINYINT(1)   DEFAULT 1
                )
            """)
            db.commit()
        except:
            pass
        try:
            c.execute("ALTER TABLE cars ADD COLUMN seasonal_price DECIMAL(10,2) DEFAULT NULL")
            db.commit()
        except:
            pass

        # Shto rregull të ri sezonal
        if request.method == "POST":
            action = request.form.get("action", "")

            if action == "update_car_prices":
                # Ruaj çmimet e të gjitha makinave (normal + sezonal)
                car_ids = request.form.getlist("car_id")
                for cid in car_ids:
                    normal_lek   = request.form.get(f"normal_{cid}", "")
                    seasonal_lek = request.form.get(f"seasonal_{cid}", "")
                    if normal_lek:
                        normal_eur = round(float(normal_lek) / 100, 2)
                        c.execute("UPDATE cars SET price_per_day=%s WHERE id=%s", (normal_eur, int(cid)))
                    if seasonal_lek:
                        seas_eur = round(float(seasonal_lek) / 100, 2)
                        c.execute("UPDATE cars SET seasonal_price=%s WHERE id=%s", (seas_eur, int(cid)))
                    elif normal_lek:
                        c.execute("UPDATE cars SET seasonal_price=NULL WHERE id=%s", (int(cid),))
                db.commit()
                flash("✅ Çmimet u ruajtën me sukses!", "success")

            elif action == "update_car_price":
                # Ruaj çmimin e një makine (modal)
                cid          = int(request.form.get("car_id", 0))
                normal_lek   = request.form.get("normal_lek", "")
                seasonal_lek = request.form.get("seasonal_lek", "")
                if cid and normal_lek:
                    c.execute("UPDATE cars SET price_per_day=%s WHERE id=%s", (round(float(normal_lek)/100,2), cid))
                if cid and seasonal_lek:
                    c.execute("UPDATE cars SET seasonal_price=%s WHERE id=%s", (round(float(seasonal_lek)/100,2), cid))
                elif cid and normal_lek:
                    c.execute("UPDATE cars SET seasonal_price=NULL WHERE id=%s", (cid,))
                if cid:
                    db.commit()
                    flash("✅ Çmimi i makinës u përditësua!", "success")

            elif action == "add_rule":
                name       = request.form.get("name", "Sezon")
                start_m    = int(request.form.get("start_month", 6))
                start_d    = int(request.form.get("start_day",   1))
                end_m      = int(request.form.get("end_month",   9))
                end_d      = int(request.form.get("end_day",    30))
                multiplier = float(request.form.get("multiplier", 1.30))
                c.execute("""
                    INSERT INTO seasonal_rules
                        (name, start_month, start_day, end_month, end_day, multiplier, is_active)
                    VALUES (%s,%s,%s,%s,%s,%s,1)
                """, (name, start_m, start_d, end_m, end_d, multiplier))
                db.commit()
                flash("✅ Sezoni u shtua me sukses!", "success")

            elif action == "delete_rule":
                rule_id = int(request.form.get("rule_id", 0))
                c.execute("DELETE FROM seasonal_rules WHERE id=%s", (rule_id,))
                db.commit()
                flash("🗑️ Sezoni u fshi.", "success")

            elif action == "toggle_rule":
                rule_id = int(request.form.get("rule_id", 0))
                c.execute("UPDATE seasonal_rules SET is_active = 1 - is_active WHERE id=%s", (rule_id,))
                db.commit()

            elif action == "update_rule":
                rule_id    = int(request.form.get("rule_id", 0))
                name       = request.form.get("name", "Sezon")
                start_m    = int(request.form.get("start_month", 6))
                start_d    = int(request.form.get("start_day",   1))
                end_m      = int(request.form.get("end_month",   9))
                end_d      = int(request.form.get("end_day",    30))
                multiplier = float(request.form.get("multiplier", 1.30))
                c.execute("""
                    UPDATE seasonal_rules
                    SET name=%s, start_month=%s, start_day=%s,
                        end_month=%s, end_day=%s, multiplier=%s
                    WHERE id=%s
                """, (name, start_m, start_d, end_m, end_d, multiplier, rule_id))
                db.commit()
                flash("✅ Sezoni u përditësua!", "success")

            return redirect("/superadmin/seasonal-pricing")

        # GET — merr rregullat dhe makinat
        c.execute("SELECT * FROM seasonal_rules ORDER BY start_month, start_day")
        rules = c.fetchall()

        c.execute("SELECT id, brand, model, year, plate, price_per_day, seasonal_price, photos FROM cars ORDER BY brand, model")
        cars_raw = c.fetchall()

        today = _d.today()
        active_rule = get_seasonal_rule(today)
        cars = []
        for car in cars_raw:
            car = dict(car)
            car["price_per_day_lek"]  = round(float(car["price_per_day"]  or 0) * 100)
            car["seasonal_price_lek"] = round(float(car["seasonal_price"] or 0) * 100) if car["seasonal_price"] else None
            cars.append(car)

        months = ["","Jan","Shk","Mar","Pri","Maj","Qer","Kor","Gus","Sht","Tet","Nën","Dhj"]

    finally:
        db.close()

    return render_template("superadmin_seasonal_pricing.html",
        rules=rules, cars=cars, active_rule=active_rule, months=months)



def calc_days_with_time(start_date, end_date, pickup_time=None, dropoff_time=None):
    """
    Llogarit numrin e ditëve duke marrë parasysh orën e marrjes dhe kthimit.
    Nëse dropoff_time > pickup_time → ditë shtesë.
    Shembull: 10 Qer 12:00 → 15 Qer 12:00 = 5 ditë
              10 Qer 12:00 → 15 Qer 12:30 = 6 ditë
    """
    from datetime import datetime as _dt
    if hasattr(start_date, 'date'): start_date = start_date.date()
    if hasattr(end_date,   'date'): end_date   = end_date.date()
    base_days = (end_date - start_date).days
    if not base_days:
        return 1
    if pickup_time and dropoff_time:
        try:
            p = _dt.strptime(str(pickup_time),  "%H:%M")
            d = _dt.strptime(str(dropoff_time), "%H:%M")
            if d > p:
                return base_days + 1
            return base_days
        except:
            pass
    # Default: pa orë → base_days + 1 (si më parë)
    return base_days + 1

def get_seasonal_rule(start_date=None, end_date=None):
    """
    Kontrollon nëse datat e rezervimit bien brenda një sezoni aktiv.
    Kthen rregullin sezonal nëse gjendet, ose None.
    """
    from datetime import date as _d
    try:
        db = get_cars_db()
        cur = db.cursor(dictionary=True)
        # Siguro tabelën
        try:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS seasonal_rules (
                    id INT AUTO_INCREMENT PRIMARY KEY,
                    name VARCHAR(100) DEFAULT 'Sezon',
                    start_month TINYINT NOT NULL,
                    start_day   TINYINT NOT NULL,
                    end_month   TINYINT NOT NULL,
                    end_day     TINYINT NOT NULL,
                    multiplier  DECIMAL(4,2) DEFAULT 1.30,
                    is_active   TINYINT(1)   DEFAULT 1
                )
            """)
            db.commit()
        except:
            pass
        cur.execute("SELECT * FROM seasonal_rules WHERE is_active=1")
        rules = cur.fetchall()
        db.close()

        if not rules:
            return None

        # Nëse nuk kemi datë rezervimi, kontrollojmë nga sot
        check_date = start_date if start_date else _d.today()
        if isinstance(check_date, str):
            from datetime import datetime
            check_date = datetime.strptime(check_date, "%Y-%m-%d").date()

        year = check_date.year
        for rule in rules:
            sm, sd = rule["start_month"], rule["start_day"]
            em, ed = rule["end_month"],   rule["end_day"]
            try:
                season_start = _d(year, sm, sd)
                season_end   = _d(year, em, ed)
                # Nëse sezoni kalon vitin (p.sh. Dhjetor-Janar)
                if season_end < season_start:
                    season_end = _d(year + 1, em, ed)
                if season_start <= check_date <= season_end:
                    return rule
            except:
                pass
        return None
    except:
        return None


def get_effective_price(car, start_date=None, end_date=None):
    """
    Kthen çmimin efektiv të makinës bazuar në datat e rezervimit.
    1. Nëse ka sezon aktiv dhe makina ka seasonal_price → kthen seasonal_price
    2. Nëse ka sezon aktiv dhe NUK ka seasonal_price → aplikon multiplier nga rregulli
    3. Jashtë sezonit → çmimi normal (price_per_day)
    """
    base_price     = float(car.get("price_per_day") or 0)
    seasonal_price = car.get("seasonal_price")

    rule = get_seasonal_rule(start_date, end_date)
    if not rule:
        return base_price

    # Brenda sezonit
    if seasonal_price and float(seasonal_price) > 0:
        return float(seasonal_price)

    # Nuk ka seasonal_price → apliko multiplier global
    multiplier = float(rule.get("multiplier") or 1.0)
    return round(base_price * multiplier, 2)



# ─── SUPERADMIN AVAILABLE CALENDAR ───────────────────────────────────────────

@app.route("/superadmin/available-calendar")
@superadmin_required
def superadmin_available_calendar():
    from datetime import date
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        today = date.today().strftime("%Y-%m-%d")
        _auto_expire_reservations(c, db)
        c.execute("SELECT COUNT(*) AS cnt FROM cars")
        total_cars = c.fetchone()["cnt"]
        c.execute("""
            SELECT COUNT(*) AS cnt FROM cars
            WHERE id NOT IN (
                SELECT car_id FROM reservations
                WHERE status IN ('paid','cash','confirmed')
                AND start_date <= %s AND end_date >= %s
            )
        """, (today, today))
        free_today = c.fetchone()["cnt"]
    finally:
        db.close()
    return render_template("superadmin_available_calendar.html",
        total_cars=total_cars, free_today=free_today)


@app.route("/superadmin/available-calendar-data")
@superadmin_required
def superadmin_available_calendar_data():
    from datetime import date, timedelta
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        _auto_expire_reservations(c, db)
        c.execute("SELECT id, brand, model, photos, price_per_day, plate FROM cars ORDER BY brand, model")
        cars = c.fetchall()
        c.execute("""
            SELECT car_id, start_date, end_date, status
            FROM reservations
            WHERE status IN ('paid','cash')
            ORDER BY start_date
        """)
        reservations = c.fetchall()
    finally:
        db.close()

    busy = {}
    for r in reservations:
        cid = r['car_id']
        if cid not in busy:
            busy[cid] = []
        busy[cid].append((r['start_date'], r['end_date']))

    palette = [
        "#00e5a0","#4db8ff","#00bcd4","#26a69a","#43a047",
        "#00897b","#0097a7","#388e3c","#2e7d32","#00d4aa",
        "#66bb6a","#81c784","#4caf50","#26c6da","#80deea"
    ]

    events = []
    today        = date.today()
    window_start = today
    window_end   = today + timedelta(days=365)

    for idx, car in enumerate(cars):
        cid   = car['id']
        name  = f"{car['brand']} {car['model']}"
        color = palette[idx % len(palette)]
        car_busy = busy.get(cid, [])

        busy_sorted = sorted(car_busy, key=lambda x: x[0])
        cursor = window_start

        for start_busy, end_busy in busy_sorted:
            if hasattr(start_busy, 'strftime'):
                pass
            else:
                from datetime import datetime
                start_busy = datetime.strptime(str(start_busy), "%Y-%m-%d").date()
                end_busy   = datetime.strptime(str(end_busy),   "%Y-%m-%d").date()
            if cursor < start_busy:
                free_end = min(start_busy, window_end)
                if cursor < free_end:
                    events.append({
                        'title': name,
                        'start': cursor.strftime('%Y-%m-%d'),
                        'end':   free_end.strftime('%Y-%m-%d'),
                        'backgroundColor': color,
                        'borderColor': color,
                        'extendedProps': {'car': name, 'plate': car.get('plate') or ''}
                    })
            cursor = max(cursor, end_busy + timedelta(days=1))

        if cursor < window_end:
            events.append({
                'title': name,
                'start': cursor.strftime('%Y-%m-%d'),
                'end':   window_end.strftime('%Y-%m-%d'),
                'backgroundColor': color,
                'borderColor': color,
                'extendedProps': {'car': name, 'plate': car.get('plate') or ''}
            })

    return jsonify(events)



# ─── SUPERADMIN MAPS ──────────────────────────────────────────────────────────

@app.route("/superadmin/new-reservation", methods=["GET", "POST"])
@superadmin_required
def superadmin_new_reservation():
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("SELECT * FROM cars WHERE status='available' OR status IS NULL ORDER BY brand, model")
        cars = c.fetchall()
        c.execute("SELECT * FROM services ORDER BY name")
        services = c.fetchall()
    finally:
        db.close()

    locations = get_locations()

    # Merr rregullin sezonal aktiv
    _seasonal_rule = None
    try:
        _db2 = get_cars_db()
        _c2  = _db2.cursor(dictionary=True)
        _c2.execute("SELECT * FROM seasonal_rules WHERE is_active=1 LIMIT 1")
        _seasonal_rule = _c2.fetchone()
        _db2.close()
    except Exception:
        pass

    # Shto çmimin sezonal (LEK) dhe base (LEK) për çdo makinë
    for car in cars:
        car["price_per_day_lek"]  = round(float(car.get("price_per_day") or 0) * 100)
        car["seasonal_price_lek"] = round(float(car.get("seasonal_price") or 0) * 100) if car.get("seasonal_price") else None

    if request.method == "POST":
        car_id           = request.form.get("car_id")
        first_name       = request.form.get("first_name", "").strip()
        last_name        = request.form.get("last_name", "").strip()
        phone            = request.form.get("phone", "").strip()
        email            = request.form.get("email", "").strip()
        license_number   = request.form.get("license_number", "").strip()
        driver_age       = request.form.get("driver_age", "25")
        start_date       = request.form.get("start_date")
        end_date         = request.form.get("end_date")
        pickup_location  = request.form.get("pickup_location", "")
        dropoff_location = request.form.get("dropoff_location", "")
        pickup_time      = request.form.get("pickup_time", "")
        dropoff_time     = request.form.get("dropoff_time", "")
        status           = request.form.get("status", "paid")
        notes            = request.form.get("notes", "")
        selected_services = request.form.getlist("service_id")

        if not all([car_id, first_name, last_name, phone, start_date, end_date]):
            flash("Plotëso të gjitha fushat e detyrueshme!", "error")
            return redirect("/superadmin/new-reservation")

        db = get_cars_db()
        try:
            c = db.cursor(dictionary=True)

            # Check conflict
            c.execute("""
                SELECT id FROM reservations
                WHERE car_id = %s AND status IN ('paid','cash','confirmed')
                AND NOT (end_date < %s OR start_date > %s)
            """, (car_id, start_date, end_date))
            if c.fetchone():
                flash("Kjo makinë është e rezervuar në këtë periudhë!", "error")
                return redirect("/superadmin/new-reservation")

            # Calculate total price
            c.execute("SELECT price_per_day, summer_price, summer_pricing_enabled FROM cars WHERE id=%s", (car_id,))
            car = c.fetchone()
            from datetime import datetime, date as _date
            d1 = datetime.strptime(start_date, "%Y-%m-%d").date()
            d2 = datetime.strptime(end_date, "%Y-%m-%d").date()
            days = max((d2 - d1).days, 1)

            # Seasonal price
            price_per_day = get_effective_price(car, start_date, end_date)

            # Location fees
            locs = get_locations()
            p_slug = _slug_from_location_name(pickup_location, locs)
            d_slug = _slug_from_location_name(dropoff_location, locs)
            pickup_fee  = round(float(locs.get(p_slug, {}).get("pickup_fee", 0) or 0) * 100)
            dropoff_fee = round(float(locs.get(d_slug, {}).get("dropoff_fee", 0) or 0) * 100)

            # Services — DB ruan /100, shumëzojmë ×100 → LEK
            services_data = []
            services_total = 0
            if selected_services:
                c.execute(f"SELECT * FROM services WHERE id IN ({','.join(['%s']*len(selected_services))})", selected_services)
                for s in c.fetchall():
                    price_lek = round(float(s.get("price") or 0) * 100)
                    services_data.append({"id": s["id"], "name": s["name"], "price": float(s.get("price") or 0)})
                    services_total += price_lek

            # price_per_day nga get_effective_price është /100 → ×100 = LEK
            price_per_day_lek = round(price_per_day * 100)
            services_json = json.dumps(services_data)

            # Manual total override (para extras)
            manual_total = request.form.get("manual_total", "")

            # Extras JSON — km, childseat, driver2, carwash, crossborder
            km_option       = request.form.get("km_option", "limited")
            has_childseat   = bool(request.form.get("extra_childseat"))
            has_driver2     = bool(request.form.get("extra_driver2"))
            has_carwash     = bool(request.form.get("extra_carwash"))
            has_crossborder = bool(request.form.get("extra_crossborder"))
            extras_data = {
                "km_option":   km_option,
                "childseat":   has_childseat,
                "driver2":     has_driver2,
                "carwash":     has_carwash,
                "crossborder": has_crossborder,
            }
            extras_json = json.dumps(extras_data)

            # Merr të gjitha çmimet e ekstrave në një query (DB ruan /100)
            c.execute("""
                SELECT name, price FROM services
                WHERE name IN (
                    'Km Pa Limit','Unlimited Km',
                    'Sixholi Fëmijëve','Sixholi i Fëmijëve','Karrige Fëmijësh','Child Seat',
                    'Shofer i Dytë','Second Driver',
                    'Larje Makine','Car Wash',
                    'Kalim Kufiri','Cross Border'
                )
            """)
            extra_prices = {}
            for row in c.fetchall():
                extra_prices[row["name"].lower()] = float(row["price"] or 0)

            def get_extra_price(*names):
                for n in names:
                    if n.lower() in extra_prices:
                        return extra_prices[n.lower()]
                return 0

            # Shto ekstra në services list dhe llogarit total ekstra (×100 → LEK)
            all_services = json.loads(services_json) if services_json else []
            extras_total_lek = 0

            if km_option == "unlimited":
                p = get_extra_price("Km Pa Limit", "Unlimited Km")
                all_services.append({"id": None, "name": "Km Pa Limit", "price": p})
                extras_total_lek += round(p * 100) * days

            if has_childseat:
                p = get_extra_price("Sixholi Fëmijëve", "Sixholi i Fëmijëve", "Karrige Fëmijësh", "Child Seat")
                all_services.append({"id": None, "name": "Sixholi Fëmijëve", "price": p})
                extras_total_lek += round(p * 100) * days

            if has_driver2:
                p = get_extra_price("Shofer i Dytë", "Second Driver")
                all_services.append({"id": None, "name": "Shofer i Dytë", "price": p})
                extras_total_lek += round(p * 100)

            if has_carwash:
                p = get_extra_price("Larje Makine", "Car Wash")
                all_services.append({"id": None, "name": "Larje Makine", "price": p})
                extras_total_lek += round(p * 100)

            if has_crossborder:
                p = get_extra_price("Kalim Kufiri", "Cross Border")
                all_services.append({"id": None, "name": "Kalim Kufiri", "price": p})
                extras_total_lek += round(p * 100)

            services_json = json.dumps(all_services)

            # TOTAL FINAL = makina + sigurime + ekstra + lokacioni (server-side)
            total_price = round(price_per_day_lek * days + services_total + extras_total_lek + pickup_fee + dropoff_fee)

            # Nëse JS dërgoi totalin e tij (computed_total), përdore atë si prioritet
            computed_total = request.form.get("computed_total", "")
            manual_total   = request.form.get("manual_total", "")
            if manual_total:
                try:
                    total_price = float(manual_total)
                except:
                    pass
            elif computed_total:
                try:
                    ct = float(computed_total)
                    if ct > 0:
                        total_price = ct
                except:
                    pass

            c.execute("""
                INSERT INTO reservations
                (car_id, first_name, last_name, phone, email, license_number, driver_age,
                 start_date, end_date, pickup_location, dropoff_location,
                 pickup_time, dropoff_time, status, services, extras, notes, total_price, lang)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'sq')
            """, (car_id, first_name, last_name, phone, email, license_number, driver_age,
                  start_date, end_date, pickup_location, dropoff_location,
                  pickup_time, dropoff_time, status, services_json, extras_json, notes, total_price))
            db.commit()
            res_id = c.lastrowid
        finally:
            db.close()

        flash(f"Rezervimi #{ res_id } u krijua me sukses!", "success")
        return redirect("/superadmin/reservations")

    return render_template("superadmin_new_reservation.html",
        cars=cars, services=services, locations=locations,
        seasonal_rule=_seasonal_rule)


@app.route("/superadmin/new-reservation/booked-dates/<int:car_id>")
@superadmin_required
def superadmin_booked_dates(car_id):
    db = get_cars_db()
    try:
        c = db.cursor(dictionary=True)
        c.execute("""
            SELECT start_date, end_date FROM reservations
            WHERE car_id=%s AND status IN ('paid','cash','confirmed')
        """, (car_id,))
        rows = c.fetchall()
    finally:
        db.close()
    dates = [{"from": r["start_date"].strftime("%Y-%m-%d"), "to": r["end_date"].strftime("%Y-%m-%d")} for r in rows]
    return jsonify(dates)

@app.route("/superadmin/admin_dashboard")
@superadmin_required
def superadmin_admin_redirect():
    return redirect("/admin/dashboard")
@app.route("/terms")
def terms():
    from datetime import date
    tenant = None
    try:
        db = get_cars_db()
        c = db.cursor(dictionary=True)
        c.execute("SELECT * FROM tenants LIMIT 1")
        tenant = c.fetchone()
        db.close()
    except Exception:
        pass
    return render_template("terms.html", tenant=tenant, date=date.today().strftime("%d/%m/%Y"))


@app.route("/privacy")
def privacy():
    from datetime import date
    tenant = None
    try:
        db = get_cars_db()
        c = db.cursor(dictionary=True)
        c.execute("SELECT * FROM tenants LIMIT 1")
        tenant = c.fetchone()
        db.close()
    except Exception:
        pass
    return render_template("privacy.html", tenant=tenant, date=date.today().strftime("%d/%m/%Y"))


if __name__ == "__main__":
    app.run(debug=False)