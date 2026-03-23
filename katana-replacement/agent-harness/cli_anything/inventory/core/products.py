"""Product management operations."""

from cli_anything.inventory.utils.supabase_client import InventoryDB


def list_products(db: InventoryDB, active_only: bool = True,
                  low_stock: bool = False) -> list[dict]:
    """List products, optionally filtered."""
    products = db.list_products(active_only=active_only)
    if low_stock:
        overview = db.get_inventory_overview()
        low_skus = {r["sku"] for r in overview if r.get("needs_reorder")}
        products = [p for p in products if p["sku"] in low_skus]
    return products


def get_product(db: InventoryDB, sku: str) -> dict | None:
    """Get a product by SKU with inventory levels."""
    product = db.get_product_by_sku(sku)
    if not product:
        return None
    stock = db.get_stock(product["id"])
    product["stock"] = stock
    return product


def create_product(db: InventoryDB, sku: str, name: str,
                   unit_cost: float | None = None,
                   sale_price: float | None = None,
                   supplier_name: str = "",
                   lead_time_days: int = 14,
                   reorder_point: int = 0) -> dict:
    """Create a new product."""
    existing = db.get_product_by_sku(sku)
    if existing:
        raise ValueError(f"Product with SKU '{sku}' already exists")

    data = {
        "sku": sku,
        "name": name,
        "supplier_name": supplier_name,
        "lead_time_days": lead_time_days,
        "reorder_point": reorder_point,
    }
    if unit_cost is not None:
        data["unit_cost"] = unit_cost
    if sale_price is not None:
        data["sale_price"] = sale_price

    product = db.insert("products", data)

    # Create inventory rows for all warehouses
    warehouses = db.list_all("warehouses")
    for wh in warehouses:
        db.insert("inventory", {
            "product_id": product["id"],
            "warehouse_id": wh["id"],
            "quantity_on_hand": 0,
            "quantity_committed": 0,
            "quantity_incoming": 0,
        })

    return product


def update_product(db: InventoryDB, sku: str, **fields) -> dict:
    """Update product fields by SKU."""
    product = db.get_product_by_sku(sku)
    if not product:
        raise ValueError(f"Product '{sku}' not found")

    allowed = {
        "name", "description", "unit_cost", "sale_price",
        "reorder_point", "lead_time_days", "supplier_name",
        "shopify_product_id", "quickbooks_item_id", "active", "abc_rank",
    }
    update_data = {k: v for k, v in fields.items() if k in allowed and v is not None}
    if not update_data:
        raise ValueError("No valid fields to update")

    return db.update("products", product["id"], update_data)


def deactivate_product(db: InventoryDB, sku: str) -> dict:
    """Soft-delete a product by marking inactive."""
    product = db.get_product_by_sku(sku)
    if not product:
        raise ValueError(f"Product '{sku}' not found")
    return db.update("products", product["id"], {"active": False})
