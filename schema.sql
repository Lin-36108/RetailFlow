
-- RetailFlow Database Schema

PRAGMA foreign_keys = ON;

-- 1. System users
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 2. Products
CREATE TABLE IF NOT EXISTS products (
    product_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT,
    price REAL NOT NULL CHECK (price >= 0),
    cost REAL NOT NULL CHECK (cost >= 0),
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 3. Customers
CREATE TABLE IF NOT EXISTS customers (
    customer_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT UNIQUE,
    phone TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 4. Orders
CREATE TABLE IF NOT EXISTS orders (
    order_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER,
    total_amount REAL NOT NULL DEFAULT 0,
    order_date TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (customer_id)
        REFERENCES customers(customer_id)
);

-- 5. Order items
CREATE TABLE IF NOT EXISTS order_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price REAL NOT NULL CHECK (unit_price >= 0),
    FOREIGN KEY (order_id)
        REFERENCES orders(order_id),
    FOREIGN KEY (product_id)
        REFERENCES products(product_id)
);

-- Additive tables support both new installations and the original schema.
CREATE TABLE IF NOT EXISTS app_settings (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkout_tickets (
    ticket TEXT PRIMARY KEY,
    order_id INTEGER UNIQUE NOT NULL REFERENCES orders(order_id)
);

CREATE TABLE IF NOT EXISTS sold_names (
    item_id INTEGER PRIMARY KEY REFERENCES order_items(item_id),
    name TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS order_items_by_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS orders_by_customer ON orders(customer_id);

CREATE TABLE IF NOT EXISTS staff_access (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    permissions TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_details (
    order_id INTEGER PRIMARY KEY REFERENCES orders(order_id),
    cashier_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS custom_order_items (
    item_id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    after_item INTEGER NOT NULL,
    name TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
    unit_price REAL NOT NULL CHECK(unit_price>=0)
);
CREATE INDEX IF NOT EXISTS custom_items_by_order ON custom_order_items(order_id);

CREATE TABLE IF NOT EXISTS picking_lists (
    ticket TEXT PRIMARY KEY,
    cashier_id INTEGER REFERENCES users(user_id) ON DELETE SET NULL,
    caption TEXT NOT NULL,
    payload TEXT NOT NULL,
    revision INTEGER NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS receipt_specs (
    order_id INTEGER NOT NULL REFERENCES orders(order_id),
    kind TEXT NOT NULL,
    line_id INTEGER NOT NULL,
    spec TEXT NOT NULL,
    PRIMARY KEY (order_id, kind, line_id)
);
