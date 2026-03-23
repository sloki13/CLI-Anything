"""Dashboard — quick overview of system state."""

from cli_anything.inventory.utils.supabase_client import InventoryDB


def get_dashboard(db: InventoryDB) -> dict:
    """
    Get a full system overview:
      - Inventory summary (per warehouse)
      - Pending approvals
      - Open backorders
      - Open POs
      - Low stock alerts
      - Reorder recommendations
    """
    inventory = db.get_inventory_overview()
    pending = db.get_pending_approvals()
    backorders = db.get_backorders()
    open_pos = db.list_all("purchase_orders", {"status": "SENT"})
    draft_pos = db.list_all("purchase_orders", {"status": "DRAFT"})
    open_sos = db.list_all("sales_orders", {"status": "APPROVED"})
    pending_sos = db.list_all("sales_orders", {"status": "PENDING_APPROVAL"})
    recommendations = db.get_reorder_recommendations(status="PENDING")
    low_stock = [r for r in inventory if r.get("needs_reorder")]

    # Aggregate inventory by warehouse
    warehouse_summary = {}
    for row in inventory:
        wh = row.get("warehouse", "Unknown")
        if wh not in warehouse_summary:
            warehouse_summary[wh] = {"total_skus": 0, "total_on_hand": 0,
                                     "total_available": 0, "low_stock_count": 0}
        warehouse_summary[wh]["total_skus"] += 1
        warehouse_summary[wh]["total_on_hand"] += row.get("quantity_on_hand", 0)
        warehouse_summary[wh]["total_available"] += row.get("available", 0)
        if row.get("needs_reorder"):
            warehouse_summary[wh]["low_stock_count"] += 1

    # Cash projection
    cash = db.get_latest_cash_projection()

    return {
        "warehouse_summary": warehouse_summary,
        "pending_approvals": len(pending),
        "pending_approval_details": pending[:5],  # top 5
        "open_sales_orders": len(open_sos),
        "pending_sales_orders": len(pending_sos),
        "backorder_count": len(backorders),
        "backorder_details": backorders[:10],
        "open_purchase_orders": len(open_pos),
        "draft_purchase_orders": len(draft_pos),
        "low_stock_count": len(low_stock),
        "low_stock_items": low_stock[:10],
        "reorder_recommendations": len(recommendations),
        "critical_reorders": sum(
            1 for r in recommendations if r.get("urgency") == "CRITICAL"
        ),
        "cash_projection": cash,
    }
