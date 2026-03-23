"""Supabase client wrapper for inventory system."""

import os
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from supabase import create_client, Client


def _json_serializer(obj: Any) -> Any:
    """Handle date/decimal serialization for Supabase."""
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError(f"Object of type {type(obj)} is not JSON serializable")


def get_client() -> Client:
    """Get authenticated Supabase client from env vars."""
    url = os.environ.get("SUPABASE_URL")
    key = os.environ.get("SUPABASE_KEY")
    if not url or not key:
        raise RuntimeError(
            "Set SUPABASE_URL and SUPABASE_KEY environment variables.\n"
            "Get these from your Supabase project: Settings > API."
        )
    return create_client(url, key)


class InventoryDB:
    """High-level database operations for the inventory system."""

    def __init__(self, client: Client | None = None):
        self.client = client or get_client()

    # ------------------------------------------------------------------
    # Generic helpers
    # ------------------------------------------------------------------

    def _table(self, name: str):
        return self.client.table(name)

    def insert(self, table: str, data: dict) -> dict:
        """Insert a row and return it."""
        res = self._table(table).insert(data).execute()
        return res.data[0] if res.data else {}

    def upsert(self, table: str, data: dict) -> dict:
        """Upsert a row and return it."""
        res = self._table(table).upsert(data).execute()
        return res.data[0] if res.data else {}

    def update(self, table: str, row_id: str, data: dict) -> dict:
        """Update a row by id."""
        res = self._table(table).update(data).eq("id", row_id).execute()
        return res.data[0] if res.data else {}

    def delete(self, table: str, row_id: str) -> bool:
        """Delete a row by id."""
        res = self._table(table).delete().eq("id", row_id).execute()
        return len(res.data) > 0

    def get_by_id(self, table: str, row_id: str) -> dict | None:
        """Fetch a single row by id."""
        res = self._table(table).select("*").eq("id", row_id).limit(1).execute()
        return res.data[0] if res.data else None

    def list_all(self, table: str, filters: dict | None = None,
                 order_by: str = "created_at", limit: int = 250) -> list[dict]:
        """List rows with optional filters."""
        query = self._table(table).select("*")
        if filters:
            for key, val in filters.items():
                query = query.eq(key, val)
        query = query.order(order_by, desc=True).limit(limit)
        res = query.execute()
        return res.data or []

    # ------------------------------------------------------------------
    # Products
    # ------------------------------------------------------------------

    def get_product_by_sku(self, sku: str) -> dict | None:
        res = self._table("products").select("*").eq("sku", sku).limit(1).execute()
        return res.data[0] if res.data else None

    def list_products(self, active_only: bool = True) -> list[dict]:
        query = self._table("products").select("*")
        if active_only:
            query = query.eq("active", True)
        res = query.order("sku").execute()
        return res.data or []

    # ------------------------------------------------------------------
    # Inventory
    # ------------------------------------------------------------------

    def get_stock(self, product_id: str, warehouse_id: str | None = None) -> list[dict]:
        query = self._table("inventory").select("*, products(sku, name), warehouses(name)")
        query = query.eq("product_id", product_id)
        if warehouse_id:
            query = query.eq("warehouse_id", warehouse_id)
        res = query.execute()
        return res.data or []

    def adjust_stock(self, product_id: str, warehouse_id: str,
                     quantity: int, adjustment_type: str,
                     reference: str = "", notes: str = "") -> dict:
        """Adjust stock and log the adjustment."""
        # Get current inventory row
        inv = self._table("inventory").select("*") \
            .eq("product_id", product_id) \
            .eq("warehouse_id", warehouse_id) \
            .limit(1).execute()

        if inv.data:
            row = inv.data[0]
            new_qty = row["quantity_on_hand"] + quantity
            self._table("inventory").update(
                {"quantity_on_hand": max(0, new_qty), "updated_at": "now()"}
            ).eq("id", row["id"]).execute()
        else:
            self._table("inventory").insert({
                "product_id": product_id,
                "warehouse_id": warehouse_id,
                "quantity_on_hand": max(0, quantity),
            }).execute()

        # Log adjustment
        return self.insert("stock_adjustments", {
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "adjustment_type": adjustment_type,
            "quantity": quantity,
            "reference": reference,
            "notes": notes,
        })

    def get_inventory_overview(self) -> list[dict]:
        """Query the inventory_overview view."""
        res = self.client.table("inventory_overview").select("*").execute()
        return res.data or []

    # ------------------------------------------------------------------
    # Sales Orders
    # ------------------------------------------------------------------

    def create_sales_order(self, order_data: dict, lines: list[dict],
                           auto_approve: bool = False) -> dict:
        """Create a sales order with lines. Adds to approval queue if not auto-approved."""
        if not auto_approve:
            order_data["status"] = "PENDING_APPROVAL"

        so = self.insert("sales_orders", order_data)

        for line in lines:
            line["sales_order_id"] = so["id"]
            self.insert("sales_order_lines", line)

        if not auto_approve:
            self.insert("approval_queue", {
                "action_type": "SALES_ORDER",
                "entity_id": so["id"],
                "entity_table": "sales_orders",
                "summary": f"New order {so['order_number']} from {so['customer_name']} "
                           f"({len(lines)} lines)",
                "details": json.loads(json.dumps(
                    {"order": so, "lines": lines}, default=_json_serializer
                )),
                "urgency": "HIGH",
            })

        return so

    def approve_sales_order(self, order_id: str) -> dict:
        """Approve a sales order: commit inventory."""
        so = self.get_by_id("sales_orders", order_id)
        if not so or so["status"] != "PENDING_APPROVAL":
            raise ValueError(f"Order {order_id} not found or not pending approval")

        # Commit inventory for each line
        lines_res = self._table("sales_order_lines").select("*") \
            .eq("sales_order_id", order_id).execute()

        for line in (lines_res.data or []):
            inv = self._table("inventory").select("*") \
                .eq("product_id", line["product_id"]) \
                .eq("warehouse_id", line["warehouse_id"]) \
                .limit(1).execute()
            if inv.data:
                new_committed = inv.data[0]["quantity_committed"] + line["quantity_ordered"]
                self._table("inventory").update(
                    {"quantity_committed": new_committed, "updated_at": "now()"}
                ).eq("id", inv.data[0]["id"]).execute()

        # Update SO status
        updated = self.update("sales_orders", order_id, {
            "status": "APPROVED",
            "approved_at": datetime.utcnow().isoformat(),
        })

        # Mark approval queue entry
        aq = self._table("approval_queue").select("*") \
            .eq("entity_id", order_id).eq("status", "PENDING").limit(1).execute()
        if aq.data:
            self.update("approval_queue", aq.data[0]["id"], {
                "status": "APPROVED",
                "decided_at": datetime.utcnow().isoformat(),
            })

        return updated

    def reject_sales_order(self, order_id: str, reason: str = "") -> dict:
        """Reject a pending sales order."""
        updated = self.update("sales_orders", order_id, {
            "status": "CANCELLED",
            "notes": reason,
        })
        aq = self._table("approval_queue").select("*") \
            .eq("entity_id", order_id).eq("status", "PENDING").limit(1).execute()
        if aq.data:
            self.update("approval_queue", aq.data[0]["id"], {
                "status": "REJECTED",
                "decided_at": datetime.utcnow().isoformat(),
                "decided_by": reason,
            })
        return updated

    def get_backorders(self) -> list[dict]:
        res = self.client.table("backorder_status").select("*").execute()
        return res.data or []

    def get_pending_approvals(self) -> list[dict]:
        res = self.client.table("pending_approvals").select("*").execute()
        return res.data or []

    # ------------------------------------------------------------------
    # Purchase Orders
    # ------------------------------------------------------------------

    def create_purchase_order(self, po_data: dict, lines: list[dict]) -> dict:
        po = self.insert("purchase_orders", po_data)
        for line in lines:
            line["purchase_order_id"] = po["id"]
            self.insert("purchase_order_lines", line)
            # Update incoming quantity
            inv = self._table("inventory").select("*") \
                .eq("product_id", line["product_id"]) \
                .eq("warehouse_id", line["warehouse_id"]) \
                .limit(1).execute()
            if inv.data:
                new_incoming = inv.data[0]["quantity_incoming"] + line["quantity_ordered"]
                self._table("inventory").update(
                    {"quantity_incoming": new_incoming, "updated_at": "now()"}
                ).eq("id", inv.data[0]["id"]).execute()
        return po

    def receive_purchase_order(self, po_id: str,
                               received_lines: list[dict]) -> dict:
        """Receive stock from a PO. received_lines: [{"product_id", "quantity", "warehouse_id"}]"""
        for rl in received_lines:
            # Update PO line
            pol = self._table("purchase_order_lines").select("*") \
                .eq("purchase_order_id", po_id) \
                .eq("product_id", rl["product_id"]) \
                .limit(1).execute()
            if pol.data:
                new_received = pol.data[0]["quantity_received"] + rl["quantity"]
                self._table("purchase_order_lines").update(
                    {"quantity_received": new_received}
                ).eq("id", pol.data[0]["id"]).execute()

            # Adjust stock up
            self.adjust_stock(
                product_id=rl["product_id"],
                warehouse_id=rl["warehouse_id"],
                quantity=rl["quantity"],
                adjustment_type="RECEIVE",
                reference=f"PO:{po_id}",
            )

            # Decrease incoming quantity
            inv = self._table("inventory").select("*") \
                .eq("product_id", rl["product_id"]) \
                .eq("warehouse_id", rl["warehouse_id"]) \
                .limit(1).execute()
            if inv.data:
                new_incoming = max(0, inv.data[0]["quantity_incoming"] - rl["quantity"])
                self._table("inventory").update(
                    {"quantity_incoming": new_incoming}
                ).eq("id", inv.data[0]["id"]).execute()

        # Check if PO is fully received
        all_lines = self._table("purchase_order_lines").select("*") \
            .eq("purchase_order_id", po_id).execute()
        fully_received = all(
            l["quantity_received"] >= l["quantity_ordered"]
            for l in (all_lines.data or [])
        )
        new_status = "RECEIVED" if fully_received else "PARTIAL"
        return self.update("purchase_orders", po_id, {"status": new_status})

    # ------------------------------------------------------------------
    # Sales History & Forecasting
    # ------------------------------------------------------------------

    def record_sale(self, product_id: str, sale_date: date,
                    quantity: int, revenue: float, source: str = "shopify") -> dict:
        return self.upsert("sales_history", {
            "product_id": product_id,
            "sale_date": sale_date.isoformat(),
            "quantity_sold": quantity,
            "revenue": revenue,
            "source": source,
        })

    def get_sales_history(self, product_id: str,
                          days: int = 365) -> list[dict]:
        from datetime import timedelta
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        res = self._table("sales_history").select("*") \
            .eq("product_id", product_id) \
            .gte("sale_date", cutoff) \
            .order("sale_date").execute()
        return res.data or []

    def save_forecast(self, product_id: str, forecast_date: date,
                      method: str, predicted: float,
                      low: float | None = None, high: float | None = None) -> dict:
        return self.upsert("forecasts", {
            "product_id": product_id,
            "forecast_date": forecast_date.isoformat(),
            "method": method,
            "quantity_predicted": predicted,
            "confidence_low": low,
            "confidence_high": high,
        })

    def save_reorder_recommendation(self, rec: dict) -> dict:
        return self.insert("reorder_recommendations", rec)

    def get_reorder_recommendations(self, status: str = "PENDING") -> list[dict]:
        res = self._table("reorder_recommendations").select(
            "*, products(sku, name)"
        ).eq("status", status).order("urgency").execute()
        return res.data or []

    # ------------------------------------------------------------------
    # Cash Projections
    # ------------------------------------------------------------------

    def save_cash_projection(self, data: dict) -> dict:
        return self.upsert("cash_projections", data)

    def get_latest_cash_projection(self) -> dict | None:
        res = self._table("cash_projections").select("*") \
            .order("projection_date", desc=True).limit(1).execute()
        return res.data[0] if res.data else None

    # ------------------------------------------------------------------
    # Sync Log
    # ------------------------------------------------------------------

    def log_sync(self, service: str, direction: str, entity_type: str,
                 entity_id: str = "", status: str = "OK",
                 details: dict | None = None) -> dict:
        return self.insert("sync_log", {
            "service": service,
            "direction": direction,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "status": status,
            "details": details or {},
        })
