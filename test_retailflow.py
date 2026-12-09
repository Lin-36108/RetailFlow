"""Integration checks using the public Flask routes and isolated SQLite databases."""
import re
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from app import create_app


def hidden(response, name):
    pattern = rf'name="{name}" value="([^"]+)"'
    return re.search(pattern, response.get_data(as_text=True)).group(1)


class StoreTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.db"
        self.app = create_app(self.path)
        self.app.testing = True
        self.web = self.app.test_client()
        token = hidden(self.web.get("/access"), "csrf")
        self.credentials = {"username": "tester", "password": "test-only-passphrase"}
        response = self.web.post("/access", data=dict(self.credentials, csrf=token, mode="setup"))
        self.assertEqual(response.status_code, 302)
        self.csrf = hidden(self.web.get("/"), "csrf")

    def post(self, path, **fields):
        return self.web.post(path, data=dict(csrf=self.csrf, **fields), follow_redirects=True)

    def add(self, name="Coffee", price="2.35", stock="6"):
        result = self.post("/products/new", name=name, price=price, cost="1.00", stock=stock)
        self.assertIn(b"Inventory updated", result.data)

    def ticket(self):
        return hidden(self.web.get("/checkout"), "ticket")

    def result(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def test_access_and_persistence(self):
        self.assertEqual(self.web.post("/logout").status_code, 400)
        self.post("/logout")
        self.assertEqual(self.web.get("/products").location, "/access")
        token = hidden(self.web.get("/access"), "csrf")
        repeated = self.web.post("/access", data=dict(self.credentials, csrf=token, mode="setup"))
        self.assertIn(b"already exists", repeated.data)
        other = create_app(self.path).test_client()
        token = hidden(other.get("/access"), "csrf")
        wrong = other.post("/access", data=dict(username="tester", password="wrong", csrf=token))
        self.assertIn(b"incorrect", wrong.data)
        login = other.post("/access", data=dict(self.credentials, csrf=token), follow_redirects=True)
        self.assertIn(b"Store overview", login.data)

    def test_inventory_adjustment_and_validation(self):
        self.add()
        self.assertIn(b"Inventory updated", self.post("/products/1", action="adjust", delta="2").data)
        self.assertIn(b"outside the allowed range", self.post("/products/1", action="adjust", delta="-9").data)
        self.assertIn(b"valid price", self.post("/products/new", name="Bad", price="1.234", cost="0", stock="0").data)
        self.assertEqual(self.result("SELECT stock FROM products"), [(8,)])
        self.assertIn(b"Coffee", self.web.get("/products?q=coffee").data)
        self.assertIn(b"No matching products", self.web.get("/products?q=other").data)

    def test_sale_history_and_duplicate_submission(self):
        self.add()
        self.add("Bag", "0.10", "3")
        self.post("/customers/new", name="Aster", email="aster@example.test")
        ticket = self.ticket()
        fields = dict(ticket=ticket, customer="1", qty_1="2", qty_2="3")
        for _ in range(2):
            receipt = self.post("/checkout", **fields)
            self.assertIn(b"Receipt #1", receipt.data)
            self.assertIn(b"5.00", receipt.data)
        self.assertEqual(self.result("SELECT stock FROM products ORDER BY product_id"), [(4,), (0,)])
        self.assertEqual(self.result("SELECT total_amount,customer_id FROM orders"), [(5.0, 1)])
        self.post("/products/1", name="Renamed", category="New", price="12.00", cost="0.20")
        receipt = self.web.get("/orders/1")
        self.assertIn(b"Coffee", receipt.data)
        self.assertNotIn(b"Renamed", receipt.data)
        self.assertIn(b"2.35", receipt.data)
        for path in ["/", "/orders?q=%231", "/orders?q=aster", "/customers/1"]:
            self.assertIn(b"/orders/1", self.web.get(path).data)
        self.assertIn(b"No matching orders", self.web.get("/orders?q=missing").data)

    def test_customer_edit_and_duplicate_email(self):
        self.post("/customers/new", name="Aster", email="a@example.test")
        duplicate = self.post("/customers/new", name="Berry", email="A@EXAMPLE.TEST")
        self.assertIn(b"another customer", duplicate.data)
        self.assertIn(b"Customer saved", self.post("/customers/1", name="New name", phone="+123").data)
        self.assertIn(b"New name", self.web.get("/customers?q=123").data)
        self.assertEqual(self.result("SELECT count(*) FROM customers"), [(1,)])

    def test_checkout_rollback(self):
        self.add()
        self.add("Milk", "1.25", "1")
        fields = dict(ticket=self.ticket(), customer="", qty_1="3", qty_2="2")
        self.assertIn(b"insufficient stock", self.post("/checkout", **fields).data)
        self.assertEqual(self.result("SELECT stock FROM products ORDER BY product_id"), [(6,), (1,)])
        self.assertEqual(self.result("SELECT COUNT(*) FROM orders"), [(0,)])
        fields["qty_2"] = "1"
        self.assertIn(b"8.30", self.post("/checkout", **fields).data)

    def test_competing_orders(self):
        self.add(stock="1")
        barrier = threading.Barrier(2)

        def buy(_):
            with self.app.test_client() as browser:
                token = hidden(browser.get("/access"), "csrf")
                browser.post("/access", data=dict(self.credentials, csrf=token))
                cart = browser.get("/checkout")
                data = dict(csrf=hidden(cart, "csrf"), ticket=hidden(cart, "ticket"), qty_1="1")
                barrier.wait(timeout=10)
                return browser.post("/checkout", data=data).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(buy, range(2))), [200, 303])
        self.assertEqual(self.result("SELECT stock FROM products"), [(0,)])
        self.assertEqual(self.result("SELECT COUNT(*) FROM orders"), [(1,)])

    def test_original_database_remains_readable(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("checkout_tickets", "sold_names", "app_settings"):
                db.execute(f"DROP TABLE {table}")
            db.execute("INSERT INTO products(name,price,cost,stock) VALUES ('Old SKU',1.20,0,0)")
            db.execute("INSERT INTO orders(total_amount) VALUES (1.20)")
            db.execute("INSERT INTO order_items(order_id,product_id,quantity,unit_price) VALUES(1,1,1,1.20)")
        browser = create_app(self.path).test_client()
        token = hidden(browser.get("/access"), "csrf")
        browser.post("/access", data=dict(self.credentials, csrf=token))
        self.assertIn(b"Old SKU", browser.get("/orders/1").data)
        self.assertEqual(self.result("SELECT total_amount FROM orders"), [(1.2,)])


if __name__ == "__main__":
    unittest.main()
