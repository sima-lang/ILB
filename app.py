from flask import Flask, render_template, request, jsonify, session, redirect, url_for, send_file
from flask_sqlalchemy import SQLAlchemy
from dotenv import load_dotenv
from datetime import datetime, timedelta
from functools import wraps
from io import BytesIO
from pathlib import Path
from sqlalchemy import inspect as sa_inspect, text
from werkzeug.security import generate_password_hash, check_password_hash
from threading import Timer
from license import check_key, get_machine_id, generate_key
import os
import csv
import json
import shutil
import requests
import webbrowser

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "dev-secret")
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///ilb.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

# куки недоступны из js, иначе сессии воруется на раз
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

db = SQLAlchemy(app)

# --- защита от подбора пароля ---
login_attempts = {}
MAX_TRIES = 5
LOCK_TIME = timedelta(minutes=15)


def can_login(ip):
    if ip not in login_attempts:
        return True
    count, last = login_attempts[ip]
    if count >= MAX_TRIES:
        if datetime.now() - last < LOCK_TIME:
            return False
        del login_attempts[ip]
    return True


# ================= модели =================

class Product(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    category = db.Column(db.String(100), default="")
    barcode = db.Column(db.String(50), unique=True, nullable=True, index=True)
    price = db.Column(db.Float, default=0)      # цена продажи
    cost = db.Column(db.Float, default=0)       # закупка
    stock = db.Column(db.Integer, default=0)


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    client_name = db.Column(db.String(200), default="разовый клиент")
    created_at = db.Column(db.DateTime, default=datetime.now, index=True)
    status = db.Column(db.String(20), default="new")    # new / done / cancelled
    payment = db.Column(db.String(20), default="cash")  # cash / bank / terminal
    total = db.Column(db.Float, default=0)
    profit = db.Column(db.Float, default=0)
    items = db.relationship("OrderItem", backref="order", cascade="all, delete-orphan")


class OrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"), nullable=False)
    product_id = db.Column(db.Integer, db.ForeignKey("product.id"), nullable=False)
    product_name = db.Column(db.String(200))
    qty = db.Column(db.Integer, nullable=False)
    price = db.Column(db.Float, nullable=False)
    cost = db.Column(db.Float, nullable=False)


class Account(db.Model):
    """касса / расчётный счёт / терминал"""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(30), unique=True)   # cash, bank, terminal
    title = db.Column(db.String(100))
    opening = db.Column(db.Float, default=0)       # начальный остаток


class CashTx(db.Model):
    """движение денег, по сути кассовая книга"""
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("account.id"), nullable=False)
    type = db.Column(db.String(5))        # in / out
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(100), default="")
    note = db.Column(db.String(500), default="")
    order_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now, index=True)

    account = db.relationship("Account")


# ================= лицензия =================

LICENSE_FILE = Path("license.key")
TRIAL_FILE = Path("trial.json")

def get_moscow_time():
    """Получает точное время по Москве (защита от перевода часов на ПК)"""
    try:
        r = requests.get("http://worldtimeapi.org/api/timezone/Europe/Moscow", timeout=3)
        return datetime.fromisoformat(r.json()["datetime"]).replace(tzinfo=None)
    except Exception:
        return datetime.now()

def check_trial():
    """Проверяет, не истек ли пробный период"""
    if not TRIAL_FILE.exists():
        with open(TRIAL_FILE, "w") as f:
            json.dump({"start_date": get_moscow_time().isoformat()}, f)
        return True
    
    with open(TRIAL_FILE, "r") as f:
        data = json.load(f)
    
    start_date = datetime.fromisoformat(data["start_date"])
    now = get_moscow_time()
    
    # Разница в днях
    diff = (now - start_date).days
    return diff < 3

def is_activated():
    if not LICENSE_FILE.exists():
        return False
    
    with open(LICENSE_FILE, "r") as f:
        saved_key = f.read().strip().upper()
    
    # 1. Твой личный мастер-ключ (для тебя)
    if saved_key == "ILB-MASTER-ISHIRA-LAB":
        return True
        
    # 2. Проверка локального (старого) формата
    if check_key(saved_key):
        return True
        
    # 3. Проверка ключа на GitHub (ссылка на твой репозиторий)
    try:
        url = "https://raw.githubusercontent.com/sima-lang/ILBkeys/main/KEY"
        r = requests.get(url, timeout=5)
        if r.status_code == 200:
            valid_keys = [line.strip() for line in r.text.splitlines() if line.strip()]
            if saved_key in valid_keys:
                return True
    except Exception:
        pass
        
    return False

def save_license(key):
    with open(LICENSE_FILE, "w") as f:
        f.write(key.strip().upper())


# ================= пользователи (JSON) =================

USERS_FILE = Path("users.json")

def load_users():
    if not USERS_FILE.exists():
        return {"users": []}
    with open(USERS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def save_users(data):
    with open(USERS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def find_user(username):
    data = load_users()
    return next((u for u in data["users"] if u["username"] == username), None)


# ================= авторизация =================

def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        # Проверяем лицензию или триал
        if not is_activated() and not check_trial():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Пробный период истек. Требуется лицензия."}), 402
            return redirect(url_for("activate_page"))
            
        if "user_id" not in session:
            if request.path.startswith("/api/"):
                return jsonify({"error": "не авторизован"}), 401
            return redirect(url_for("login_page"))
        return f(*args, **kwargs)
    return wrapper


def director_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("role") != "director":
            if request.path.startswith("/api/"):
                return jsonify({"error": "нет прав: только директор"}), 403
            return redirect(url_for("dashboard"))
        return f(*args, **kwargs)
    return wrapper


@app.route("/activate")
def activate_page():
    if is_activated():
        return redirect(url_for("dashboard"))
    trial_active = check_trial()
    return render_template("activate.html", trial_active=trial_active)


@app.route("/api/activate", methods=["POST"])
def api_activate():
    r = request.json or {}
    key = (r.get("key") or "").strip().upper()
    if not key:
        return jsonify({"error": "Введите ключ"}), 400
    
    # Сохраняем временно, чтобы is_activated мог проверить
    save_license(key)
    
    if is_activated():
        return jsonify({"ok": True})
    else:
        # Если не подошел — удаляем, чтобы не мешал
        if LICENSE_FILE.exists():
            LICENSE_FILE.unlink()
        return jsonify({"error": "Неверный ключ или он не подходит"}), 400


@app.route("/api/get_machine_code")
def get_machine_code():
    return jsonify({"code": get_machine_id()})


@app.route("/login")
def login_page():
    if not is_activated() and not check_trial():
        return redirect(url_for("activate_page"))
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("login.html")


@app.route("/register")
def register_page():
    if not is_activated() and not check_trial():
        return redirect(url_for("activate_page"))
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return render_template("register.html")


@app.route("/api/auth/login", methods=["POST"])
def do_login():
    ip = request.remote_addr
    if not can_login(ip):
        return jsonify({"error": "слишком много попыток, подожди 15 минут"}), 429

    r = request.json or {}
    username = (r.get("username") or "").strip()
    pwd = r.get("password") or ""

    user = find_user(username)
    if not user or not check_password_hash(user["password_hash"], pwd):
        n = login_attempts.get(ip, [0, None])[0]
        login_attempts[ip] = [n + 1, datetime.now()]
        return jsonify({"error": "неверный логин или пароль"}), 401

    login_attempts.pop(ip, None)
    session["user_id"] = username
    session["role"] = user["role"]
    return jsonify({"ok": True, "role": user["role"]})


@app.route("/api/auth/register", methods=["POST"])
def do_register():
    r = request.json or {}
    username = (r.get("username") or "").strip()
    pwd = r.get("password") or ""
    role = r.get("role", "staff")

    if not username or not pwd:
        return jsonify({"error": "заполни логин и пароль"}), 400
    if len(pwd) < 4:
        return jsonify({"error": "пароль минимум 4 символа"}), 400
    if find_user(username):
        return jsonify({"error": "такой логин уже есть"}), 400

    data = load_users()
    data["users"].append({
        "username": username,
        "password_hash": generate_password_hash(pwd),
        "role": role
    })
    save_users(data)
    
    session["user_id"] = username
    session["role"] = role
    return jsonify({"ok": True, "role": role})


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login_page"))


@app.context_processor
def inject_user():
    return {
        "current_role": session.get("role"),
        "is_director": session.get("role") == "director",
    }


# ================= страницы =================

@app.route("/")
@login_required
def dashboard():
    return render_template("dashboard.html", page="dashboard")


@app.route("/sale")
@login_required
def sale_page():
    return render_template("sale.html", page="sale")


@app.route("/products")
@login_required
def products_page():
    return render_template("products.html", page="products")


@app.route("/orders")
@login_required
def orders_page():
    return render_template("orders.html", page="orders")


@app.route("/finance")
@login_required
@director_required
def finance_page():
    return render_template("finance.html", page="finance")

@app.route("/admin")
@login_required
@director_required
def admin_page():
    return render_template("admin.html", page="admin")


# ================= товары =================

def barcode_free(code, exclude_id=None):
    if not code:
        return True
    q = Product.query.filter_by(barcode=code)
    if exclude_id:
        q = q.filter(Product.id != exclude_id)
    return q.first() is None


@app.route("/api/products")
@login_required
def api_products():
    is_dir = session.get("role") == "director"
    rows = Product.query.order_by(Product.name).all()
    out = []
    for p in rows:
        d = {"id": p.id, "name": p.name, "category": p.category,
             "barcode": p.barcode, "price": p.price, "stock": p.stock}
        if is_dir:
            d["cost"] = p.cost
        out.append(d)
    return jsonify(out)


@app.route("/api/products/barcode/<code>")
@login_required
def api_product_by_barcode(code):
    p = Product.query.filter_by(barcode=code).first()
    if not p:
        return jsonify({"found": False}), 404
    return jsonify({"found": True, "id": p.id, "name": p.name, "price": p.price, "stock": p.stock})


@app.route("/api/lookup/<code>")
@login_required
def api_lookup(code):
    try:
        r = requests.get(
            f"https://world.openfoodfacts.org/api/v2/product/{code}.json",
            headers={"User-Agent": "ILB/0.3 (contact: simayory74@gmail.com)"},
            timeout=6,
        )
        d = r.json()
        if d.get("status") == 1:
            p = d["product"]
            name = p.get("product_name_ru") or p.get("product_name") or p.get("generic_name") or ""
            brand = (p.get("brands") or "").split(",")[0]
            full = f"{brand} {name}".strip()
            return jsonify({"found": bool(full), "name": full})
    except Exception:
        pass
    return jsonify({"found": False, "name": ""})


@app.route("/api/products", methods=["POST"])
@login_required
@director_required
def api_product_add():
    r = request.json or {}
    if not r.get("name", "").strip():
        return jsonify({"error": "укажи название"}), 400
    code = (r.get("barcode") or "").strip() or None
    if not barcode_free(code):
        return jsonify({"error": "этот штрихкод уже привязан к другому товару"}), 400
    p = Product(
        name=r["name"].strip(),
        category=r.get("category", "").strip(),
        barcode=code,
        price=float(r.get("price") or 0),
        cost=float(r.get("cost") or 0),
        stock=int(r.get("stock") or 0),
    )
    db.session.add(p)
    db.session.commit()
    return jsonify({"ok": True, "id": p.id})


@app.route("/api/products/<int:pid>", methods=["PUT"])
@login_required
@director_required
def api_product_edit(pid):
    p = Product.query.get_or_404(pid)
    r = request.json or {}
    for field in ("name", "category"):
        if field in r:
            setattr(p, field, r[field].strip())
    if "barcode" in r:
        code = (r["barcode"] or "").strip() or None
        if not barcode_free(code, exclude_id=pid):
            return jsonify({"error": "этот штрихкод уже привязан к другому товару"}), 400
        p.barcode = code
    for field in ("price", "cost"):
        if field in r:
            setattr(p, field, float(r[field] or 0))
    if "stock" in r:
        p.stock = int(r["stock"] or 0)
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/api/products/<int:pid>", methods=["DELETE"])
@login_required
@director_required
def api_product_del(pid):
    p = Product.query.get_or_404(pid)
    if OrderItem.query.filter_by(product_id=pid).first():
        return jsonify({"error": "Нельзя удалить: товар уже продавался. Сделай остаток 0."}), 400
    db.session.delete(p)
    db.session.commit()
    return jsonify({"ok": True})


# ================= закупка =================

@app.route("/api/purchase", methods=["POST"])
@login_required
@director_required
def api_purchase():
    r = request.json or {}
    p = Product.query.get(r.get("product_id"))
    if not p:
        return jsonify({"error": "товар не найден"}), 400
    try:
        qty = int(r.get("qty") or 0)
        cost = float(r.get("cost") or 0)
    except ValueError:
        return jsonify({"error": "битые числа"}), 400
    if qty <= 0:
        return jsonify({"error": "кол-во должно быть больше нуля"}), 400
    if cost < 0:
        return jsonify({"error": "закупка не может быть отрицательной"}), 400

    account_name = r.get("account", "cash")
    acc = Account.query.filter_by(name=account_name).first()
    if not acc:
        return jsonify({"error": "счёт не найден"}), 400

    p.stock += qty
    if cost > 0:
        p.cost = cost

    total = qty * cost
    if total > 0:
        db.session.add(CashTx(
            account_id=acc.id, type="out", amount=total,
            category="закупка товара",
            note=f"приход: {p.name} ×{qty}",
        ))
    db.session.commit()
    return jsonify({"ok": True, "stock": p.stock, "total": total})


# ================= заказы =================

@app.route("/api/orders")
@login_required
def api_orders():
    is_dir = session.get("role") == "director"
    rows = Order.query.order_by(Order.created_at.desc()).all()
    out = []
    for o in rows:
        d = {
            "id": o.id, "client": o.client_name, "status": o.status,
            "payment": o.payment, "total": o.total,
            "date": o.created_at.strftime("%d.%m.%Y %H:%M"),
            "items": [{"name": i.product_name, "qty": i.qty, "price": i.price} for i in o.items],
        }
        if is_dir:
            d["profit"] = o.profit
        out.append(d)
    return jsonify(out)


@app.route("/api/orders", methods=["POST"])
@login_required
def api_order_add():
    r = request.json or {}
    client = r.get("client_name", "").strip() or "разовый клиент"
    pay = r.get("payment", "cash")
    lines = r.get("items", [])

    if pay not in ("cash", "bank", "terminal"):
        return jsonify({"error": "неизвестный способ оплаты"}), 400
    if not lines:
        return jsonify({"error": "пустой заказ"}), 400

    try:
        for ln in lines:
            p = Product.query.get(ln.get("product_id"))
            qty = int(ln.get("qty") or 0)
            if not p or qty <= 0:
                return jsonify({"error": "битая позиция в заказе"}), 400
            if p.stock < qty:
                return jsonify({"error": f"не хватает остатка: {p.name} (осталось {p.stock})"}), 400

        total = profit = 0.0
        order = Order(client_name=client, payment=pay)
        for ln in lines:
            p = Product.query.get(ln["product_id"])
            qty = int(ln["qty"])
            p.stock -= qty
            total += p.price * qty
            profit += (p.price - p.cost) * qty
            order.items.append(OrderItem(
                product_id=p.id, product_name=p.name,
                qty=qty, price=p.price, cost=p.cost
            ))
        order.total = total
        order.profit = profit
        db.session.add(order)
        db.session.flush()

        acc = Account.query.filter_by(name=pay).first()
        if acc:
            db.session.add(CashTx(
                account_id=acc.id, type="in", amount=total,
                category="выручка", note=f"заказ #{order.id}, {client}",
                order_id=order.id,
            ))

        db.session.commit()
        return jsonify({"ok": True, "id": order.id, "total": total})
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": f"Ошибка базы: {str(e)}"}), 500


@app.route("/api/orders/<int:oid>/status", methods=["PUT"])
@login_required
def api_order_status(oid):
    o = Order.query.get_or_404(oid)
    new = (request.json or {}).get("status")
    if new not in ("new", "done", "cancelled"):
        return jsonify({"error": "битый статус"}), 400
    if new == o.status:
        return jsonify({"ok": True})

    if new == "cancelled":
        for it in o.items:
            p = Product.query.get(it.product_id)
            if p:
                p.stock += it.qty
        CashTx.query.filter_by(order_id=o.id).delete()
    elif o.status == "cancelled":
        for it in o.items:
            p = Product.query.get(it.product_id)
            if p and p.stock < it.qty:
                return jsonify({"error": f"не хватает остатка: {p.name}"}), 400
        for it in o.items:
            p = Product.query.get(it.product_id)
            if p:
                p.stock -= it.qty
        acc = Account.query.filter_by(name=o.payment).first()
        if acc:
            db.session.add(CashTx(
                account_id=acc.id, type="in", amount=o.total,
                category="выручка", note=f"заказ #{o.id} возвращён в работу",
                order_id=o.id,
            ))

    o.status = new
    db.session.commit()
    return jsonify({"ok": True})


# ================= «Сегодня» =================

@app.route("/api/today")
@login_required
def api_today():
    is_dir = session.get("role") == "director"
    day_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today_orders = Order.query.filter(
        Order.created_at >= day_start, Order.status != "cancelled"
    ).all()

    low = Product.query.filter(Product.stock <= 5).order_by(Product.stock).limit(5).all()
    new_orders = Order.query.filter_by(status="new").order_by(
        Order.created_at.desc()).limit(5).all()

    d = {
        "revenue": sum(o.total for o in today_orders),
        "orders_today": len(today_orders),
        "low_stock": [{"id": p.id, "name": p.name, "stock": p.stock} for p in low],
        "new_orders": [{"id": o.id, "client": o.client_name, "total": o.total}
                       for o in new_orders],
    }
    if is_dir:
        d["profit"] = sum(o.profit for o in today_orders)
    return jsonify(d)


# ================= финансы =================

@app.route("/api/finance/summary")
@login_required
@director_required
def api_finance_summary():
    out = []
    for a in Account.query.all():
        ins = db.session.query(db.func.coalesce(db.func.sum(CashTx.amount), 0)).filter(
            CashTx.account_id == a.id, CashTx.type == "in").scalar()
        outs = db.session.query(db.func.coalesce(db.func.sum(CashTx.amount), 0)).filter(
            CashTx.account_id == a.id, CashTx.type == "out").scalar()
        out.append({
            "id": a.id, "name": a.name, "title": a.title,
            "ins": ins, "outs": outs,
            "balance": a.opening + ins - outs,
        })
    return jsonify(out)


@app.route("/api/finance/tx")
@login_required
@director_required
def api_finance_tx():
    rows = CashTx.query.order_by(CashTx.created_at.desc()).limit(300).all()
    return jsonify([{
        "id": t.id,
        "account": t.account.title if t.account else "?",
        "account_name": t.account.name if t.account else "?",
        "type": t.type,
        "amount": t.amount,
        "category": t.category,
        "note": t.note,
        "order_id": t.order_id,
        "date": t.created_at.strftime("%d.%m.%Y %H:%M"),
    } for t in rows])


@app.route("/api/finance/tx", methods=["POST"])
@login_required
@director_required
def api_finance_tx_add():
    r = request.json or {}
    acc = Account.query.get(r.get("account_id"))
    if not acc:
        return jsonify({"error": "счёт не выбран"}), 400
    if r.get("type") not in ("in", "out"):
        return jsonify({"error": "битый тип операции"}), 400
    try:
        amount = float(r.get("amount") or 0)
    except ValueError:
        return jsonify({"error": "битая сумма"}), 400
    if amount <= 0:
        return jsonify({"error": "сумма должна быть больше нуля"}), 400

    tx = CashTx(
        account_id=acc.id,
        type=r["type"],
        amount=amount,
        category=r.get("category", "").strip(),
        note=r.get("note", "").strip(),
    )
    db.session.add(tx)
    db.session.commit()
    return jsonify({"ok": True, "id": tx.id})


@app.route("/api/finance/tx/<int:tid>", methods=["DELETE"])
@login_required
@director_required
def api_finance_tx_del(tid):
    tx = CashTx.query.get_or_404(tid)
    if tx.order_id:
        return jsonify({"error": "это автопроводка из заказа, отмени заказ вместо этого"}), 400
    db.session.delete(tx)
    db.session.commit()
    return jsonify({"ok": True})


@app.route("/api/finance/export")
@login_required
@director_required
def api_finance_export():
    buf = BytesIO()
    buf.write(b'\xef\xbb\xbf')
    writer = csv.writer(buf)
    writer.writerow(["дата", "счёт", "тип", "сумма", "категория", "комментарий", "заказ"])
    for t in CashTx.query.order_by(CashTx.created_at).all():
        writer.writerow([
            t.created_at.strftime("%d.%m.%Y %H:%M"),
            t.account.title if t.account else "",
            "приход" if t.type == "in" else "расход",
            f"{t.amount:.2f}",
            t.category,
            t.note,
            f"#{t.order_id}" if t.order_id else "",
        ])
    buf.seek(0)
    return send_file(
        buf, mimetype="text/csv", as_attachment=True,
        download_name=f"cashbook_{datetime.now():%Y-%m-%d}.csv",
    )


# ================= статистика =================

@app.route("/api/stats")
@login_required
def api_stats():
    is_dir = session.get("role") == "director"
    day_start = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    today = Order.query.filter(
        Order.created_at >= day_start, Order.status != "cancelled").all()
    recent = Order.query.order_by(Order.created_at.desc()).limit(8).all()

    d = {
        "revenue": sum(o.total for o in today),
        "orders_today": len(today),
        "orders_total": Order.query.count(),
        "products": Product.query.count(),
        "low_stock": Product.query.filter(Product.stock <= 5).count(),
        "recent": [{
            "id": o.id, "client": o.client_name, "total": o.total,
            "status": o.status, "date": o.created_at.strftime("%d.%m %H:%M"),
        } for o in recent],
    }
    if is_dir:
        d["profit"] = sum(o.profit for o in today)
    return jsonify(d)


# ================= бэкап / восстановление =================

@app.route("/api/backup")
@login_required
@director_required
def api_backup():
    data = {
        "version": 1,
        "created": datetime.now().isoformat(),
        "products": [{
            "id": p.id, "name": p.name, "category": p.category, "barcode": p.barcode,
            "price": p.price, "cost": p.cost, "stock": p.stock
        } for p in Product.query.all()],
        "accounts": [{
            "id": a.id, "name": a.name, "title": a.title, "opening": a.opening
        } for a in Account.query.all()],
        "orders": [{
            "id": o.id, "client_name": o.client_name,
            "created_at": o.created_at.isoformat(),
            "status": o.status, "payment": o.payment,
            "total": o.total, "profit": o.profit,
            "items": [{
                "id": i.id, "order_id": i.order_id, "product_id": i.product_id,
                "product_name": i.product_name, "qty": i.qty,
                "price": i.price, "cost": i.cost
            } for i in o.items],
        } for o in Order.query.all()],
        "cash_tx": [{
            "id": t.id, "account_id": t.account_id, "type": t.type, "amount": t.amount,
            "category": t.category, "note": t.note, "order_id": t.order_id,
            "created_at": t.created_at.isoformat()
        } for t in CashTx.query.all()],
    }
    buf = BytesIO(json.dumps(data, ensure_ascii=False, indent=2).encode())
    buf.seek(0)
    return send_file(
        buf, mimetype="application/json", as_attachment=True,
        download_name=f"ilb_backup_{datetime.now():%Y-%m-%d}.json",
    )


@app.route("/api/restore", methods=["POST"])
@login_required
@director_required
def api_restore():
    f = request.files.get("file")
    if not f:
        return jsonify({"error": "файл не пришёл"}), 400
    try:
        data = json.load(f)
    except Exception:
        return jsonify({"error": "это не валидный json"}), 400
    if not isinstance(data, dict) or "products" not in data:
        return jsonify({"error": "файл не похож на бэкап ILB"}), 400

    try:
        CashTx.query.delete()
        OrderItem.query.delete()
        Order.query.delete()
        Product.query.delete()
        Account.query.delete()
        db.session.flush()

        for a in data.get("accounts", []):
            db.session.add(Account(id=a["id"], name=a["name"], title=a["title"],
                                   opening=a.get("opening", 0)))
        for p in data.get("products", []):
            db.session.add(Product(id=p["id"], name=p["name"],
                                   category=p.get("category", ""), barcode=p.get("barcode"),
                                   price=p.get("price", 0), cost=p.get("cost", 0),
                                   stock=p.get("stock", 0)))
        for o in data.get("orders", []):
            db.session.add(Order(id=o["id"], client_name=o.get("client_name", ""),
                                 created_at=datetime.fromisoformat(o["created_at"]),
                                 status=o.get("status", "new"), payment=o.get("payment", "cash"),
                                 total=o.get("total", 0), profit=o.get("profit", 0)))
        for o in data.get("orders", []):
            for i in o.get("items", []):
                db.session.add(OrderItem(id=i["id"], order_id=i["order_id"],
                                         product_id=i["product_id"],
                                         product_name=i.get("product_name", ""),
                                         qty=i["qty"], price=i.get("price", 0),
                                         cost=i.get("cost", 0)))
        for t in data.get("cash_tx", []):
            db.session.add(CashTx(id=t["id"], account_id=t["account_id"], type=t["type"],
                                  amount=t["amount"], category=t.get("category", ""),
                                  note=t.get("note", ""), order_id=t.get("order_id"),
                                  created_at=datetime.fromisoformat(t["created_at"])))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": f"восстановление упало: {e}"}), 500

    return jsonify({"ok": True})


# ================= управление пользователями =================

@app.route("/api/users", methods=["GET"])
@login_required
@director_required
def api_users_list():
    data = load_users()
    safe_users = [{"username": u["username"], "role": u["role"]} for u in data["users"]]
    return jsonify(safe_users)


@app.route("/api/users/<username>", methods=["DELETE"])
@login_required
@director_required
def api_users_delete(username):
    if username == "director":
        return jsonify({"error": "нельзя удалить главного директора"}), 400
    data = load_users()
    data["users"] = [u for u in data["users"] if u["username"] != username]
    save_users(data)
    return jsonify({"ok": True})


# ================= инициализация =================

def init_db():
    db.create_all()

    cols = [c["name"] for c in sa_inspect(db.engine).get_columns("product")]
    if "barcode" not in cols:
        db.session.execute(text("ALTER TABLE product ADD COLUMN barcode VARCHAR(50)"))
        db.session.commit()

    cols_order = [c["name"] for c in sa_inspect(db.engine).get_columns("order")]
    if "payment" not in cols_order:
        db.session.execute(text('ALTER TABLE "order" ADD COLUMN payment VARCHAR(20) DEFAULT "cash"'))
        db.session.commit()
    if "profit" not in cols_order:
        db.session.execute(text('ALTER TABLE "order" ADD COLUMN profit FLOAT DEFAULT 0'))
        db.session.commit()

    if Account.query.count() == 0:
        db.session.add_all([
            Account(name="cash", title="Касса", opening=0),
            Account(name="bank", title="Расчётный счёт", opening=0),
            Account(name="terminal", title="Терминал (эквайринг)", opening=0),
        ])
        db.session.commit()

    if not USERS_FILE.exists():
        data = {"users": []}
        data["users"].append({
            "username": "director",
            "password_hash": generate_password_hash(os.getenv("DIRECTOR_PASSWORD", "admin")),
            "role": "director"
        })
        data["users"].append({
            "username": "staff",
            "password_hash": generate_password_hash(os.getenv("STAFF_PASSWORD", "staff")),
            "role": "staff"
        })
        save_users(data)


def daily_backup():
    bdir = Path("backups")
    bdir.mkdir(exist_ok=True)
    src = Path(app.instance_path) / "ilb.db"
    dst = bdir / f"ilb_{datetime.now():%Y-%m-%d}.db"
    if src.exists() and not dst.exists():
        shutil.copy(src, dst)


with app.app_context():
    init_db()
    daily_backup()


def open_browser():
    webbrowser.open_new("http://127.0.0.1:5000")

if __name__ == "__main__":
    ssl_ctx = None
    if os.path.exists("cert.pem") and os.path.exists("key.pem"):
        ssl_ctx = ("cert.pem", "key.pem")
        Timer(1.5, lambda: webbrowser.open_new("https://127.0.0.1:5000")).start()
    else:
        Timer(1.5, open_browser).start()
    
    app.run(debug=False, host="127.0.0.1", port=5000, ssl_context=ssl_ctx)