#!/usr/bin/env python3
"""
Drop 0: Katana MRP → Supabase Migration Script

Pulls all data from Katana's API and seeds Supabase:
  - Products (variants) → products table
  - Inventory levels → inventory table
  - Sales orders (done) → sales_orders + sales_order_lines + sales_history
  - Purchase orders → purchase_orders + purchase_order_lines
  - Customers/Suppliers → embedded in orders (no separate tables needed)

Usage:
    export KATANA_API_KEY="your-katana-api-key"
    export SUPABASE_URL="https://your-project.supabase.co"
    export SUPABASE_KEY="your-service-role-key"
    python3 scripts/migrate_from_katana.py [--dry-run]
"""

import os
import sys
import json
import time
import argparse
from datetime import datetime, date
from collections import defaultdict

import requests

# Add parent to path so we can import our modules
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from cli_anything.inventory.utils.supabase_client import InventoryDB, get_client


KATANA_BASE = "https://api.katanamrp.com/v1"


class KatanaClient:
    """Simple Katana API client with pagination and rate limit handling."""

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers["Authorization"] = f"Bearer {api_key}"

    def _get_all(self, endpoint: str, params: dict | None = None) -> list[dict]:
        """Paginate through all records for an endpoint."""
        all_records = []
        page = 1
        params = params or {}

        while True:
            params["page"] = page
            params["per_page"] = 250

            resp = self._request("GET", endpoint, params=params)
            data = resp.json()

            if isinstance(data, list):
                records = data
            elif isinstance(data, dict):
                # Katana wraps some responses
                records = data.get("data", data.get("results", []))
                if not isinstance(records, list):
                    records = [data]
            else:
                break

            if not records:
                break

            all_records.extend(records)

            # Check pagination header
            pagination = resp.headers.get("X-Pagination")
            if pagination:
                pag = json.loads(pagination)
                if page >= pag.get("last_page", page):
                    break
            elif len(records) < 250:
                break

            page += 1

        return all_records

    def _request(self, method: str, endpoint: str, **kwargs) -> requests.Response:
        """Make a request with rate limit retry."""
        url = f"{KATANA_BASE}/{endpoint}"
        for attempt in range(5):
            resp = self.session.request(method, url, **kwargs)
            if resp.status_code == 429:
                wait = min(2 ** attempt, 16)
                print(f"  Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError(f"Failed after 5 retries: {url}")

    def get_products(self) -> list[dict]:
        return self._get_all("products")

    def get_variants(self) -> list[dict]:
        return self._get_all("variants")

    def get_sales_orders(self) -> list[dict]:
        return self._get_all("sales_orders")

    def get_purchase_orders(self) -> list[dict]:
        return self._get_all("purchase_orders")

    def get_inventory(self) -> list[dict]:
        return self._get_all("inventory")

    def get_locations(self) -> list[dict]:
        return self._get_all("locations")

    def get_customers(self) -> list[dict]:
        return self._get_all("customers")

    def get_suppliers(self) -> list[dict]:
        return self._get_all("suppliers")


def migrate(dry_run: bool = False):
    """Run the full migration."""
    katana_key = os.environ.get("KATANA_API_KEY")
    if not katana_key:
        print("ERROR: Set KATANA_API_KEY environment variable.")
        sys.exit(1)

    katana = KatanaClient(katana_key)
    db = InventoryDB() if not dry_run else None

    print("=" * 60)
    print("Katana MRP → Supabase Migration")
    print(f"Mode: {'DRY RUN' if dry_run else 'LIVE'}")
    print("=" * 60)

    # ------------------------------------------------------------------
    # Step 1: Locations → Warehouses
    # ------------------------------------------------------------------
    print("\n[1/6] Fetching locations (warehouses)...")
    locations = katana.get_locations()
    print(f"  Found {len(locations)} locations")
    warehouse_map = {}  # katana location id → supabase warehouse id

    for loc in locations:
        name = loc.get("name", "Unknown")
        print(f"  - {name}")
        if not dry_run:
            row = db.upsert("warehouses", {
                "name": name,
                "address": loc.get("address", ""),
            })
            warehouse_map[loc["id"]] = row["id"]

    # ------------------------------------------------------------------
    # Step 2: Products + Variants
    # ------------------------------------------------------------------
    print("\n[2/6] Fetching products...")
    products = katana.get_products()
    variants = katana.get_variants()
    print(f"  Found {len(products)} products, {len(variants)} variants")
    product_map = {}  # katana product/variant id → supabase product id

    for prod in products:
        sku = prod.get("sku", prod.get("internal_code", f"PROD-{prod['id']}"))
        name = prod.get("name", "Unknown")
        print(f"  - {sku}: {name}")
        if not dry_run:
            row = db.upsert("products", {
                "sku": sku,
                "name": name,
                "description": prod.get("description", ""),
                "unit_cost": prod.get("default_supplier_cost"),
                "sale_price": prod.get("sales_price"),
                "supplier_name": prod.get("default_supplier_name", ""),
                "katana_product_id": str(prod["id"]),
                "active": not prod.get("archived", False),
            })
            product_map[prod["id"]] = row["id"]

    # Also map variants
    for var in variants:
        pid = var.get("product_id")
        if pid in product_map:
            product_map[var["id"]] = product_map[pid]

    # ------------------------------------------------------------------
    # Step 3: Inventory levels
    # ------------------------------------------------------------------
    print("\n[3/6] Fetching inventory levels...")
    inv_items = katana.get_inventory()
    print(f"  Found {len(inv_items)} inventory records")

    for inv in inv_items:
        prod_id = product_map.get(inv.get("variant_id") or inv.get("product_id"))
        loc_id = warehouse_map.get(inv.get("location_id"))
        if not prod_id or not loc_id:
            continue
        qty = inv.get("in_stock", inv.get("quantity", 0))
        if not dry_run:
            db.upsert("inventory", {
                "product_id": prod_id,
                "warehouse_id": loc_id,
                "quantity_on_hand": qty,
                "quantity_committed": inv.get("committed", 0),
                "quantity_incoming": inv.get("expected", 0),
            })

    # ------------------------------------------------------------------
    # Step 4: Sales Orders → sales_orders + sales_history
    # ------------------------------------------------------------------
    print("\n[4/6] Fetching sales orders...")
    sales_orders = katana.get_sales_orders()
    print(f"  Found {len(sales_orders)} sales orders")

    # Track daily sales for history
    daily_sales = defaultdict(lambda: defaultdict(lambda: {"qty": 0, "revenue": 0.0}))

    for so in sales_orders:
        order_num = so.get("order_no", so.get("order_number", f"SO-{so['id']}"))
        customer = so.get("customer_name", so.get("customer", {}).get("name", "Unknown"))
        status_map = {
            "DONE": "FULFILLED",
            "IN_PROGRESS": "APPROVED",
            "NOT_STARTED": "APPROVED",
            "CANCELLED": "CANCELLED",
        }
        status = status_map.get(so.get("status", ""), "APPROVED")

        if not dry_run:
            so_data = {
                "order_number": order_num,
                "customer_name": customer,
                "customer_email": so.get("customer_email", ""),
                "status": status,
                "source": "katana_migration",
                "order_date": so.get("created_at", date.today().isoformat())[:10],
                "notes": f"Migrated from Katana (ID: {so['id']})",
            }
            try:
                so_row = db.insert("sales_orders", so_data)
            except Exception as e:
                print(f"  WARN: Skipping SO {order_num}: {e}")
                continue

        # Process SO lines (rows)
        for row in so.get("rows", so.get("sales_order_rows", [])):
            prod_id = product_map.get(
                row.get("variant_id") or row.get("product_id")
            )
            if not prod_id:
                continue

            qty_ordered = row.get("quantity", 0)
            qty_done = row.get("quantity_fulfilled", row.get("done_quantity", 0))
            unit_price = row.get("price", row.get("unit_price", 0))

            # Pick first warehouse as default
            wh_id = list(warehouse_map.values())[0] if warehouse_map else None

            if not dry_run and wh_id:
                try:
                    db.insert("sales_order_lines", {
                        "sales_order_id": so_row["id"],
                        "product_id": prod_id,
                        "quantity_ordered": qty_ordered,
                        "quantity_shipped": qty_done,
                        "warehouse_id": wh_id,
                        "unit_price": unit_price,
                    })
                except Exception as e:
                    print(f"  WARN: Skipping SO line: {e}")

            # Accumulate daily sales history
            sale_date = so.get("created_at", "")[:10]
            if sale_date and qty_done > 0:
                daily_sales[prod_id][sale_date]["qty"] += qty_done
                daily_sales[prod_id][sale_date]["revenue"] += qty_done * (unit_price or 0)

    # Write sales history
    print(f"  Building sales history from {len(daily_sales)} products...")
    history_count = 0
    for prod_id, dates in daily_sales.items():
        for sale_date, data in dates.items():
            if not dry_run:
                try:
                    db.upsert("sales_history", {
                        "product_id": prod_id,
                        "sale_date": sale_date,
                        "quantity_sold": data["qty"],
                        "revenue": data["revenue"],
                        "source": "katana_migration",
                    })
                    history_count += 1
                except Exception:
                    pass
    print(f"  Wrote {history_count} sales history records")

    # ------------------------------------------------------------------
    # Step 5: Purchase Orders
    # ------------------------------------------------------------------
    print("\n[5/6] Fetching purchase orders...")
    purchase_orders = katana.get_purchase_orders()
    print(f"  Found {len(purchase_orders)} purchase orders")

    for po in purchase_orders:
        po_num = po.get("po_no", po.get("po_number", f"PO-{po['id']}"))
        supplier = po.get("supplier_name", po.get("supplier", {}).get("name", "Unknown"))
        po_status_map = {
            "DONE": "RECEIVED",
            "PARTIALLY_RECEIVED": "PARTIAL",
            "IN_PROGRESS": "SENT",
            "NOT_STARTED": "DRAFT",
            "CANCELLED": "CANCELLED",
        }
        status = po_status_map.get(po.get("status", ""), "DRAFT")

        if not dry_run:
            po_data = {
                "po_number": po_num,
                "supplier_name": supplier,
                "status": status,
                "order_date": po.get("created_at", date.today().isoformat())[:10],
                "expected_date": po.get("expected_delivery", None),
                "notes": f"Migrated from Katana (ID: {po['id']})",
            }
            try:
                po_row = db.insert("purchase_orders", po_data)
            except Exception as e:
                print(f"  WARN: Skipping PO {po_num}: {e}")
                continue

        for row in po.get("rows", po.get("purchase_order_rows", [])):
            prod_id = product_map.get(
                row.get("variant_id") or row.get("product_id")
            )
            if not prod_id:
                continue

            wh_id = warehouse_map.get(row.get("location_id"))
            if not wh_id:
                wh_id = list(warehouse_map.values())[0] if warehouse_map else None

            if not dry_run and wh_id:
                try:
                    db.insert("purchase_order_lines", {
                        "purchase_order_id": po_row["id"],
                        "product_id": prod_id,
                        "quantity_ordered": row.get("quantity", 0),
                        "quantity_received": row.get("received_quantity", 0),
                        "unit_cost": row.get("price", row.get("unit_cost", 0)),
                        "warehouse_id": wh_id,
                    })
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Step 6: Compute supplier lead times from PO data
    # ------------------------------------------------------------------
    print("\n[6/6] Computing supplier lead times from PO history...")
    if not dry_run:
        # Pull all received POs and calculate actual lead times
        all_pos = db.list_all("purchase_orders", {"status": "RECEIVED"}, limit=1000)
        lead_times = defaultdict(list)

        for po in all_pos:
            if po.get("order_date") and po.get("updated_at"):
                try:
                    ordered = datetime.fromisoformat(po["order_date"])
                    received = datetime.fromisoformat(po["updated_at"][:10])
                    days = (received - ordered).days
                    if 0 < days < 365:  # sanity check
                        lead_times[po["supplier_name"]].append(days)
                except (ValueError, TypeError):
                    pass

        for supplier, days_list in lead_times.items():
            if days_list:
                avg_days = int(sum(days_list) / len(days_list))
                max_days = max(days_list)
                db.upsert("supplier_lead_times", {
                    "supplier_name": supplier,
                    "product_id": None,  # supplier-level default
                    "avg_lead_days": avg_days,
                    "max_lead_days": max_days,
                    "sample_count": len(days_list),
                })
                print(f"  {supplier}: avg={avg_days}d, max={max_days}d ({len(days_list)} POs)")

    # ------------------------------------------------------------------
    # Summary
    # ------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("Migration Complete!" if not dry_run else "Dry Run Complete!")
    print("=" * 60)
    print(f"  Warehouses: {len(locations)}")
    print(f"  Products:   {len(products)}")
    print(f"  Inventory:  {len(inv_items)} records")
    print(f"  Sales Orders: {len(sales_orders)}")
    print(f"  Sales History: {history_count} daily records")
    print(f"  Purchase Orders: {len(purchase_orders)}")
    if not dry_run:
        print(f"\nYour data is now in Supabase. Run:")
        print(f"  cli-anything-inventory dashboard")
        print(f"  cli-anything-inventory forecast run")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Migrate Katana MRP data to Supabase")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch from Katana but don't write to Supabase")
    args = parser.parse_args()
    migrate(dry_run=args.dry_run)
