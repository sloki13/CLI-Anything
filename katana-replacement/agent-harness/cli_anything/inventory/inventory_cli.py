"""
cli-anything-inventory — AI-first inventory management CLI

Replaces Katana MRP with a lightweight system for finished-goods management,
automated sales order pipeline (human-in-the-loop), demand forecasting,
and cash-aware purchase order recommendations.

Usage:
    cli-anything-inventory [--json] COMMAND
    cli-anything-inventory               # enters interactive REPL
"""

import sys
import json
import click

from cli_anything.inventory.utils.supabase_client import InventoryDB
from cli_anything.inventory.utils.formatters import as_json, as_table, format_currency, urgency_indicator


# ======================================================================
# CLI Setup
# ======================================================================

class Context:
    def __init__(self):
        self.db: InventoryDB | None = None
        self.json_mode: bool = False

    def get_db(self) -> InventoryDB:
        if self.db is None:
            self.db = InventoryDB()
        return self.db

    def output(self, data, table_columns=None):
        if self.json_mode:
            click.echo(as_json(data))
        elif isinstance(data, list):
            click.echo(as_table(data, columns=table_columns))
        elif isinstance(data, dict):
            click.echo(as_json(data))
        else:
            click.echo(str(data))


pass_ctx = click.make_pass_decorator(Context, ensure=True)


@click.group(invoke_without_command=True)
@click.option("--json", "json_mode", is_flag=True, help="Output as JSON")
@click.pass_context
def main(ctx, json_mode):
    """AI-first inventory management — replaces Katana MRP."""
    ctx.ensure_object(Context)
    ctx.obj.json_mode = json_mode
    if ctx.invoked_subcommand is None:
        _repl(ctx)


# ======================================================================
# REPL Mode
# ======================================================================

def _repl(ctx):
    """Interactive REPL mode."""
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory
        import os

        history_dir = os.path.expanduser("~/.cli-anything-inventory")
        os.makedirs(history_dir, exist_ok=True)
        session = PromptSession(history=FileHistory(
            os.path.join(history_dir, "history")
        ))
    except ImportError:
        session = None

    click.echo("cli-anything-inventory v0.1.0")
    click.echo("Type 'help' for commands, 'quit' to exit.\n")

    while True:
        try:
            if session:
                line = session.prompt("inventory> ")
            else:
                line = input("inventory> ")
        except (EOFError, KeyboardInterrupt):
            click.echo("\nBye!")
            break

        line = line.strip()
        if not line:
            continue
        if line in ("quit", "exit", "q"):
            break
        if line == "help":
            click.echo(main.get_help(ctx))
            continue

        # Parse and invoke
        args = line.split()
        try:
            main(args, standalone_mode=False, parent=ctx)
        except click.exceptions.UsageError as e:
            click.echo(f"Error: {e}")
        except SystemExit:
            pass
        except Exception as e:
            click.echo(f"Error: {e}")


# ======================================================================
# Products
# ======================================================================

@main.group()
def products():
    """Manage products / SKUs."""
    pass


@products.command("list")
@click.option("--active/--all", default=True, help="Show only active products")
@click.option("--low-stock", is_flag=True, help="Show only low-stock items")
@pass_ctx
def products_list(ctx, active, low_stock):
    """List all products."""
    from cli_anything.inventory.core.products import list_products
    data = list_products(ctx.get_db(), active_only=active, low_stock=low_stock)
    ctx.output(data, table_columns=["sku", "name", "unit_cost", "sale_price",
                                     "supplier_name", "abc_rank", "active"])


@products.command("get")
@click.argument("sku")
@pass_ctx
def products_get(ctx, sku):
    """Get product details by SKU."""
    from cli_anything.inventory.core.products import get_product
    data = get_product(ctx.get_db(), sku)
    if not data:
        click.echo(f"Product '{sku}' not found.")
        sys.exit(1)
    ctx.output(data)


@products.command("create")
@click.option("--sku", required=True)
@click.option("--name", required=True)
@click.option("--cost", type=float, default=None, help="Unit cost")
@click.option("--price", type=float, default=None, help="Sale price")
@click.option("--supplier", default="", help="Default supplier name")
@click.option("--lead-time", type=int, default=14, help="Lead time in days")
@click.option("--reorder-point", type=int, default=0)
@pass_ctx
def products_create(ctx, sku, name, cost, price, supplier, lead_time, reorder_point):
    """Create a new product."""
    from cli_anything.inventory.core.products import create_product
    data = create_product(ctx.get_db(), sku=sku, name=name, unit_cost=cost,
                          sale_price=price, supplier_name=supplier,
                          lead_time_days=lead_time, reorder_point=reorder_point)
    click.echo(f"Created product: {sku}")
    ctx.output(data)


@products.command("update")
@click.argument("sku")
@click.option("--name", default=None)
@click.option("--cost", type=float, default=None)
@click.option("--price", type=float, default=None)
@click.option("--supplier", default=None)
@click.option("--lead-time", type=int, default=None)
@click.option("--reorder-point", type=int, default=None)
@pass_ctx
def products_update(ctx, sku, name, cost, price, supplier, lead_time, reorder_point):
    """Update a product by SKU."""
    from cli_anything.inventory.core.products import update_product
    data = update_product(ctx.get_db(), sku, name=name, unit_cost=cost,
                          sale_price=price, supplier_name=supplier,
                          lead_time_days=lead_time, reorder_point=reorder_point)
    click.echo(f"Updated product: {sku}")
    ctx.output(data)


@products.command("delete")
@click.argument("sku")
@pass_ctx
def products_delete(ctx, sku):
    """Deactivate a product (soft delete)."""
    from cli_anything.inventory.core.products import deactivate_product
    deactivate_product(ctx.get_db(), sku)
    click.echo(f"Deactivated product: {sku}")


# ======================================================================
# Inventory
# ======================================================================

@main.group()
def inventory():
    """Manage stock levels across warehouses."""
    pass


@inventory.command("list")
@click.option("--warehouse", "-w", default=None, help="Filter by warehouse name")
@pass_ctx
def inventory_list(ctx, warehouse):
    """Show inventory overview across all warehouses."""
    from cli_anything.inventory.core.stock import get_inventory_overview
    data = get_inventory_overview(ctx.get_db())
    if warehouse:
        data = [r for r in data if r.get("warehouse") == warehouse]
    ctx.output(data, table_columns=[
        "sku", "name", "warehouse", "quantity_on_hand", "quantity_committed",
        "available", "projected", "needs_reorder", "abc_rank",
    ])


@inventory.command("get")
@click.argument("sku")
@click.option("--warehouse", "-w", default=None)
@pass_ctx
def inventory_get(ctx, sku, warehouse):
    """Get stock levels for a specific SKU."""
    from cli_anything.inventory.core.stock import get_stock_for_sku
    data = get_stock_for_sku(ctx.get_db(), sku, warehouse)
    ctx.output(data)


@inventory.command("adjust")
@click.argument("sku")
@click.option("--warehouse", "-w", required=True)
@click.option("--quantity", "-q", type=int, required=True, help="+N to add, -N to remove")
@click.option("--reason", "-r", default="", help="Reason for adjustment")
@pass_ctx
def inventory_adjust(ctx, sku, warehouse, quantity, reason):
    """Manual stock adjustment."""
    from cli_anything.inventory.core.stock import adjust_stock
    data = adjust_stock(ctx.get_db(), sku, warehouse, quantity, reason)
    direction = "Added" if quantity > 0 else "Removed"
    click.echo(f"{direction} {abs(quantity)} units of {sku} at {warehouse}")
    ctx.output(data)


@inventory.command("transfer")
@click.argument("sku")
@click.option("--from", "from_wh", required=True, help="Source warehouse")
@click.option("--to", "to_wh", required=True, help="Destination warehouse")
@click.option("--quantity", "-q", type=int, required=True)
@pass_ctx
def inventory_transfer(ctx, sku, from_wh, to_wh, quantity):
    """Transfer stock between warehouses."""
    from cli_anything.inventory.core.stock import transfer_stock
    data = transfer_stock(ctx.get_db(), sku, from_wh, to_wh, quantity)
    click.echo(f"Transferred {quantity} units of {sku}: {from_wh} → {to_wh}")
    ctx.output(data)


@inventory.command("low-stock")
@pass_ctx
def inventory_low_stock(ctx):
    """Show items at or below reorder point."""
    from cli_anything.inventory.core.stock import get_low_stock
    data = get_low_stock(ctx.get_db())
    if not data:
        click.echo("No low-stock items. You're good!")
        return
    ctx.output(data, table_columns=[
        "sku", "name", "warehouse", "available", "reorder_point", "supplier_name",
    ])


# ======================================================================
# Sales Orders
# ======================================================================

@main.group()
def orders():
    """Sales orders — automated with human-in-the-loop approval."""
    pass


@orders.command("list")
@click.option("--status", type=click.Choice(
    ["PENDING_APPROVAL", "APPROVED", "PARTIAL", "FULFILLED", "CANCELLED"],
    case_sensitive=False), default=None)
@pass_ctx
def orders_list(ctx, status):
    """List sales orders."""
    from cli_anything.inventory.core.sales_orders import list_orders
    data = list_orders(ctx.get_db(), status)
    ctx.output(data, table_columns=[
        "order_number", "customer_name", "status", "source", "order_date",
    ])


@orders.command("get")
@click.argument("order_number")
@pass_ctx
def orders_get(ctx, order_number):
    """Get full order details."""
    from cli_anything.inventory.core.sales_orders import get_order
    data = get_order(ctx.get_db(), order_number)
    if not data:
        click.echo(f"Order '{order_number}' not found.")
        sys.exit(1)
    ctx.output(data)


@orders.command("create")
@click.option("--customer", required=True)
@click.option("--lines", required=True, help='JSON: [{"sku":"X","qty":5,"warehouse":"WH1"}]')
@click.option("--source", default="manual", type=click.Choice(["shopify", "manual", "dealer", "customer_app"]))
@click.option("--order-number", default=None, help="Auto-generated if not provided")
@click.option("--auto-approve", is_flag=True, help="Skip approval queue")
@pass_ctx
def orders_create(ctx, customer, lines, source, order_number, auto_approve):
    """Create a sales order (goes to approval queue by default)."""
    from cli_anything.inventory.core.sales_orders import create_order
    import uuid
    parsed_lines = json.loads(lines)
    if not order_number:
        order_number = f"SO-{uuid.uuid4().hex[:8].upper()}"
    data = create_order(ctx.get_db(), order_number, customer, parsed_lines,
                        source=source, auto_approve=auto_approve)
    if auto_approve:
        click.echo(f"Created and approved order: {order_number}")
    else:
        click.echo(f"Created order: {order_number} (pending approval)")
    ctx.output(data)


@orders.command("approve")
@click.argument("order_number")
@pass_ctx
def orders_approve(ctx, order_number):
    """Approve a pending sales order — commits inventory."""
    from cli_anything.inventory.core.sales_orders import approve_order
    data = approve_order(ctx.get_db(), order_number)
    click.echo(f"Approved order: {order_number}")
    ctx.output(data)


@orders.command("reject")
@click.argument("order_number")
@click.option("--reason", default="")
@pass_ctx
def orders_reject(ctx, order_number, reason):
    """Reject a pending sales order."""
    from cli_anything.inventory.core.sales_orders import reject_order
    data = reject_order(ctx.get_db(), order_number, reason)
    click.echo(f"Rejected order: {order_number}")


@orders.command("ship")
@click.argument("order_number")
@click.option("--lines", default=None, help='JSON: [{"sku":"X","qty":3}] or omit for full shipment')
@click.option("--tracking", default="", help="Tracking number")
@click.option("--tracking-url", default="", help="Tracking URL")
@pass_ctx
def orders_ship(ctx, order_number, lines, tracking, tracking_url):
    """Ship a sales order (full or partial)."""
    from cli_anything.inventory.core.sales_orders import ship_order
    parsed = json.loads(lines) if lines else None
    data = ship_order(ctx.get_db(), order_number, parsed, tracking, tracking_url)
    click.echo(f"Shipped order: {order_number} ({data.get('status', '')})")
    ctx.output(data)


@orders.command("backorders")
@pass_ctx
def orders_backorders(ctx):
    """Show all backordered items."""
    from cli_anything.inventory.core.sales_orders import get_backorders
    data = get_backorders(ctx.get_db())
    if not data:
        click.echo("No backorders. All orders are covered!")
        return
    ctx.output(data, table_columns=[
        "order_number", "customer_name", "sku", "product_name",
        "quantity_ordered", "quantity_shipped", "quantity_backordered",
        "stock_on_hand", "available",
    ])


@orders.command("pending")
@pass_ctx
def orders_pending(ctx):
    """Show items awaiting your approval."""
    from cli_anything.inventory.core.sales_orders import get_pending_approvals
    data = get_pending_approvals(ctx.get_db())
    if not data:
        click.echo("No pending approvals.")
        return
    for item in data:
        hours = item.get("hours_waiting", 0)
        click.echo(f"  {urgency_indicator(item['urgency'])} {item['summary']} "
                    f"(waiting {hours:.0f}h)")
    if ctx.json_mode:
        ctx.output(data)


# ======================================================================
# Purchase Orders
# ======================================================================

@main.group()
def purchase():
    """Purchase orders — create, send, receive."""
    pass


@purchase.command("list")
@click.option("--status", type=click.Choice(
    ["DRAFT", "SENT", "PARTIAL", "RECEIVED", "CANCELLED"],
    case_sensitive=False), default=None)
@pass_ctx
def purchase_list(ctx, status):
    """List purchase orders."""
    from cli_anything.inventory.core.purchase_orders import list_pos
    data = list_pos(ctx.get_db(), status)
    ctx.output(data, table_columns=[
        "po_number", "supplier_name", "status", "order_date",
        "expected_date", "auto_generated",
    ])


@purchase.command("get")
@click.argument("po_number")
@pass_ctx
def purchase_get(ctx, po_number):
    """Get full PO details."""
    from cli_anything.inventory.core.purchase_orders import get_po
    data = get_po(ctx.get_db(), po_number)
    if not data:
        click.echo(f"PO '{po_number}' not found.")
        sys.exit(1)
    ctx.output(data)


@purchase.command("create")
@click.option("--supplier", required=True)
@click.option("--lines", required=True, help='JSON: [{"sku":"X","qty":10,"warehouse":"WH1"}]')
@click.option("--po-number", default=None)
@click.option("--expected-days", type=int, default=None, help="Expected delivery in N days")
@pass_ctx
def purchase_create(ctx, supplier, lines, po_number, expected_days):
    """Create a purchase order."""
    from cli_anything.inventory.core.purchase_orders import create_po
    import uuid
    parsed = json.loads(lines)
    if not po_number:
        po_number = f"PO-{uuid.uuid4().hex[:8].upper()}"
    data = create_po(ctx.get_db(), po_number, supplier, parsed,
                     expected_days=expected_days)
    click.echo(f"Created PO: {po_number} (status: DRAFT)")
    ctx.output(data)


@purchase.command("send")
@click.argument("po_number")
@pass_ctx
def purchase_send(ctx, po_number):
    """Mark a PO as sent to supplier."""
    from cli_anything.inventory.core.purchase_orders import send_po
    data = send_po(ctx.get_db(), po_number)
    click.echo(f"PO {po_number} marked as SENT")


@purchase.command("receive")
@click.argument("po_number")
@click.option("--lines", default=None, help='JSON: [{"sku":"X","qty":8}] or omit for full receive')
@pass_ctx
def purchase_receive(ctx, po_number, lines):
    """Receive stock from a PO (full or partial)."""
    from cli_anything.inventory.core.purchase_orders import receive_po
    parsed = json.loads(lines) if lines else None
    data = receive_po(ctx.get_db(), po_number, parsed)
    click.echo(f"Received PO {po_number} ({data.get('status', '')})")
    ctx.output(data)


@purchase.command("cancel")
@click.argument("po_number")
@pass_ctx
def purchase_cancel(ctx, po_number):
    """Cancel a purchase order."""
    from cli_anything.inventory.core.purchase_orders import cancel_po
    cancel_po(ctx.get_db(), po_number)
    click.echo(f"Cancelled PO: {po_number}")


# ======================================================================
# Forecast
# ======================================================================

@main.group()
def forecast():
    """Demand forecasting + reorder recommendations."""
    pass


@forecast.command("run")
@click.option("--horizon", type=int, default=60, help="Forecast horizon in days")
@pass_ctx
def forecast_run(ctx, horizon):
    """Run full forecast cycle: ABC ranking, demand forecast, reorder recommendations."""
    from cli_anything.inventory.core.forecasting import run_full_forecast
    click.echo("Running forecast engine...")
    result = run_full_forecast(ctx.get_db())

    click.echo(f"\nProducts analyzed: {result['products_analyzed']}")
    click.echo(f"Products forecasted: {result['products_forecasted']}")
    click.echo(f"ABC breakdown: A={result['abc_breakdown']['A']}, "
               f"B={result['abc_breakdown']['B']}, C={result['abc_breakdown']['C']}")
    click.echo(f"\nReorder recommendations: {result['reorder_recommendations']}")
    click.echo(f"  CRITICAL: {result['critical_reorders']}")
    click.echo(f"  Total estimated PO cost: {format_currency(result['total_estimated_po_cost'])}")

    if result["recommendations"]:
        click.echo("\nTop recommendations:")
        for rec in result["recommendations"][:10]:
            click.echo(
                f"  {urgency_indicator(rec['urgency'])} "
                f"Order {rec['recommended_qty']} units "
                f"({format_currency(rec['estimated_cost'])}) "
                f"— {rec.get('reason', '')}"
            )

    if ctx.json_mode:
        ctx.output(result)


@forecast.command("velocity")
@click.argument("sku")
@pass_ctx
def forecast_velocity(ctx, sku):
    """Show sales velocity for a SKU."""
    from cli_anything.inventory.core.forecasting import compute_sales_velocity
    db = ctx.get_db()
    product = db.get_product_by_sku(sku)
    if not product:
        click.echo(f"Product '{sku}' not found.")
        sys.exit(1)
    history = db.get_sales_history(product["id"])
    velocity = compute_sales_velocity(history)
    ctx.output(velocity)


@forecast.command("abc")
@pass_ctx
def forecast_abc(ctx):
    """Run ABC analysis and show rankings."""
    from cli_anything.inventory.core.forecasting import compute_abc_ranking
    data = compute_abc_ranking(ctx.get_db())
    ctx.output(data, table_columns=[
        "sku", "name", "revenue_365d", "cumulative_pct", "abc_rank",
    ])


@forecast.command("recommendations")
@click.option("--status", default="PENDING",
              type=click.Choice(["PENDING", "APPROVED", "ORDERED", "SKIPPED"]))
@pass_ctx
def forecast_recommendations(ctx, status):
    """Show reorder recommendations."""
    data = ctx.get_db().get_reorder_recommendations(status)
    if not data:
        click.echo(f"No {status.lower()} recommendations.")
        return
    for rec in data:
        product = rec.get("products", {})
        click.echo(
            f"  {urgency_indicator(rec['urgency'])} "
            f"{product.get('sku', '?')} — order {rec['recommended_qty']} "
            f"from {rec['supplier_name']} "
            f"({format_currency(rec['estimated_cost'])}) "
            f"— stockout in {rec.get('days_until_stockout', '?')}d"
        )
        if rec.get("cash_available_at_order") is not None:
            click.echo(f"    Cash available: {format_currency(rec['cash_available_at_order'])}")
    if ctx.json_mode:
        ctx.output(data)


# ======================================================================
# Dashboard
# ======================================================================

@main.command()
@pass_ctx
def dashboard(ctx):
    """Quick overview of everything — the command you'll use most."""
    from cli_anything.inventory.core.dashboard import get_dashboard
    data = get_dashboard(ctx.get_db())

    if ctx.json_mode:
        ctx.output(data)
        return

    click.echo("=" * 60)
    click.echo("  INVENTORY DASHBOARD")
    click.echo("=" * 60)

    # Warehouses
    click.echo("\n  WAREHOUSES")
    for wh, stats in data["warehouse_summary"].items():
        click.echo(f"    {wh}: {stats['total_on_hand']} on hand, "
                    f"{stats['total_available']} available, "
                    f"{stats['total_skus']} SKUs "
                    f"({stats['low_stock_count']} low)")

    # Approvals
    if data["pending_approvals"] > 0:
        click.echo(f"\n  PENDING APPROVALS: {data['pending_approvals']}")
        for item in data["pending_approval_details"]:
            click.echo(f"    {urgency_indicator(item['urgency'])} {item['summary']}")

    # Orders
    click.echo(f"\n  SALES ORDERS")
    click.echo(f"    Pending approval: {data['pending_sales_orders']}")
    click.echo(f"    Open (approved):  {data['open_sales_orders']}")
    click.echo(f"    Backorders:       {data['backorder_count']}")

    if data["backorder_details"]:
        click.echo("    Top backorders:")
        for bo in data["backorder_details"][:5]:
            click.echo(f"      {bo['order_number']} — {bo['sku']} "
                        f"({bo['quantity_backordered']} short)")

    # POs
    click.echo(f"\n  PURCHASE ORDERS")
    click.echo(f"    Draft:  {data['draft_purchase_orders']}")
    click.echo(f"    Sent:   {data['open_purchase_orders']}")

    # Stock alerts
    if data["low_stock_count"] > 0:
        click.echo(f"\n  LOW STOCK ALERTS: {data['low_stock_count']} items")
        for item in data["low_stock_items"][:5]:
            click.echo(f"    {item['sku']} @ {item['warehouse']}: "
                        f"{item['available']} available "
                        f"(reorder at {item.get('reorder_point', '?')})")

    # Reorder recommendations
    if data["reorder_recommendations"] > 0:
        click.echo(f"\n  REORDER RECOMMENDATIONS: {data['reorder_recommendations']} "
                    f"({data['critical_reorders']} critical)")
        click.echo("    Run 'forecast recommendations' for details")

    # Cash
    if data["cash_projection"]:
        cp = data["cash_projection"]
        click.echo(f"\n  CASH POSITION")
        click.echo(f"    Bank balance:  {format_currency(cp.get('bank_balance'))}")
        click.echo(f"    AR (incoming): {format_currency(cp.get('accounts_receivable'))}")
        click.echo(f"    AP (outgoing): {format_currency(cp.get('accounts_payable'))}")
        click.echo(f"    Available:     {format_currency(cp.get('projected_available'))}")

    click.echo("\n" + "=" * 60)


# ======================================================================
# Approve (convenience shortcut)
# ======================================================================

@main.command("approve")
@click.argument("item_id", required=False)
@click.option("--all", "approve_all", is_flag=True, help="Approve all pending items")
@pass_ctx
def approve_cmd(ctx, item_id, approve_all):
    """Approve pending items (sales orders, PO recommendations)."""
    db = ctx.get_db()
    pending = db.get_pending_approvals()

    if not pending:
        click.echo("Nothing pending approval.")
        return

    if approve_all:
        for item in pending:
            if item["action_type"] == "SALES_ORDER":
                from cli_anything.inventory.core.sales_orders import approve_order
                try:
                    db.approve_sales_order(item["entity_id"])
                    click.echo(f"  Approved: {item['summary']}")
                except Exception as e:
                    click.echo(f"  Failed: {item['summary']} — {e}")
        return

    if item_id:
        # Find the approval queue entry
        for item in pending:
            if str(item["id"]).startswith(item_id) or \
               (item.get("entity_id") and str(item["entity_id"]).startswith(item_id)):
                if item["action_type"] == "SALES_ORDER":
                    db.approve_sales_order(item["entity_id"])
                    click.echo(f"Approved: {item['summary']}")
                    return
        click.echo(f"No pending item matching '{item_id}'")
        return

    # Interactive: show pending and ask
    click.echo("Pending approvals:")
    for i, item in enumerate(pending):
        click.echo(f"  [{i+1}] {urgency_indicator(item['urgency'])} {item['summary']}")
    click.echo("\nUse: approve <id> or approve --all")


if __name__ == "__main__":
    main()
