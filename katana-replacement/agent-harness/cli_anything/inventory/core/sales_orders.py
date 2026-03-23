"""Sales order management — automated pipeline with human-in-the-loop approval."""

from datetime import date
from cli_anything.inventory.utils.supabase_client import InventoryDB


def create_order(db: InventoryDB, order_number: str, customer_name: str,
                 lines: list[dict], source: str = "manual",
                 auto_approve: bool = False,
                 customer_email: str = "",
                 shopify_order_id: str = "",
                 notes: str = "") -> dict:
    """
    Create a sales order. By default, goes to approval queue.

    lines: [{"sku": "X", "qty": 5, "warehouse": "WH1", "price": 10.00}, ...]
    """
    # Resolve SKUs and warehouses to IDs
    resolved_lines = []
    for line in lines:
        product = db.get_product_by_sku(line["sku"])
        if not product:
            raise ValueError(f"Unknown SKU: {line['sku']}")

        wh = db.list_all("warehouses", {"name": line.get("warehouse", "")})
        if not wh:
            # Default to first warehouse
            wh = db.list_all("warehouses")
        if not wh:
            raise ValueError("No warehouses configured")

        resolved_lines.append({
            "product_id": product["id"],
            "quantity_ordered": line["qty"],
            "warehouse_id": wh[0]["id"],
            "unit_price": line.get("price", product.get("sale_price", 0)),
        })

    order_data = {
        "order_number": order_number,
        "customer_name": customer_name,
        "customer_email": customer_email,
        "source": source,
        "shopify_order_id": shopify_order_id,
        "order_date": date.today().isoformat(),
        "notes": notes,
    }

    return db.create_sales_order(order_data, resolved_lines,
                                 auto_approve=auto_approve)


def approve_order(db: InventoryDB, order_number: str) -> dict:
    """Approve a pending sales order — commits inventory."""
    orders = db.list_all("sales_orders", {"order_number": order_number})
    if not orders:
        raise ValueError(f"Order '{order_number}' not found")
    return db.approve_sales_order(orders[0]["id"])


def reject_order(db: InventoryDB, order_number: str,
                 reason: str = "") -> dict:
    """Reject a pending sales order."""
    orders = db.list_all("sales_orders", {"order_number": order_number})
    if not orders:
        raise ValueError(f"Order '{order_number}' not found")
    return db.reject_sales_order(orders[0]["id"], reason=reason)


def ship_order(db: InventoryDB, order_number: str,
               shipped_lines: list[dict] | None = None,
               tracking_number: str = "",
               tracking_url: str = "") -> dict:
    """
    Ship (fully or partially) a sales order.

    shipped_lines: [{"sku": "X", "qty": 3}] — if None, ships all remaining.
    """
    orders = db.list_all("sales_orders", {"order_number": order_number})
    if not orders:
        raise ValueError(f"Order '{order_number}' not found")
    order = orders[0]

    if order["status"] not in ("APPROVED", "PARTIAL"):
        raise ValueError(f"Order {order_number} status is '{order['status']}' — cannot ship")

    # Get order lines
    lines = db._table("sales_order_lines").select("*, products(sku)") \
        .eq("sales_order_id", order["id"]).execute().data or []

    for line in lines:
        sku = line["products"]["sku"]

        if shipped_lines:
            match = next((s for s in shipped_lines if s["sku"] == sku), None)
            if not match:
                continue
            ship_qty = match["qty"]
        else:
            ship_qty = line["quantity_ordered"] - line["quantity_shipped"]

        if ship_qty <= 0:
            continue

        # Update SO line shipped quantity
        new_shipped = line["quantity_shipped"] + ship_qty
        db._table("sales_order_lines").update(
            {"quantity_shipped": new_shipped}
        ).eq("id", line["id"]).execute()

        # Reduce on-hand stock (ship out)
        db.adjust_stock(
            product_id=line["product_id"],
            warehouse_id=line["warehouse_id"],
            quantity=-ship_qty,
            adjustment_type="SHIP",
            reference=f"SO:{order_number}",
        )

        # Reduce committed stock
        inv = db._table("inventory").select("*") \
            .eq("product_id", line["product_id"]) \
            .eq("warehouse_id", line["warehouse_id"]) \
            .limit(1).execute()
        if inv.data:
            new_committed = max(0, inv.data[0]["quantity_committed"] - ship_qty)
            db._table("inventory").update(
                {"quantity_committed": new_committed}
            ).eq("id", inv.data[0]["id"]).execute()

    # Check if fully fulfilled
    updated_lines = db._table("sales_order_lines").select("*") \
        .eq("sales_order_id", order["id"]).execute().data or []
    fully_shipped = all(
        l["quantity_shipped"] >= l["quantity_ordered"] for l in updated_lines
    )

    update_data = {
        "status": "FULFILLED" if fully_shipped else "PARTIAL",
    }
    if tracking_number:
        update_data["tracking_number"] = tracking_number
    if tracking_url:
        update_data["tracking_url"] = tracking_url
    if fully_shipped:
        from datetime import datetime
        update_data["shipped_at"] = datetime.utcnow().isoformat()

    return db.update("sales_orders", order["id"], update_data)


def list_orders(db: InventoryDB, status: str | None = None) -> list[dict]:
    """List sales orders, optionally filtered by status."""
    filters = {}
    if status:
        filters["status"] = status.upper()
    return db.list_all("sales_orders", filters)


def get_order(db: InventoryDB, order_number: str) -> dict | None:
    """Get full order details with lines."""
    orders = db.list_all("sales_orders", {"order_number": order_number})
    if not orders:
        return None
    order = orders[0]
    lines = db._table("sales_order_lines").select("*, products(sku, name)") \
        .eq("sales_order_id", order["id"]).execute().data or []
    order["lines"] = lines
    return order


def get_backorders(db: InventoryDB) -> list[dict]:
    """Get all backorder items."""
    return db.get_backorders()


def get_pending_approvals(db: InventoryDB) -> list[dict]:
    """Get all items pending human approval."""
    return db.get_pending_approvals()
