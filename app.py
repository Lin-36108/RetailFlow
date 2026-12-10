"""RetailFlow single-store sales and inventory application."""
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import (
    Flask, abort, jsonify, current_app, flash, g, redirect, render_template,
    request, send_from_directory, session, url_for,
)
from quick_entry import match_entries
from translations import ZH
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
MAX_STOCK = 999_999_999
CENT = Decimal("0.01")


class InputError(ValueError):
    """A validation message safe to display to an operator."""


def connect(path):
    connection = sqlite3.connect(path, timeout=15)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def one(sql, params=()):
    return db().execute(sql, params).fetchone()


def rows(sql, params=()):
    return db().execute(sql, params).fetchall()


PERMISSIONS = {"checkout": "Checkout", "products": "Inventory", "customers": "Customers", "orders": "Orders"}
ROUTE_PERMISSION = {"product": "products", "customer": "customers", "search_items": "checkout", "match_sale_items": "checkout", "draft_sales_sheet": "checkout"}


def allowed(feature):
    return g.owner or feature == "settings" or feature in g.permissions


def load_identity():
    g.owner = False
    g.demo_guest = False
    g.permissions = set()
    identity = session.get("uid")
    if identity is not None:
        user = one("SELECT u.*,s.permissions FROM users u LEFT JOIN staff_access s USING(user_id) WHERE u.user_id=?", (identity,))
    elif "user" in session:
        # Old signed owner sessions can be upgraded. New staff sessions always carry a numeric ID.
        user = one("""SELECT u.*,s.permissions FROM users u LEFT JOIN staff_access s USING(user_id)
                      WHERE u.username=? AND s.user_id IS NULL""", (session["user"],))
        if current_app.config.get("LAYOUT_DEMO") and session["user"] == "layout-demo":
            user = None
    else:
        user = None
    if user:
        session.update(uid=user["user_id"], user=user["username"])
        g.owner = user["permissions"] is None
        g.permissions = set((user["permissions"] or "").split())
    elif current_app.config.get("LAYOUT_DEMO") and not one("SELECT 1 FROM users LIMIT 1"):
        session.pop("uid", None)
        session["user"] = "layout-demo"
        g.owner = g.demo_guest = True
    else:
        session.pop("user", None)
        session.pop("uid", None)


def preferences():
    if "preferences" not in g:
        values = dict(rows("SELECT name,value FROM app_settings WHERE name IN ('language','store_name')"))
        values.setdefault("language", "zh" if current_app.config.get("LAYOUT_DEMO") else "en")
        values.setdefault("store_name", "RetailFlow")
        g.preferences = values
    return g.preferences


def tr(text, **values):
    template = ZH.get(text, text) if preferences()["language"] == "zh" else text
    return template.format(**values) if values else template


def field_label(label):
    if preferences()["language"] == "zh":
        return ZH.get(label.capitalize(), ZH.get(label, label))
    return label


def field(name, label, limit=120, required=False):
    value = request.form.get(name, "").strip()
    if required and not value:
        raise InputError(tr("Enter a {label}.", label=field_label(label.lower())))
    if len(value) > limit:
        raise InputError(tr("{label} must be {limit} characters or fewer.", label=field_label(label), limit=limit))
    return value


def whole(value, label, minimum=0, maximum=MAX_STOCK):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise InputError(tr("Enter a whole number for {label}.", label=field_label(label))) from None
    if not minimum <= number <= maximum:
        raise InputError(tr("{label} must be between {minimum:,} and {maximum:,}.", label=field_label(label.capitalize()), minimum=minimum, maximum=maximum))
    return number


def amount(name, raw):
    try:
        value = Decimal(raw)
        if (value.is_finite() and 0 <= value <= 9_999_999
                and value == value.quantize(CENT)):
            return str(value.quantize(CENT))
    except (InvalidOperation, ValueError):
        pass
    raise InputError(tr("Enter a valid {label} with up to two decimal places.", label=field_label(name)))


def money(value):
    return f"{Decimal(str(value or 0)):,.2f}"


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(32)
    return session["csrf"]


def page(view, **data):
    return render_template("retailflow.html", view=view, **data)


def record(table, key, ident):
    # Table and column names are internal constants at every call site.
    row = one(f"SELECT * FROM {table} WHERE {key} = ?", (ident,))
    if row is None:
        abort(404)
    return row


ORDER_LIST = """
    SELECT o.*, COALESCE(c.name, 'Walk-in') AS customer_name
    FROM orders o LEFT JOIN customers c ON c.customer_id = o.customer_id
"""


def create_app(database=None):
    app = Flask(__name__, template_folder=str(ROOT), static_folder=None)
    path = Path(database or os.environ.get("RETAILFLOW_DB") or ROOT / "instance" / "retailflow.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as connection, connection:
        connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        connection.execute("INSERT OR IGNORE INTO app_settings VALUES ('session_key', ?)",
                           (secrets.token_hex(32),))
        secret = connection.execute("SELECT value FROM app_settings WHERE name='session_key'").fetchone()[0]
    app.config.update(DATABASE=str(path), SECRET_KEY=secret, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", MAX_CONTENT_LENGTH=256 * 1024)
    app.jinja_env.filters["money"] = money
    app.jinja_env.globals.update(csrf_token=csrf_token, tr=tr, preferences=preferences, allowed=allowed, permission_labels=PERMISSIONS)

    @app.teardown_appcontext
    def close_connection(_error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.before_request
    def check_access():
        if request.endpoint in (None, "stylesheet"):
            return
        load_identity()
        if request.method == "POST":
            supplied = request.form.get("csrf", "").encode()
            expected = session.get("csrf", "").encode()
            if not expected or not secrets.compare_digest(expected, supplied):
                abort(400, tr("This form has expired. Reload the page and try again."))
        if request.endpoint != "access" and "user" not in session:
            if request.method == "GET":
                session["after_login"] = url_for(request.endpoint, **(request.view_args or {}))
            return redirect(url_for("access"))

        if request.endpoint in ("access", "logout", "settings", "home", "order"):
            return
        if not allowed(ROUTE_PERMISSION.get(request.endpoint, request.endpoint)):
            abort(403)

    @app.errorhandler(403)
    def permission_denied(_error):
        return page("denied"), 403

    @app.get("/retailflow.css")
    def stylesheet():
        return send_from_directory(ROOT, "retailflow.css")

    @app.route("/access", methods=["GET", "POST"])
    def access():
        if "user" in session:
            return redirect(session.pop("after_login", None) or url_for("home"))
        setup = one("SELECT 1 FROM users LIMIT 1") is None
        if request.method == "POST":
            try:
                username = field("username", "username", 80, True)
                password = request.form.get("password", "")
                if len(password) > 256:
                    raise InputError(tr("Use a password of 256 characters or fewer."))
                if request.form.get("mode") == "setup":
                    if len(password) < 10:
                        raise InputError(tr("Use at least 10 characters for the password."))
                    with db():
                        db().execute("BEGIN IMMEDIATE")
                        if one("SELECT 1 FROM users LIMIT 1"):
                            raise InputError(tr("The owner account already exists. Sign in to continue."))
                        db().execute("INSERT INTO users(username,password_hash) VALUES (?,?)",
                                     (username, generate_password_hash(password)))
                else:
                    user = one("SELECT * FROM users WHERE username=?", (username,))
                    if user is None or not check_password_hash(user["password_hash"], password):
                        raise InputError(tr("The username or password is incorrect."))
                destination = session.pop("after_login", None)
                session.clear()
                session["user"] = username
                session["uid"] = one("SELECT user_id FROM users WHERE username=?", (username,))["user_id"]
                return redirect(destination or url_for("home"))
            except InputError as error:
                flash(str(error), "error")
                setup = one("SELECT 1 FROM users LIMIT 1") is None
        return page("access", setup=setup)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("access"))

    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            if not g.owner:
                abort(403)
            try:
                name = field("store_name", "store name", 80, True)
                language = request.form.get("language")
                if language not in ("en", "zh"):
                    raise InputError(tr("Choose English or Chinese."))
                with db():
                    db().executemany(
                        "INSERT INTO app_settings(name,value) VALUES (?,?) "
                        "ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                        [("store_name", name), ("language", language)],
                    )
                g.pop("preferences", None)
                flash(tr("Settings saved."), "success")
                return redirect(url_for("settings"), code=303)
            except InputError as error:
                flash(str(error), "error")
        staff = rows("SELECT user_id,username,permissions FROM staff_access JOIN users USING(user_id) ORDER BY username") if g.owner else []
        return page("settings", staff=staff)

    @app.post("/settings/staff")
    def staff_action():
        if not g.owner:
            abort(403)
        action = request.form.get("action")
        try:
            with db():
                db().execute("BEGIN IMMEDIATE")
                grants = set(request.form.getlist("permissions"))
                if grants - PERMISSIONS.keys():
                    raise InputError(tr("Choose valid permissions."))
                rights = " ".join(sorted(grants))
                if action in ("claim", "add"):
                    if (action == "claim") != g.demo_guest or (g.demo_guest and one("SELECT 1 FROM users LIMIT 1")):
                        abort(403)
                    username = field("username", "username", 80, True)
                    password = request.form.get("password", "")
                    if not 10 <= len(password) <= 256:
                        raise InputError(tr("Use a password of 10 to 256 characters."))
                    uid = db().execute("INSERT INTO users(username,password_hash) VALUES (?,?)",
                                       (username, generate_password_hash(password))).lastrowid
                    if action == "add":
                        db().execute("INSERT INTO staff_access VALUES (?,?)", (uid, rights))
                elif action in ("update", "delete"):
                    uid = whole(request.form.get("uid"), "user ID", 1, 2**63-1)
                    if not one("SELECT 1 FROM staff_access WHERE user_id=?", (uid,)):
                        abort(404)
                    if action == "update":
                        db().execute("UPDATE staff_access SET permissions=? WHERE user_id=?", (rights, uid))
                    else:
                        db().execute("DELETE FROM users WHERE user_id=?", (uid,))
                else:
                    abort(400)
            if action == "claim":
                session.clear()
                session.update(uid=uid, user=username)
            flash(tr("Changes saved."), "success")
        except sqlite3.IntegrityError:
            flash(tr("That username is already taken."), "error")
        except InputError as error:
            flash(str(error), "error")
        return redirect(url_for("settings", _anchor="staff"), code=303)

    @app.get("/")
    def home():
        if not g.owner:
            destination = next((key for key in PERMISSIONS if allowed(key)), "settings")
            return redirect(url_for(destination))
        today = one("""SELECT COUNT(*) AS orders, COALESCE(SUM(total_amount),0) AS sales
                       FROM orders WHERE date(order_date,'localtime')=date('now','localtime')""")
        inventory = one("SELECT COUNT(*) AS products, COUNT(CASE WHEN stock<=5 THEN 1 END) AS low FROM products")
        recent = rows(ORDER_LIST + " ORDER BY o.order_id DESC LIMIT 5")
        low = rows("SELECT * FROM products WHERE stock<=5 ORDER BY stock,name LIMIT 6")
        return page("home", today=today, inventory=inventory, recent=recent, low=low)

    @app.get("/products")
    def products():
        query = request.args.get("q", "").strip()
        matches = rows("""SELECT * FROM products WHERE instr(lower(name),lower(?))>0
                          OR instr(lower(COALESCE(category,'')),lower(?))>0 ORDER BY name,product_id""",
                       (query, query))
        return page("products", products=matches, query=query)

    @app.route("/products/new", methods=["GET", "POST"])
    @app.route("/products/<int:ident>", methods=["GET", "POST"])
    def product(ident=None):
        item = record("products", "product_id", ident) if ident is not None else None
        if request.method == "POST":
            try:
                with db():
                    if request.form.get("action") == "adjust" and item is not None:
                        delta = whole(request.form.get("delta"), "adjustment", -MAX_STOCK)
                        if delta == 0:
                            raise InputError(tr("Enter a positive or negative stock adjustment."))
                        updated = db().execute("""UPDATE products SET stock=stock+?
                            WHERE product_id=? AND stock+? BETWEEN 0 AND ?""",
                            (delta, ident, delta, MAX_STOCK))
                        if updated.rowcount != 1:
                            raise InputError(tr("This adjustment would put stock outside the allowed range."))
                    else:
                        values = (field("name", "product name", required=True),
                                  field("category", "category"), amount("price", request.form.get("price", "")), amount("cost", request.form.get("cost", "")))
                        if item is None:
                            stock = whole(request.form.get("stock"), "opening stock")
                            db().execute("INSERT INTO products(name,category,price,cost,stock) VALUES (?,?,?,?,?)",
                                         (*values, stock))
                        else:
                            db().execute("UPDATE products SET name=?,category=?,price=?,cost=? WHERE product_id=?",
                                         (*values, ident))
                flash(tr("Inventory updated."), "success")
                return redirect(url_for("products"))
            except InputError as error:
                flash(str(error), "error")
        return page("product", item=item)

    @app.get("/customers")
    def customers():
        query = request.args.get("q", "").strip()
        matches = rows("""SELECT c.*, COUNT(o.order_id) AS orders FROM customers c
                          LEFT JOIN orders o ON c.customer_id=o.customer_id
                          WHERE instr(lower(c.name || ' ' || COALESCE(c.email,'') || ' ' || COALESCE(c.phone,'')),lower(?))>0
                          GROUP BY c.customer_id ORDER BY c.name,c.customer_id""", (query,))
        return page("customers", customers=matches, query=query)

    @app.route("/customers/new", methods=["GET", "POST"])
    @app.route("/customers/<int:ident>", methods=["GET", "POST"])
    def customer(ident=None):
        item = record("customers", "customer_id", ident) if ident is not None else None
        if request.method == "POST":
            try:
                email = field("email", "email", 254).lower() or None
                if email and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                    raise InputError(tr("Enter a valid email address."))
                values = (field("name", "customer name", required=True), email, field("phone", "phone", 60))
                with db():
                    if item is None:
                        db().execute("INSERT INTO customers(name,email,phone) VALUES (?,?,?)", values)
                    else:
                        db().execute("UPDATE customers SET name=?,email=?,phone=? WHERE customer_id=?", (*values, ident))
                flash(tr("Customer saved."), "success")
                return redirect(url_for("customers"))
            except sqlite3.IntegrityError:
                flash(tr("This email belongs to another customer."), "error")
            except InputError as error:
                flash(str(error), "error")
        history = rows(ORDER_LIST + " WHERE o.customer_id=? ORDER BY o.order_id DESC", (ident,)) if item and allowed("orders") else []
        return page("customer", item=item, history=history)

    @app.route("/checkout", methods=["GET", "POST"])
    def checkout():
        ticket = secrets.token_hex(16)
        lines = []
        chosen = request.form.get("customer", "")
        note = request.form.get("note", "")
        revision = request.form.get("revision", "0")
        if request.method == "GET" and request.args.get("draft"):
            ticket = request.args["draft"]
            saved = picking_list(ticket)
            if saved is None:
                receipt = one("SELECT order_id FROM checkout_tickets WHERE ticket=?", (ticket,))
                if receipt:
                    return redirect(url_for("order", ident=receipt["order_id"]))
                abort(404)
            data = json.loads(saved["payload"])
            lines, chosen, note = data["lines"], data["customer"], data["note"]
            revision = saved["revision"]
        if request.method == "POST":
            try:
                if "cart" in request.form:
                    lines = json.loads(request.form["cart"])
                    if not isinstance(lines, list) or len(lines) > 300 or any(not isinstance(line, dict) for line in lines):
                        lines = []
                        raise InputError(tr("Review the cart and submit again."))
                else:
                    # Forms opened before the checkout update still submit qty_<product ID>.
                    lines = [{"id": key[4:], "qty": value} for key, value in request.form.items()
                             if key.startswith("qty_") and value.strip() not in ("", "0")]
                ticket = request.form.get("ticket", "")
                if not re.fullmatch(r"[0-9a-f]{32}", ticket):
                    ticket = secrets.token_hex(16)
                    raise InputError(tr("Review the cart and submit again."))
                note = field("note", "order note", 1000)
                revision = whole(revision, "revision", 0)
                action = request.form.get("action")
                if action in ("draft", "print"):
                    completed = save_picking_list(ticket, revision, chosen, note, lines)
                    if action == "print":
                        return redirect(url_for("draft_sales_sheet", ticket=ticket, print_now=1), code=303)
                    if completed:
                        return redirect(url_for("order", ident=completed), code=303)
                    flash(tr("Picking list saved."), "success")
                    return redirect(url_for("checkout", draft=ticket), code=303)
                ident = save_order(ticket, chosen, lines, note, revision)
                return redirect(url_for("order", ident=ident), code=303)
            except (json.JSONDecodeError, RecursionError):
                lines = []
                flash(tr("Review the cart and submit again."), "error")
            except InputError as error:
                flash(str(error), "error")
        people = rows("SELECT customer_id,name FROM customers ORDER BY name,customer_id")
        drafts = rows("""SELECT ticket,caption,updated_at FROM picking_lists
                         WHERE ? OR cashier_id=? ORDER BY updated_at DESC,rowid DESC""",
                      (int(g.owner), session.get("uid")))
        return page("checkout", customers=people, ticket=ticket, cart=lines, chosen=chosen, note=note,
                    revision=revision, drafts=drafts)

    @app.get("/checkout/sales-sheet/<ticket>")
    def draft_sales_sheet(ticket):
        saved = picking_list(ticket)
        if not saved:
            receipt = one("SELECT order_id FROM checkout_tickets WHERE ticket=?", (ticket,))
            if not receipt:
                abort(404)
            return redirect(url_for("order", ident=receipt["order_id"], sheet=1,
                                    print_now=int(request.args.get("print_now") == "1")))
        lines = json.loads(saved["payload"])["lines"]
        return render_template("sales_sheet.html", lines=lines, back=url_for("checkout", draft=ticket),
                               back_label="Review picking list")

    @app.post("/checkout/match")
    def match_sale_items():
        phrase = request.form.get("phrase", "").strip()
        if len(phrase) > 800:
            abort(400)
        products = rows("SELECT product_id AS id,name,price,stock FROM products") if phrase else []
        return jsonify(match_entries(phrase, products))

    @app.get("/checkout/products")
    def search_items():
        query = request.args.get("q", "").strip()
        if not query:
            return jsonify([])
        matches = rows("""SELECT product_id AS id,name,price,stock FROM products
                          WHERE instr(lower(name),lower(?))>0 OR instr(lower(COALESCE(category,'')),lower(?))>0
                          OR CAST(product_id AS TEXT)=? ORDER BY name,product_id""", (query,query,query))
        return jsonify([dict(row) for row in matches])

    @app.get("/orders")
    def orders():
        query = request.args.get("q", "").strip()
        history = rows(ORDER_LIST + """ WHERE CAST(o.order_id AS TEXT)=?
                    OR instr(lower(COALESCE(c.name,?)),lower(?))>0 ORDER BY o.order_id DESC""",
                       (query.lstrip("#"), tr("Walk-in"), query))
        return page("orders", orders=history, query=query)

    @app.get("/orders/<int:ident>")
    def order(ident):
        details = one("SELECT cashier_id,note FROM order_details WHERE order_id=?", (ident,))
        if not allowed("orders") and not (allowed("checkout") and details and details["cashier_id"] == session.get("uid")):
            abort(403)
        sale = one(ORDER_LIST + " WHERE o.order_id=?", (ident,))
        if sale is None:
            abort(404)
        lines = rows("""SELECT i.quantity,i.unit_price,COALESCE(s.name,p.name) AS name,i.item_id AS anchor,0 AS seq FROM order_items i
                        JOIN products p ON p.product_id=i.product_id
                        LEFT JOIN sold_names s ON s.item_id=i.item_id
                        WHERE i.order_id=? UNION ALL
                        SELECT quantity,unit_price,name,after_item,item_id FROM custom_order_items WHERE order_id=?
                        ORDER BY anchor,seq""", (ident,ident))
        if request.args.get("sheet") == "1":
            return render_template("sales_sheet.html", lines=lines, back=url_for("order", ident=ident),
                                   back_label="Receipt")
        specs = {(r["kind"], r["line_id"]): r["spec"] for r in
                 rows("SELECT kind,line_id,spec FROM receipt_specs WHERE order_id=?", (ident,))}
        lines = [dict(r, spec=specs.get(("custom", r["seq"]) if r["seq"] else ("catalog", r["anchor"]), ""))
                 for r in lines]
        return page("order", sale=sale, lines=lines, note=details["note"] if details else "")

    return app


def picking_list(ticket):
    saved = one("SELECT * FROM picking_lists WHERE ticket=?", (ticket,))
    if saved and not g.owner and saved["cashier_id"] != session.get("uid"):
        abort(403)
    return saved


def check_revision(ticket, revision):
    saved = picking_list(ticket)
    if revision != (saved["revision"] if saved else 0):
        raise InputError(tr("This list was updated. Reopen it from Saved picking lists."))
    return saved


def spec_text(entry):
    spec = str(entry.get("spec") or "").strip()
    if len(spec) > 240:
        raise InputError(tr("Use up to 240 characters for the specification."))
    return spec


def save_picking_list(ticket, revision, customer, note, lines):
    with db():
        db().execute("BEGIN IMMEDIATE")
        receipt = one("SELECT order_id FROM checkout_tickets WHERE ticket=?", (ticket,))
        if receipt:
            return receipt["order_id"]
        check_revision(ticket, revision)
        if not lines:
            raise InputError(tr("Add a product first."))
        normalized = []
        for entry in lines:
            name = str(entry.get("name") or "").strip()
            ident = entry.get("id")
            base = None
            if ident not in (None, ""):
                product = record("products", "product_id", whole(str(ident), "product ID", 1, 2**63-1))
                ident, name, base = product["product_id"], product["name"], product["price"]
            if not name or len(name) > 120:
                raise InputError(tr("Enter an item name of up to 120 characters."))
            raw_price = str(entry.get("price", "")).strip()
            price = amount("price", raw_price) if raw_price else ""
            qty = whole(str(entry.get("qty", "")).strip() or "1", "quantity", 1)
            normalized.append(dict(id=ident, name=name, qty=qty, spec=spec_text(entry), base=base, price=price))
        payload = json.dumps(dict(lines=normalized, customer=customer, note=note), ensure_ascii=False)
        caption = " · ".join(item["name"] for item in normalized[:3])
        db().execute("""INSERT INTO picking_lists(ticket,cashier_id,caption,payload,revision)
                        VALUES (?,?,?,?,1) ON CONFLICT(ticket) DO UPDATE SET caption=excluded.caption,
                        payload=excluded.payload,revision=revision+1,updated_at=CURRENT_TIMESTAMP""",
                     (ticket, session.get("uid"), caption, payload))
    return None


def save_order(ticket, customer_id, lines, note, revision=0):
    with db():
        # Serialize stock checks and writes. A repeated checkout returns its first receipt.
        db().execute("BEGIN IMMEDIATE")
        previous = one("SELECT order_id FROM checkout_tickets WHERE ticket=?", (ticket,))
        if previous:
            return previous["order_id"]
        check_revision(ticket, revision)
        if not lines:
            raise InputError(tr("Enter a quantity for at least one product."))
        person = whole(customer_id, "customer ID", 1, 2**63-1) if customer_id else None
        if person and not one("SELECT 1 FROM customers WHERE customer_id=?", (person,)):
            raise InputError(tr("Choose an existing customer."))
        order_id = db().execute("INSERT INTO orders(customer_id) VALUES (?)", (person,)).lastrowid
        total = Decimal("0.00")
        anchor = 0
        for entry in lines:
            count = whole(str(entry.get("qty", "")).strip() or "1", "quantity", 1)
            spec = spec_text(entry)
            raw_id = entry.get("id")
            raw_price = str(entry.get("price", "")).strip()
            if raw_id in (None, ""):
                name = str(entry.get("name") or "").strip()
                if not name or len(name) > 120:
                    raise InputError(tr("Enter an item name of up to 120 characters."))
                if not raw_price:
                    raise InputError(tr("Price pending for {name}. Enter a price to complete the sale, or save the picking list.", name=name))
                price = Decimal(amount("price", raw_price))
                line_id = db().execute("""INSERT INTO custom_order_items(order_id,after_item,name,quantity,unit_price)
                                VALUES (?,?,?,?,?)""", (order_id, anchor, name, count, str(price))).lastrowid
                kind = "custom"
            else:
                ident = whole(str(raw_id), "product ID", 1, 2**63-1)
                product = one("SELECT * FROM products WHERE product_id=?", (ident,))
                if product is None or count > product["stock"]:
                    name = product["name"] if product else tr("An item")
                    raise InputError(tr("{name} has insufficient stock. Review the quantities.", name=name))
                price = Decimal(amount("price", raw_price)) if raw_price else Decimal(str(product["price"])).quantize(CENT)
                db().execute("UPDATE products SET stock=stock-? WHERE product_id=?", (count, ident))
                anchor = db().execute("""INSERT INTO order_items(order_id,product_id,quantity,unit_price)
                                          VALUES (?,?,?,?)""", (order_id, ident, count, str(price))).lastrowid
                db().execute("INSERT INTO sold_names VALUES (?,?)", (anchor, product["name"]))
                line_id, kind = anchor, "catalog"
            if spec:
                db().execute("INSERT INTO receipt_specs VALUES (?,?,?,?)", (order_id, kind, line_id, spec))
            total += price * count
            if total > Decimal("99999999999.99"):
                raise InputError(tr("This order exceeds the maximum receipt total."))
        db().execute("INSERT INTO order_details VALUES (?,?,?)", (order_id, session.get("uid"), note))
        db().execute("UPDATE orders SET total_amount=? WHERE order_id=?", (str(total), order_id))
        db().execute("INSERT INTO checkout_tickets VALUES (?,?)", (ticket, order_id))
        db().execute("DELETE FROM picking_lists WHERE ticket=?", (ticket,))
    return order_id


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=int(os.environ.get("RETAILFLOW_PORT", "5050")))
