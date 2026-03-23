"""Purchase order management."""

from datetime import date, timedelta
from cli_anything.inventory.utils.supabase_client import InventoryDB


def create_po(db: InventoryDB, po_number: str, supplier_name: str,
              lines: list[dict], expected_days: int | None = None,
              auto_generated: bool = False, notes: str = "") -> dict:
    """
    Create a purchase order.

    lines: [{"sku": "X", "qty": 10, "warehouse": "WH1", "cost": 5.00}, ...]
    """
    resolved_lines = []
    for line in lines:
        product = db.get_product_by_sku(line["sku"])
        if not product:
            raise ValueError(f"Unknown SKU: {line['sku']}")

        wh = db.list_all("warehouses", {"name": line.get("warehouse", "")})
        if not wh:
            wh = db.list_all("warehouses")
        if not wh:
            raise ValueError("No warehouses configured")

        resolved_lines.append({
            "product_id": product["id"],
            "quantity_ordered": line["qty"],
            "warehouse_id": wh[0]["id"],
            "unit_cost": line.get("cost", product.get("unit_cost", 0)),
        })

    expected_date = None
    if expected_days:
        expected_date = (date.today() + timedelta(days=expected_days)).isoformat()

    po_data = {
        "po_number": po_number,
        "supplier_name": supplier_name,
        "status": "DRAFT",
        "order_date": date.today().isoformat(),
        "expected_date": expected_date,
        "auto_generated": auto_generated,
        "notes": notes,
    }

    return db.create_purchase_order(po_data, resolved_lines)


def send_po(db: InventoryDB, po_number: str) -> dict:
    """Mark a PO as sent to supplier."""
    pos = db.list_all("purchase_orders", {"po_number": po_number})
    if not pos:
        raise ValueError(f"PO '{po_number}' not found")
    if pos[0]["status"] != "DRAFT":
        raise ValueError(f"PO {po_number} status is '{pos[0]['status']}' — can only send DRAFT POs")
    return db.update("purchase_orders", pos[0]["id"], {"status": "SENT"})


def receive_po(db: InventoryDB, po_number: str,
               received_lines: list[dict] | None = None) -> dict:
    """
    Receive stock from a PO (full or partial).

    received_lines: [{"sku": "X", "qty": 8}] — if None, receives all remaining.
    """
    pos = db.list_all("purchase_orders", {"po_number": po_number})
    if not pos:
        raise ValueError(f"PO '{po_number}' not found")
    po = pos[0]

    if po["status"] not in ("SENT", "PARTIAL"):
        raise ValueError(f"PO {po_number} status is '{po['status']}' — cannot receive")

    # Get PO lines
    po_lines = db._table("purchase_order_lines").select("*, products(sku)") \
        .eq("purchase_order_id", po["id"]).execute().data or []

    resolved = []
    for pl in po_lines:
        sku = pl["products"]["sku"]
        if received_lines:
            match = next((r for r in received_lines if r["sku"] == sku), None)
            if not match:
                continue
            qty = match["qty"]
        else:
            qty = pl["quantity_ordered"] - pl["quantity_received"]

        if qty <= 0:
            continue

        resolved.append({
            "product_id": pl["product_id"],
            "quantity": qty,
            "warehouse_id": pl["warehouse_id"],
        })

    if not resolved:
        raise ValueError("Nothing to receive")

    return db.receive_purchase_order(po["id"], resolved)


def list_pos(db: InventoryDB, status: str | None = None) -> list[dict]:
    filters = {}
    if status:
        filters["status"] = status.upper()
    return db.list_all("purchase_orders", filters)


def get_po(db: InventoryDB, po_number: str) -> dict | None:
    pos = db.list_all("purchase_orders", {"po_number": po_number})
    if not pos:
        return None
    po = pos[0]
    lines = db._table("purchase_order_lines").select("*, products(sku, name)") \
        .eq("purchase_order_id", po["id"]).execute().data or []
    po["lines"] = lines
    return po


def cancel_po(db: InventoryDB, po_number: str) -> dict:
    pos = db.list_all("purchase_orders", {"po_number": po_number})
    if not pos:
        raise ValueError(f"PO '{po_number}' not found")
    po = pos[0]

    if po["status"] == "RECEIVED":
        raise ValueError("Cannot cancel a fully received PO")

    # Reduce incoming quantities
    po_lines = db._table("purchase_order_lines").select("*") \
        .eq("purchase_order_id", po["id"]).execute().data or []
    for pl in po_lines:
        remaining = pl["quantity_ordered"] - pl["quantity_received"]
        if remaining > 0:
            inv = db._table("inventory").select("*") \
                .eq("product_id", pl["product_id"]) \
                .eq("warehouse_id", pl["warehouse_id"]) \
                .limit(1).execute()
            if inv.data:
                new_incoming = max(0, inv.data[0]["quantity_incoming"] - remaining)
                db._table("inventory").update(
                    {"quantity_incoming": new_incoming}
                ).eq("id", inv.data[0]["id"]).execute()

    return db.update("purchase_orders", po["id"], {"status": "CANCELLED"})
