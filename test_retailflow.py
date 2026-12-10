"""Integration checks using the public Flask routes and isolated SQLite databases."""
import json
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

    def test_store_settings_and_optional_contact_details(self):
        settings = self.post("/settings", store_name="青禾", language="zh").get_data(as_text=True)
        self.assertIn('lang="zh-CN"', settings)
        self.assertIn("设置已保存", settings)
        self.assertIn("语言 / Language", settings)
        self.assertIn("语言 / Language", self.post("/settings", store_name="青禾", language="en").get_data(as_text=True))
        self.post("/settings", store_name="青禾", language="zh")
        for route, label in [("/", "门店概览"), ("/products/new", "售价"), ("/checkout", "结账"),
                             ("/customers/new", "邮箱（选填）"), ("/orders", "订单")]:
            page = self.web.get(route).get_data(as_text=True)
            self.assertIn(label, page)
            self.assertIn("青禾", page)
        self.assertIn("请填写客户姓名", self.post("/customers/new", name="  ").get_data(as_text=True))
        for name in ("甲", "乙"):
            self.assertIn("客户资料已保存", self.post("/customers/new", name=name).get_data(as_text=True))
        self.assertEqual(self.result("SELECT email,phone FROM customers"), [(None, ""), (None, "")])
        self.assertIn("请选择", self.post("/settings", store_name="Other", language="de").get_data(as_text=True))
        another = create_app(self.path).test_client()
        self.assertIn("青禾", another.get("/access").get_data(as_text=True))
        self.assertIn("登录", another.get("/access").get_data(as_text=True))
        self.assertIn(b"Settings saved.", self.post("/settings", store_name="Cedar", language="en").data)
        self.assertIn(b'lang="en"', self.web.get("/").data)

    def test_price_changes_apply_to_future_sales(self):
        self.add()
        self.post("/checkout", ticket=self.ticket(), qty_1="1")
        self.post("/products/1", name="New blend", category="Tea", price="4.25", cost="1.15")
        self.post("/checkout", ticket=self.ticket(), qty_1="1")
        self.assertEqual(self.result("SELECT total_amount FROM orders ORDER BY order_id"), [(2.35,), (4.25,)])
        self.assertIn(b"Coffee", self.web.get("/orders/1").data)
        self.assertIn(b"New blend", self.web.get("/orders/2").data)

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

    def test_search_manual_lines_price_override_and_note(self):
        self.add("Coffee", "2.35", "3")
        self.add("Coffee mug", "4.00", "0")
        self.assertNotIn(b"Coffee mug", self.web.get("/checkout").data)
        self.assertEqual(self.web.get("/checkout/products").json, [])
        self.assertEqual(len(self.web.get("/checkout/products?q=coffee").json), 2)
        cart = [{"name": "Delivery", "price": "1.20", "qty": 1},
                {"id": 1, "price": "1.75", "qty": 2},
                {"name": "Wrapping", "price": "0", "qty": 1},
                {"id": 1, "price": "", "qty": 1}]
        fields = dict(ticket=self.ticket(), cart=json.dumps(cart), note="Package separately")
        for _ in range(2):
            receipt = self.post("/checkout", **fields)
            self.assertIn(b"7.05", receipt.data)
            self.assertIn(b"Package separately", receipt.data)
        self.assertEqual(self.result("SELECT price,stock FROM products WHERE product_id=1"), [(2.35, 0)])
        self.assertEqual(self.result("SELECT count(*) FROM orders"), [(1,)])
        self.assertEqual(self.result("SELECT count(*) FROM products"), [(2,)])
        self.assertEqual(self.result("SELECT count(*) FROM custom_order_items"), [(2,)])
        manual = [{"name": "Gift box", "price": "3.25", "qty": 1}]
        self.assertIn(b"Gift box", self.post("/checkout", ticket=self.ticket(), cart=json.dumps(manual)).data)
        manual.append({"name": "Other", "price": "-1", "qty": 1})
        self.assertIn(b"valid price", self.post("/checkout", ticket=self.ticket(), cart=json.dumps(manual)).data)
        self.assertEqual(self.result("SELECT count(*) FROM orders"), [(2,)])

    def test_owner_manages_staff_access_and_revocation(self):
        self.add()
        self.post("/checkout", ticket=self.ticket(), qty_1="1")
        self.post("/settings/staff", action="add", username="cashier", password="cashier-passphrase", permissions="checkout")
        uid = self.result("SELECT user_id FROM users WHERE username='cashier'")[0][0]
        cashier = self.app.test_client()
        token = hidden(cashier.get("/access"), "csrf")
        cashier.post("/access", data=dict(csrf=token, username="cashier", password="cashier-passphrase"))
        page = cashier.get("/checkout")
        token = hidden(page, "csrf")
        self.assertEqual(cashier.get("/").location, "/checkout")
        self.assertEqual(cashier.get("/customers").status_code, 403)
        self.assertEqual(cashier.get("/orders/1").status_code, 403)
        sale = cashier.post("/checkout", data=dict(csrf=token, ticket=hidden(page, "ticket"), qty_1="1"))
        self.assertEqual(cashier.get(sale.location).status_code, 200)
        self.assertNotIn(b'id="staff"', cashier.get("/settings").data)
        self.assertEqual(cashier.post("/settings/staff", data=dict(csrf=token, action="add")).status_code, 403)
        self.post("/settings/staff", action="update", uid=uid, permissions="products")
        self.assertEqual(cashier.get("/checkout/products?q=Coffee").status_code, 403)
        self.assertEqual(cashier.get("/products").status_code, 200)
        self.post("/settings/staff", action="delete", uid=uid)
        self.assertEqual(cashier.get("/products").location, "/access")
        self.assertEqual(self.web.get(sale.location).status_code, 200)
        self.assertEqual(self.result("SELECT count(*) FROM staff_access"), [(0,)])

    def test_preview_owner_enrollment_and_appearance(self):
        demo = create_app(self.path.parent / "preview.db")
        demo.config.update(LAYOUT_DEMO=True, TESTING=True)
        guest = demo.test_client()
        impostor = demo.test_client()
        impostor.get("/settings")
        page = guest.get("/settings")
        self.assertIn(b'name="font"', page.data)
        self.assertNotIn(b'id="layout-panel"', guest.get("/").data)
        guest.post("/settings/staff", data=dict(csrf=hidden(page,"csrf"), action="claim", username="owner", password="test-owner-passphrase"))
        self.assertIn(b'value="add"', guest.get("/settings").data)
        self.assertEqual(impostor.get("/settings").location, "/access")
        self.assertEqual(demo.test_client().get("/checkout").location, "/access")

    def test_quick_entry_matching_and_quantities(self):
        self.add("手冲咖啡滤杯")
        self.add("帆布提袋")
        self.add("玻璃杯")
        self.add("3M 胶带")
        self.add("Coffee filter")
        self.add("Coffee mug", stock="0")
        def match(phrase):
            return self.web.post("/checkout/match", data={"csrf": self.csrf, "phrase": phrase}).get_json()
        r = match("要买的包装，两个滤杯，一个帆布提袋")
        self.assertEqual([(v["selected"],v["qty"]) for v in r], [(None,1),(1,2),(2,1)])
        self.assertEqual([(v["selected"],v["qty"]) for v in match("滤杯十二个和帆布提袋 x3")], [(1,12),(2,3)])
        self.assertEqual(match("3M 胶带")[0]["selected"], 4)
        self.assertEqual(match("three coffee filters")[0]["selected"], 5)
        self.assertIsNone(match("杯")[0]["selected"])
        self.assertIsNone(match("Coffee mug")[0]["selected"])
        self.assertEqual(match("Coffee mug")[0]["options"][0]["stock"], 0)
        self.assertFalse(match("全新定制礼物")[0]["options"])
        self.assertEqual(self.result("SELECT count(*) FROM orders"), [(0,)])

    def test_matching_requires_checkout_permission(self):
        self.post("/settings/staff", action="add", username="helper", password="helper-test-password", permissions="products")
        helper = self.app.test_client()
        helper.post("/access", data=dict(csrf=hidden(helper.get("/access"),"csrf"), username="helper", password="helper-test-password"))
        token = hidden(helper.get("/products"),"csrf")
        self.assertEqual(helper.post("/checkout/match", data=dict(csrf=token, phrase="two cups")).status_code,403)

    def test_optional_picking_list_and_receipt_specs(self):
        self.add("矿泉水", "2.50", "8")
        ticket = self.ticket()
        raw = [{"name": "包装"}, {"id": 1, "qty": "3", "spec": "500毫升"}]
        data = dict(ticket=ticket, cart=json.dumps(raw))
        self.assertIn(b"Picking list saved", self.post("/checkout", action="draft", **data).data)
        saved = self.web.get("/checkout?draft=" + ticket).get_data(as_text=True)
        self.assertIn('name="revision" value="1"', saved)
        self.assertEqual(self.result("SELECT stock FROM products"), [(8,)])
        self.assertEqual(self.result("SELECT COUNT(*) FROM orders"), [(0,)])
        self.assertIn(b"Price pending", self.post("/checkout", revision="1", **data).data)
        raw[0].update(price="0", spec="已复核")
        data["cart"] = json.dumps(raw)
        self.post("/checkout", action="draft", revision="1", **data)
        self.assertIn(b"list was updated", self.post("/checkout", revision="1", **data).data)
        for _ in range(2):
            receipt = self.post("/checkout", revision="2", **data).get_data(as_text=True)
            self.assertIn("500毫升", receipt)
            self.assertIn("已复核", receipt)
            self.assertIn("7.50", receipt)
        self.assertEqual(self.result("SELECT stock FROM products"), [(5,)])
        self.assertEqual(self.result("SELECT count(*) FROM picking_lists"), [(0,)])
        self.assertEqual(self.result("SELECT quantity FROM custom_order_items"), [(1,)])

    def test_quantity_specs_and_typo_suggestions(self):
        for name in ("矿泉水","苹果","香蕉","滤杯","3M 胶带"):
            self.add(name)
        def parse(text):
            return self.web.post("/checkout/match", data={"csrf":self.csrf,"phrase":text}).get_json()
        for phrase in ("矿泉水500毫升3瓶","3瓶矿泉水500毫升","矿泉水 500毫升 3"):
            r = parse(phrase)[0]
            self.assertEqual((r["name"], r["qty"], r["spec"], r["selected"]), ("矿泉水",3,"500毫升",1))
        for phrase in ("苹果2 香蕉3","2苹果3香蕉"):
            self.assertEqual([(r["selected"],r["qty"]) for r in parse(phrase)],[(2,2),(3,3)])
        r = parse("滤怀2")[0]
        self.assertEqual((r["qty"],r["typo"],r["selected"]), (2,True,None))
        self.assertEqual(r["options"][0]["name"], "滤杯")
        r = parse("矿泉水3瓶 规格 拿货已核对")[0]
        self.assertEqual((r["qty"],r["spec"]),(3,"拿货已核对"))
        self.assertEqual(parse("3M 胶带")[0]["qty"],1)

    def test_print_sales_sheet_before_pricing_then_settle(self):
        self.add("Tea", price="23.45", stock="5")
        ticket = self.ticket()
        cart = [{"name": "Packing", "qty": "2"}, {"id": 1, "qty": "3", "price": ""}]
        data = dict(ticket=ticket, cart=json.dumps(cart), note="Private order note")
        response = self.post("/checkout", action="print", **data)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("window.print()", html)
        self.assertIn('name="viewport"', html)
        self.assertIn("<td>Packing</td><td class=\"num\">2</td>", html)
        self.assertIn("<td>Tea</td><td class=\"num\">3</td>", html)
        for value in ("23.45", "Private order note", "Unit price", "Cart total"):
            self.assertNotIn(value, html)
        self.assertEqual(self.result("SELECT count(*) FROM orders"), [(0,)])
        self.assertEqual(self.result("SELECT stock FROM products"), [(5,)])
        reprint = self.web.get("/checkout/sales-sheet/" + ticket)
        self.assertEqual(reprint.status_code, 200)
        self.assertNotIn(b"history.replaceState", reprint.data)
        self.assertEqual(self.result("SELECT count(*) FROM picking_lists"), [(1,)])
        cart[0]["price"] = "1.75"
        data["cart"] = json.dumps(cart)
        self.post("/checkout", action="complete", revision="1", **data)
        receipt_sheet = self.web.get("/checkout/sales-sheet/" + ticket, follow_redirects=True)
        self.assertIn(b"Sales sheet", receipt_sheet.data)
        self.assertNotIn(b"23.45", receipt_sheet.data)
        self.assertEqual(self.result("SELECT count(*) FROM orders"), [(1,)])
        self.assertEqual(self.result("SELECT stock FROM products"), [(2,)])

    def test_sales_sheet_access(self):
        self.add()
        ticket = self.ticket()
        self.post("/checkout", action="print", ticket=ticket, cart=json.dumps([{"name":"Private item","qty":2}]))
        self.post("/settings/staff", action="add", username="worker", password="worker-test-password", permissions="checkout")
        other = self.app.test_client()
        other.post("/access", data=dict(csrf=hidden(other.get("/access"),"csrf"), username="worker", password="worker-test-password"))
        self.assertEqual(other.get("/checkout/sales-sheet/"+ticket).status_code, 403)
        self.assertEqual(other.get("/checkout/sales-sheet/unknown").status_code, 404)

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
