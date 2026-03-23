# CLI-Anything Inventory System — Implementation Plan

## Overview

Replace Katana MRP with a lightweight, AI-first inventory management CLI built on
CLI-Anything + Supabase. Controllable from Claude Code on macOS.

**What we're building**: `cli-anything-inventory` — a Click-based CLI that manages
finished-goods inventory across 2 warehouses, tracks purchase orders, surfaces
backorder status from sales orders, integrates with Shopify, ShipStation,
QuickBooks Online, and your customer app — with a **smart forecasting engine**
that predicts demand, generates cash-aware purchase order recommendations, and
stops you from going out of stock.

**Why this works**: Under 100 SKUs, no BOMs, no manufacturing orders. Katana is
overkill and doesn't solve your real problem (forecasting + cash-constrained
purchasing). A CLI-Anything tool backed by Supabase gives you real-time data, a
Postgres DB, full Claude Code control, and an AI-powered forecasting engine that
Katana doesn't offer — for a fraction of the cost.

---

## Architecture

```
┌─────────────────────────────────────────────────────┐
│                   Claude Code (Mac)                  │
│         "check backorder status for SKU-42"          │
└──────────────────────┬──────────────────────────────┘
                       │ invokes
                       ▼
┌─────────────────────────────────────────────────────┐
│              cli-anything-inventory                   │
│  Click CLI  │  REPL  │  --json mode for agents       │
├─────────────┼────────┼──────────────────────────────┤
│  inventory  │ orders │ purchase │ products │ sync    │
│  (2 WH)     │ (SO)   │ (PO)     │ (SKUs)   │ (integ)│
├─────────────┴────────┴──────────┴──────────┴────────┤
│            FORECASTING + SMART PURCHASING             │
│  Sales velocity │ Demand forecast │ Cash-aware POs    │
│  ABC ranking    │ Stockout risk   │ Reorder optimizer │
└──────────┬──────┴────┬───────┬───┴────┬─────────┬───┘
           │           │       │        │          │
           ▼           ▼       ▼        ▼          ▼
┌─────────────────────────────────────────────────────┐
│                    Supabase                           │
│  PostgreSQL + Row-Level Security + Realtime           │
│  Tables: products, inventory, sales_orders,           │
│     purchase_orders, warehouses, sync_log,            │
│     sales_history, forecasts, cash_projections        │
└─────────────────────────────────────────────────────┘
           │         │           │            │
           ▼         ▼           ▼            ▼
       Shopify   ShipStation   QuickBooks   Customer
       (orders)  (3PL/ship)   (accounting)    App
```

---

## Supabase Schema

### Tables

```sql
-- Warehouses (2 locations)
CREATE TABLE warehouses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    address TEXT,
    is_3pl BOOLEAN DEFAULT FALSE,  -- flag for ShipStation-managed warehouse
    created_at TIMESTAMPTZ DEFAULT now()
);

-- Products (under 100 SKUs, finished goods only)
CREATE TABLE products (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT,
    unit_cost NUMERIC(10,2),
    sale_price NUMERIC(10,2),
    reorder_point INTEGER DEFAULT 0,
    shopify_product_id TEXT,          -- link to Shopify
    quickbooks_item_id TEXT,          -- link to QBO
    active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

-- Inventory (stock levels per product per warehouse)
CREATE TABLE inventory (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id),
    warehouse_id UUID REFERENCES warehouses(id),
    quantity_on_hand INTEGER NOT NULL DEFAULT 0,
    quantity_committed INTEGER NOT NULL DEFAULT 0,  -- allocated to SOs
    quantity_incoming INTEGER NOT NULL DEFAULT 0,    -- from open POs
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(product_id, warehouse_id)
);
-- quantity_available = quantity_on_hand - quantity_committed

-- Sales Orders (dealer sales, backorder tracking)
CREATE TABLE sales_orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number TEXT NOT NULL UNIQUE,
    customer_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN'
        CHECK (status IN ('OPEN','PARTIAL','FULFILLED','CANCELLED')),
    shopify_order_id TEXT,
    shipstation_order_id TEXT,
    order_date DATE NOT NULL DEFAULT CURRENT_DATE,
    notes TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE sales_order_lines (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sales_order_id UUID REFERENCES sales_orders(id) ON DELETE CASCADE,
    product_id UUID REFERENCES products(id),
    quantity_ordered INTEGER NOT NULL,
    quantity_shipped INTEGER NOT NULL DEFAULT 0,
    quantity_backordered INTEGER GENERATED ALWAYS AS
        (quantity_ordered - quantity_shipped) STORED,
    warehouse_id UUID REFERENCES warehouses(id),
    unit_price NUMERIC(10,2),
    created_at TIMESTAMPTZ DEFAULT now()
);

-- Purchase Orders (inbound finished goods)
CREATE TABLE purchase_orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    po_number TEXT NOT NULL UNIQUE,
    supplier_name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT'
        CHECK (status IN ('DRAFT','SENT','PARTIAL','RECEIVED','CANCELLED')),
    order_date DATE NOT NULL DEFAULT CURRENT_DATE,
    expected_date DATE,
    quickbooks_po_id TEXT,
    notes TEXT,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE purchase_order_lines (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    purchase_order_id UUID REFERENCES purchase_orders(id) ON DELETE CASCADE,
    product_id UUID REFERENCES products(id),
    quantity_ordered INTEGER NOT NULL,
    quantity_received INTEGER NOT NULL DEFAULT 0,
    unit_cost NUMERIC(10,2),
    warehouse_id UUID REFERENCES warehouses(id),  -- destination warehouse
    created_at TIMESTAMPTZ DEFAULT now()
);

-- Stock Adjustments (manual corrections, transfers)
CREATE TABLE stock_adjustments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id),
    warehouse_id UUID REFERENCES warehouses(id),
    adjustment_type TEXT NOT NULL
        CHECK (adjustment_type IN ('ADJUSTMENT','TRANSFER_IN','TRANSFER_OUT','RECEIVE','SHIP')),
    quantity INTEGER NOT NULL,  -- positive = add, negative = remove
    reference TEXT,             -- e.g. "PO-001" or "SO-042"
    notes TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);

-- Sync log (track integration syncs)
CREATE TABLE sync_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    service TEXT NOT NULL,  -- 'shopify', 'shipstation', 'quickbooks'
    direction TEXT NOT NULL CHECK (direction IN ('PULL','PUSH')),
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('OK','ERROR')),
    details JSONB,
    created_at TIMESTAMPTZ DEFAULT now()
);

-- ============================================================
-- FORECASTING + CASH-AWARE PURCHASING TABLES
-- ============================================================

-- Daily sales history (aggregated from sales_order_lines)
-- Populated by sync + a nightly rollup function
CREATE TABLE sales_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id),
    sale_date DATE NOT NULL,
    quantity_sold INTEGER NOT NULL DEFAULT 0,
    revenue NUMERIC(10,2) DEFAULT 0,
    source TEXT DEFAULT 'shopify',  -- 'shopify', 'manual', 'dealer'
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(product_id, sale_date, source)
);

-- Supplier lead times (learned from actual PO data)
CREATE TABLE supplier_lead_times (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_name TEXT NOT NULL,
    product_id UUID REFERENCES products(id),
    avg_lead_days INTEGER NOT NULL,         -- average days from PO sent → received
    max_lead_days INTEGER NOT NULL,         -- worst case (for safety stock calc)
    last_calculated TIMESTAMPTZ DEFAULT now(),
    UNIQUE(supplier_name, product_id)
);

-- Forecast snapshots (generated by the forecast engine)
CREATE TABLE forecasts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id),
    forecast_date DATE NOT NULL,            -- date being forecasted
    method TEXT NOT NULL,                   -- 'ets', 'moving_avg', 'weighted_avg', 'ensemble'
    quantity_predicted NUMERIC(10,2) NOT NULL,
    confidence_low NUMERIC(10,2),           -- 80% confidence interval lower
    confidence_high NUMERIC(10,2),          -- 80% confidence interval upper
    abc_rank CHAR(1) CHECK (abc_rank IN ('A','B','C')),
    generated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(product_id, forecast_date, method)
);

-- Cash projections (pulled from QuickBooks + computed)
CREATE TABLE cash_projections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    projection_date DATE NOT NULL,
    bank_balance NUMERIC(12,2),             -- current bank balances
    accounts_receivable NUMERIC(12,2),      -- expected inflows
    accounts_payable NUMERIC(12,2),         -- expected outflows
    open_po_commitments NUMERIC(12,2),      -- POs already sent but not paid
    projected_available NUMERIC(12,2),      -- = bank + AR - AP - open POs
    generated_at TIMESTAMPTZ DEFAULT now()
);

-- Smart PO recommendations (output of the reorder optimizer)
CREATE TABLE reorder_recommendations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id),
    supplier_name TEXT NOT NULL,
    warehouse_id UUID REFERENCES warehouses(id),
    recommended_qty INTEGER NOT NULL,
    estimated_cost NUMERIC(10,2) NOT NULL,
    urgency TEXT NOT NULL CHECK (urgency IN ('CRITICAL','HIGH','MEDIUM','LOW')),
    stockout_date DATE,                     -- predicted date of stockout
    days_until_stockout INTEGER,
    cash_available_at_order NUMERIC(12,2),  -- projected cash when PO would ship
    reason TEXT,                            -- human-readable explanation
    status TEXT DEFAULT 'PENDING'
        CHECK (status IN ('PENDING','APPROVED','ORDERED','SKIPPED')),
    created_at TIMESTAMPTZ DEFAULT now()
);
```

### Views

```sql
-- Backorder summary (the key view you need)
CREATE VIEW backorder_status AS
SELECT
    so.order_number,
    so.customer_name,
    p.sku,
    p.name AS product_name,
    sol.quantity_ordered,
    sol.quantity_shipped,
    sol.quantity_backordered,
    COALESCE(inv.quantity_on_hand, 0) AS stock_on_hand,
    COALESCE(inv.quantity_on_hand, 0) - COALESCE(inv.quantity_committed, 0) AS available,
    so.status AS order_status
FROM sales_order_lines sol
JOIN sales_orders so ON so.id = sol.sales_order_id
JOIN products p ON p.id = sol.product_id
LEFT JOIN inventory inv ON inv.product_id = sol.product_id
    AND inv.warehouse_id = sol.warehouse_id
WHERE sol.quantity_backordered > 0;

-- Inventory overview across both warehouses
CREATE VIEW inventory_overview AS
SELECT
    p.sku,
    p.name,
    w.name AS warehouse,
    i.quantity_on_hand,
    i.quantity_committed,
    i.quantity_incoming,
    i.quantity_on_hand - i.quantity_committed AS available,
    CASE WHEN (i.quantity_on_hand - i.quantity_committed) <= p.reorder_point
         THEN TRUE ELSE FALSE END AS needs_reorder
FROM inventory i
JOIN products p ON p.id = i.product_id
JOIN warehouses w ON w.id = i.warehouse_id
WHERE p.active = TRUE
ORDER BY p.sku, w.name;
```

---

## CLI Command Structure

### Command Groups (~30 commands)

```bash
cli-anything-inventory [--json] [--warehouse WH] COMMAND

# Products
  products list [--active] [--low-stock]
  products get <sku>
  products create --sku SKU --name NAME [--cost X] [--price X]
  products update <sku> --field value
  products delete <sku>

# Inventory
  inventory list [--warehouse WH]
  inventory get <sku> [--warehouse WH]
  inventory adjust <sku> --warehouse WH --quantity +/-N --reason "..."
  inventory transfer <sku> --from WH1 --to WH2 --quantity N
  inventory low-stock                    # show items at/below reorder point
  inventory receive <po-number>          # receive PO into stock

# Sales Orders (dealer sales + backorder tracking)
  orders list [--status STATUS]
  orders get <order-number>
  orders create --customer NAME --lines '[{"sku":"X","qty":5}]'
  orders ship <order-number> [--partial] --lines '[{"sku":"X","qty":3}]'
  orders backorders                      # THE key command — show all backorders
  orders cancel <order-number>

# Purchase Orders
  purchase list [--status STATUS]
  purchase get <po-number>
  purchase create --supplier NAME --lines '[{"sku":"X","qty":10,"warehouse":"WH1"}]'
  purchase receive <po-number> [--partial] --lines '[{"sku":"X","qty":8}]'
  purchase cancel <po-number>

# Sync (integrations)
  sync shopify [--pull|--push]           # sync orders/products with Shopify
  sync shipstation [--pull|--push]       # sync shipments/tracking
  sync quickbooks [--pull|--push]        # sync invoices/POs
  sync status                            # show last sync times + errors
  sync log [--service NAME] [--limit N]  # view sync history

# Dashboard (quick overview)
  dashboard                              # stock summary, open POs, backorders
```

---

## Integration Modules

### 1. Shopify (via Shopify CLI / Admin API)
- **Pull**: Import new Shopify orders → create sales orders
- **Push**: Update inventory levels in Shopify from our stock
- **Link**: Map `products.shopify_product_id` ↔ Shopify product
- **Auth**: Shopify Admin API token (env var `SHOPIFY_ACCESS_TOKEN`)

### 2. ShipStation (REST API)
- **Pull**: Get shipping status, tracking numbers → update SO fulfillment
- **Push**: Create shipments from fulfilled sales orders
- **3PL warehouse**: Flag one warehouse as 3PL-managed, sync stock from ShipStation
- **Auth**: API key + secret (env vars `SHIPSTATION_API_KEY`, `SHIPSTATION_API_SECRET`)

### 3. QuickBooks Online (via python-quickbooks or REST API)
- **Pull**: Import POs, sync payment status
- **Push**: Create invoices from fulfilled SOs, push inventory adjustments
- **Link**: Map `products.quickbooks_item_id` ↔ QBO item
- **Auth**: OAuth2 (env vars `QBO_CLIENT_ID`, `QBO_CLIENT_SECRET`, `QBO_REFRESH_TOKEN`)

### 4. Customer App (TBD — needs your input on what this app is)
- Placeholder integration module
- Likely REST API or webhook-based

---

## Project Structure

```
katana-replacement/agent-harness/
├── INVENTORY.md                         # Architecture analysis doc
├── setup.py                             # PyPI packaging
├── requirements.txt                     # Python deps
├── supabase/
│   └── migrations/
│       └── 001_initial_schema.sql       # Tables + views above
└── cli_anything/                        # NO __init__.py (namespace pkg)
    └── inventory/
        ├── __init__.py
        ├── inventory_cli.py             # Main Click CLI (~800 lines)
        ├── __main__.py                  # python -m entry point
        ├── core/
        │   ├── products.py              # Product CRUD
        │   ├── stock.py                 # Inventory ops, adjustments, transfers
        │   ├── sales_orders.py          # SO CRUD + backorder logic
        │   ├── purchase_orders.py       # PO CRUD + receiving
        │   └── dashboard.py             # Overview / summary queries
        ├── integrations/
        │   ├── shopify_sync.py          # Shopify Admin API
        │   ├── shipstation_sync.py      # ShipStation REST API
        │   ├── quickbooks_sync.py       # QBO OAuth2 + REST
        │   └── sync_engine.py           # Common sync logic + logging
        ├── utils/
        │   ├── supabase_client.py       # Supabase Python client wrapper
        │   ├── repl_skin.py             # Unified REPL (from CLI-Anything)
        │   └── formatters.py            # Table/JSON output formatting
        └── tests/
            ├── TEST.md
            ├── test_core.py             # Unit tests (mocked Supabase)
            ├── test_integrations.py      # Integration sync tests
            └── test_full_e2e.py         # E2E with real Supabase
```

---

## Implementation Phases

### Phase 1: Foundation (Core system)
1. Set up Supabase project + run migration SQL
2. Build `supabase_client.py` wrapper (auth, CRUD helpers)
3. Build `products.py` core module + CLI commands
4. Build `stock.py` (inventory tracking, 2 warehouses)
5. Build `inventory_cli.py` main Click entrypoint + REPL
6. Write unit tests for core modules

### Phase 2: Orders
7. Build `sales_orders.py` (create, ship, backorder tracking)
8. Build `purchase_orders.py` (create, receive into stock)
9. Build `dashboard.py` (overview command)
10. Write order-related tests

### Phase 3: Integrations
11. Shopify sync module (pull orders, push inventory)
12. ShipStation sync module (pull tracking, push shipments)
13. QuickBooks sync module (push invoices, pull PO data)
14. Sync engine with logging and error handling
15. Integration tests

### Phase 4: Polish & Deploy
16. REPL mode with branded skin
17. `--json` output for all commands
18. `pip install -e .` setup + console_scripts entry point
19. Full E2E test suite
20. Documentation (INVENTORY.md, README)

---

## Environment Variables

```bash
# Supabase
export SUPABASE_URL="https://your-project.supabase.co"
export SUPABASE_KEY="your-anon-or-service-role-key"

# Shopify
export SHOPIFY_STORE="your-store.myshopify.com"
export SHOPIFY_ACCESS_TOKEN="shpat_..."

# ShipStation
export SHIPSTATION_API_KEY="..."
export SHIPSTATION_API_SECRET="..."

# QuickBooks Online
export QBO_CLIENT_ID="..."
export QBO_CLIENT_SECRET="..."
export QBO_REFRESH_TOKEN="..."
export QBO_COMPANY_ID="..."
```

---

## What This Replaces from Katana

| Katana Feature | Our Replacement | Notes |
|---|---|---|
| Product catalog | `products` commands + Supabase | Under 100 SKUs, simple |
| Multi-warehouse inventory | `inventory` commands + 2 warehouse rows | Simpler than Katana's model |
| Sales orders | `orders` commands + Shopify sync | Dealer sales captured |
| Backorder tracking | `orders backorders` + `backorder_status` view | Computed automatically |
| Purchase orders | `purchase` commands | Create, receive, track |
| ShipStation integration | `sync shipstation` | Pull tracking, push shipments |
| Shopify integration | `sync shopify` | Pull orders, push inventory |
| QuickBooks integration | `sync quickbooks` | Push invoices, pull PO data |
| BOMs / Manufacturing | NOT NEEDED | You don't use these |
| MRP planning | NOT NEEDED | You don't use this |

---

## What You Save

- **Katana Professional**: ~$799/mo (for API access)
- **This system**: Supabase free tier (up to 500MB, 50K rows) + $0
- **Total savings**: ~$799/mo = ~$9,588/year

## What You Gain

- Full control over your data
- AI-first interface (Claude Code can manage everything)
- No feature bloat — only what you need
- Custom integrations without middleware
- Git-trackable schema migrations
