"""RetailFlow single-store sales and inventory application."""
import os
import re
import secrets
import sqlite3
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import (
    Flask, abort, current_app, flash, g, redirect, render_template,
    request, send_from_directory, session, url_for,
)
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


def field(name, label, limit=120, required=False):
    value = request.form.get(name, "").strip()
    if required and not value:
        raise InputError(f"Enter a {label.lower()}.")
    if len(value) > limit:
        raise InputError(f"{label} must be {limit} characters or fewer.")
    return value


def whole(value, label, minimum=0, maximum=MAX_STOCK):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise InputError(f"Enter a whole number for {label}.") from None
    if not minimum <= number <= maximum:
        raise InputError(f"{label.capitalize()} must be between {minimum:,} and {maximum:,}.")
    return number


def amount(name):
    try:
        value = Decimal(request.form.get(name, ""))
        if (value.is_finite() and 0 <= value <= 9_999_999
                and value == value.quantize(CENT)):
            return str(value.quantize(CENT))
    except (InvalidOperation, ValueError):
        pass
    raise InputError(f"Enter a valid {name} with up to two decimal places.")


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
    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.teardown_appcontext
    def close_connection(_error):
        connection = g.pop("db", None)
        if connection is not None:
            connection.close()

    @app.before_request
    def check_access():
        if request.endpoint in (None, "stylesheet"):
            return
        if request.method == "POST":
            supplied = request.form.get("csrf", "").encode()
            expected = session.get("csrf", "").encode()
            if not expected or not secrets.compare_digest(expected, supplied):
                abort(400, "This form has expired. Reload the page and try again.")
        if request.endpoint != "access" and "user" not in session:
            return redirect(url_for("access"))

    @app.get("/retailflow.css")
    def stylesheet():
        return send_from_directory(ROOT, "retailflow.css")

    @app.route("/access", methods=["GET", "POST"])
    def access():
        if "user" in session:
            return redirect(url_for("home"))
        setup = one("SELECT 1 FROM users LIMIT 1") is None
        if request.method == "POST":
            try:
                username = field("username", "username", 80, True)
                password = request.form.get("password", "")
                if len(password) > 256:
                    raise InputError("Use a password of 256 characters or fewer.")
                if request.form.get("mode") == "setup":
                    if len(password) < 10:
                        raise InputError("Use at least 10 characters for the password.")
                    with db():
                        db().execute("BEGIN IMMEDIATE")
                        if one("SELECT 1 FROM users LIMIT 1"):
                            raise InputError("The owner account already exists. Sign in to continue.")
                        db().execute("INSERT INTO users(username,password_hash) VALUES (?,?)",
                                     (username, generate_password_hash(password)))
                else:
                    user = one("SELECT * FROM users WHERE username=?", (username,))
                    if user is None or not check_password_hash(user["password_hash"], password):
                        raise InputError("The username or password is incorrect.")
                session.clear()
                session["user"] = username
                return redirect(url_for("home"))
            except InputError as error:
                flash(str(error), "error")
                setup = one("SELECT 1 FROM users LIMIT 1") is None
        return page("access", setup=setup)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("access"))

    @app.get("/")
    def home():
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
                            raise InputError("Enter a positive or negative stock adjustment.")
                        updated = db().execute("""UPDATE products SET stock=stock+?
                            WHERE product_id=? AND stock+? BETWEEN 0 AND ?""",
                            (delta, ident, delta, MAX_STOCK))
                        if updated.rowcount != 1:
                            raise InputError("This adjustment would put stock outside the allowed range.")
                    else:
                        values = (field("name", "product name", required=True),
                                  field("category", "category"), amount("price"), amount("cost"))
                        if item is None:
                            stock = whole(request.form.get("stock"), "opening stock")
                            db().execute("INSERT INTO products(name,category,price,cost,stock) VALUES (?,?,?,?,?)",
                                         (*values, stock))
                        else:
                            db().execute("UPDATE products SET name=?,category=?,price=?,cost=? WHERE product_id=?",
                                         (*values, ident))
                flash("Inventory updated.", "success")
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
                    raise InputError("Enter a valid email address.")
                values = (field("name", "customer name", required=True), email, field("phone", "phone", 60))
                with db():
                    if item is None:
                        db().execute("INSERT INTO customers(name,email,phone) VALUES (?,?,?)", values)
                    else:
                        db().execute("UPDATE customers SET name=?,email=?,phone=? WHERE customer_id=?", (*values, ident))
                flash("Customer saved.", "success")
                return redirect(url_for("customers"))
            except sqlite3.IntegrityError:
                flash("This email belongs to another customer.", "error")
            except InputError as error:
                flash(str(error), "error")
        history = rows(ORDER_LIST + " WHERE o.customer_id=? ORDER BY o.order_id DESC", (ident,)) if item else []
        return page("customer", item=item, history=history)

    @app.route("/checkout", methods=["GET", "POST"])
    def checkout():
        ticket = secrets.token_hex(16)
        quantities = {}
        chosen = ""
        if request.method == "POST":
            ticket = request.form.get("ticket", "")
            chosen = request.form.get("customer", "")
            try:
                if not re.fullmatch(r"[0-9a-f]{32}", ticket):
                    ticket = secrets.token_hex(16)
                    raise InputError("Review the cart and submit again.")
                quantities = {key[4:]: value for key, value in request.form.items()
                              if key.startswith("qty_") and value.strip() not in ("", "0")}
                ident = save_order(ticket, chosen, quantities)
                return redirect(url_for("order", ident=ident), code=303)
            except InputError as error:
                flash(str(error), "error")
        catalog = rows("SELECT * FROM products WHERE stock>0 ORDER BY name,product_id")
        people = rows("SELECT * FROM customers ORDER BY name,customer_id")
        return page("checkout", products=catalog, customers=people, ticket=ticket,
                    quantities=quantities, chosen=chosen)

    @app.get("/orders")
    def orders():
        query = request.args.get("q", "").strip()
        history = rows(ORDER_LIST + """ WHERE CAST(o.order_id AS TEXT)=?
                    OR instr(lower(COALESCE(c.name,'Walk-in')),lower(?))>0 ORDER BY o.order_id DESC""",
                       (query.lstrip("#"), query))
        return page("orders", orders=history, query=query)

    @app.get("/orders/<int:ident>")
    def order(ident):
        sale = one(ORDER_LIST + " WHERE o.order_id=?", (ident,))
        if sale is None:
            abort(404)
        lines = rows("""SELECT i.*, COALESCE(s.name,p.name) AS name FROM order_items i
                        JOIN products p ON p.product_id=i.product_id
                        LEFT JOIN sold_names s ON s.item_id=i.item_id
                        WHERE i.order_id=? ORDER BY i.item_id""", (ident,))
        return page("order", sale=sale, lines=lines)

    return app


def save_order(ticket, customer_id, quantities):
    with db():
        # Serialize stock checks and writes. A repeated checkout returns its first receipt.
        db().execute("BEGIN IMMEDIATE")
        previous = one("SELECT order_id FROM checkout_tickets WHERE ticket=?", (ticket,))
        if previous:
            return previous["order_id"]
        if not quantities:
            raise InputError("Enter a quantity for at least one product.")
        person = whole(customer_id, "customer ID", 1, 2**63-1) if customer_id else None
        if person and not one("SELECT 1 FROM customers WHERE customer_id=?", (person,)):
            raise InputError("Choose an existing customer.")
        order_id = db().execute("INSERT INTO orders(customer_id) VALUES (?)", (person,)).lastrowid
        total = Decimal("0.00")
        for key, value in quantities.items():
            ident = whole(key, "product ID", 1, 2**63-1)
            count = whole(value, "quantity", 1)
            product = one("SELECT * FROM products WHERE product_id=?", (ident,))
            if product is None or count > product["stock"]:
                name = product["name"] if product else "An item"
                raise InputError(f"{name} has insufficient stock. Review the quantities.")
            price = Decimal(str(product["price"])).quantize(CENT)
            total += price * count
            if total > Decimal("99999999999.99"):
                raise InputError("This order exceeds the maximum receipt total.")
            db().execute("UPDATE products SET stock=stock-? WHERE product_id=?", (count, ident))
            line = db().execute("""INSERT INTO order_items(order_id,product_id,quantity,unit_price)
                                   VALUES (?,?,?,?)""", (order_id, ident, count, str(price)))
            db().execute("INSERT INTO sold_names VALUES (?,?)", (line.lastrowid, product["name"]))
        db().execute("UPDATE orders SET total_amount=? WHERE order_id=?", (str(total), order_id))
        db().execute("INSERT INTO checkout_tickets VALUES (?,?)", (ticket, order_id))
    return order_id


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=int(os.environ.get("RETAILFLOW_PORT", "5050")))
