"""Integration checks using the public Flask routes and isolated SQLite databases."""
import re
import sqlite3
import tempfile
import unittest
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

    def test_customer_edit_and_duplicate_email(self):
        self.post("/customers/new", name="Aster", email="a@example.test")
        duplicate = self.post("/customers/new", name="Berry", email="A@EXAMPLE.TEST")
        self.assertIn(b"another customer", duplicate.data)
        self.assertIn(b"Customer saved", self.post("/customers/1", name="New name", phone="+123").data)
        self.assertIn(b"New name", self.web.get("/customers?q=123").data)
        self.assertEqual(self.result("SELECT count(*) FROM customers"), [(1,)])


if __name__ == "__main__":
    unittest.main()
