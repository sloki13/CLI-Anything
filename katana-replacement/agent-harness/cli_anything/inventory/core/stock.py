"""Inventory / stock management operations."""

from cli_anything.inventory.utils.supabase_client import InventoryDB


def get_inventory_overview(db: InventoryDB) -> list[dict]:
    """Get full inventory overview across all warehouses."""
    return db.get_inventory_overview()


def get_stock_for_sku(db: InventoryDB, sku: str,
                      warehouse: str | None = None) -> list[dict]:
    """Get stock levels for a specific SKU."""
    product = db.get_product_by_sku(sku)
    if not product:
        raise ValueError(f"Product '{sku}' not found")

    warehouse_id = None
    if warehouse:
        wh = db.list_all("warehouses", {"name": warehouse})
        if not wh:
            raise ValueError(f"Warehouse '{warehouse}' not found")
        warehouse_id = wh[0]["id"]

    return db.get_stock(product["id"], warehouse_id)


def adjust_stock(db: InventoryDB, sku: str, warehouse: str,
                 quantity: int, reason: str = "") -> dict:
    """Manual stock adjustment (+/-)."""
    product = db.get_product_by_sku(sku)
    if not product:
        raise ValueError(f"Product '{sku}' not found")

    wh = db.list_all("warehouses", {"name": warehouse})
    if not wh:
        raise ValueError(f"Warehouse '{warehouse}' not found")

    return db.adjust_stock(
        product_id=product["id"],
        warehouse_id=wh[0]["id"],
        quantity=quantity,
        adjustment_type="ADJUSTMENT",
        reference=f"Manual: {reason}" if reason else "Manual adjustment",
        notes=reason,
    )


def transfer_stock(db: InventoryDB, sku: str, from_warehouse: str,
                   to_warehouse: str, quantity: int) -> dict:
    """Transfer stock between warehouses."""
    if quantity <= 0:
        raise ValueError("Transfer quantity must be positive")

    product = db.get_product_by_sku(sku)
    if not product:
        raise ValueError(f"Product '{sku}' not found")

    from_wh = db.list_all("warehouses", {"name": from_warehouse})
    to_wh = db.list_all("warehouses", {"name": to_warehouse})
    if not from_wh:
        raise ValueError(f"Warehouse '{from_warehouse}' not found")
    if not to_wh:
        raise ValueError(f"Warehouse '{to_warehouse}' not found")

    # Check available stock
    from_stock = db.get_stock(product["id"], from_wh[0]["id"])
    if from_stock:
        available = from_stock[0]["quantity_on_hand"] - from_stock[0]["quantity_committed"]
        if quantity > available:
            raise ValueError(
                f"Insufficient stock: {available} available in {from_warehouse}, "
                f"requested {quantity}"
            )

    # Transfer out
    db.adjust_stock(
        product_id=product["id"],
        warehouse_id=from_wh[0]["id"],
        quantity=-quantity,
        adjustment_type="TRANSFER_OUT",
        reference=f"Transfer to {to_warehouse}",
    )

    # Transfer in
    db.adjust_stock(
        product_id=product["id"],
        warehouse_id=to_wh[0]["id"],
        quantity=quantity,
        adjustment_type="TRANSFER_IN",
        reference=f"Transfer from {from_warehouse}",
    )

    return {"sku": sku, "quantity": quantity,
            "from": from_warehouse, "to": to_warehouse}


def get_low_stock(db: InventoryDB) -> list[dict]:
    """Get items at or below reorder point."""
    overview = db.get_inventory_overview()
    return [r for r in overview if r.get("needs_reorder")]
