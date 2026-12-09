# RetailFlow

RetailFlow is a single-store retail register built with Flask and SQLite. The English-language interface runs in a browser on the store computer.

## Run locally

Use Python 3.10 or later in an environment with the dependency in `requirements.txt`.

```sh
python3 -m pip install -r requirements.txt
python3 app.py
```

Open **http://127.0.0.1:5050**. On first launch, create the store owner account. Later launches use the same account and database. The default server listens on the local computer. Set `RETAILFLOW_PORT` to choose another port or `RETAILFLOW_DB` to choose a database file.

## Use the store

1. Open **Inventory → Add product**. Enter the sale price, unit cost and opening stock. Use **Adjust stock** to receive deliveries or record write-offs.
2. Open **Customers** to add or edit a customer and search by name, email or phone.
3. Open **Checkout** to sell to a customer or walk-in. Completing a sale deducts stock and opens a printable receipt.

Run the tests with `python3 -m unittest -v`. Tests use isolated temporary databases.
