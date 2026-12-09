# RetailFlow

RetailFlow is a single-store retail register built with Flask and SQLite. The English-language interface runs in a browser on the store computer.

## Run locally

Use Python 3.10 or later in an environment with the dependency in `requirements.txt`.

```sh
python3 -m pip install -r requirements.txt
python3 app.py
```

Open **http://127.0.0.1:5050**. On first launch, create the store owner account. Later launches use the same account and database. The default server listens on the local computer. Set `RETAILFLOW_PORT` to choose another port or `RETAILFLOW_DB` to choose a database file.

## Run a sale

1. Open **Inventory → Add product**. Enter a name, sale price, unit cost and opening stock. Use **Adjust stock** on a product for later deliveries or write-offs.
2. Optionally add a customer with **Customers → Add customer**. You can also sell to a walk-in.
3. Open **Checkout**, choose the customer and enter quantities. **Complete sale** records the sale, deducts stock and opens a printable receipt. Collect payment separately.
4. Use **Orders** to find receipts by number or customer. Each customer page shows their purchase history. **Overview** shows local-day sales and products with five units or fewer.

Amounts use two decimal places in one store currency. Enter the final selling price for each item. New receipts retain the name and price recorded at checkout. Order timestamps display in UTC.

## Data and verification

The application creates `instance/retailflow.db` on startup. Existing databases created with the original five-table schema are upgraded in place with additive tables. Store accounts and sales live in the local database.

```sh
python3 -m unittest -v
```

Tests use temporary databases to check access control, inventory, customer records, checkout totals, repeated submissions, stock contention and compatibility with older records.
