# RetailFlow

RetailFlow is a single-store retail register built with Flask and SQLite. The English and Simplified Chinese interface runs in a browser on the store computer.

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
3. Open **Checkout** and search for items by name, category or product ID. Add the items to the cart, set quantities and optionally override the price for this sale. Use **Custom item** for a one-off item and add an optional receipt note. **Complete sale** records the sale, deducts stock and opens a printable receipt. Collect payment separately.
   **Quick entry** accepts typed text or browser dictation, for example `two coffee filters, one canvas bag` or `两个滤杯，一个帆布提袋`. Review the matching items and quantities, then select **Add to sale**. For an unlisted item, select **Use as a custom item** and enter its price in the cart. Dictation needs browser support and microphone permission. If unavailable, type or use system dictation.
   Enter the product, quantity, specification or second-check notes, and unit price in that order. Quantity defaults to one. **Save for second check** keeps a picking list even when custom items have no price. Reopen it under **Saved picking lists**, update the check notes, then complete the sale when prices are ready. Select **Print sales sheet** to save the list and print just item names and quantities, even when every unit price is blank. Use the same button on a completed receipt to reprint a quantity-only copy. Only completed sales affect inventory and sales totals. The receipt includes the specifications.
4. Use **Orders** to find receipts by number or customer. Each customer page shows their purchase history. **Overview** shows local-day sales and products with five units or fewer.

Amounts use two decimal places in one store currency. Enter the final selling price for each item. New receipts retain the name and price recorded at checkout. Order timestamps display in UTC.

## Store settings

The owner can change the store name and language, create staff accounts and grant access to checkout, inventory, customers or order history. Staff with checkout access can view their own receipts. Removing an account revokes its access. Appearance settings, including font size, are saved in the current browser.

## Data and verification

The application creates `instance/retailflow.db` on startup. Existing databases created with the original five-table schema are upgraded in place with additive tables. Store accounts and sales live in the local database.

```sh
python3 -m unittest -v
```

Tests use temporary databases to check access control, inventory, customer records, checkout totals, repeated submissions, stock contention and compatibility with older records.
