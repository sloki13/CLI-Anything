-- ============================================================
-- CLI-Anything Inventory System — Initial Schema
-- Replaces Katana MRP for lightweight finished-goods management
-- ============================================================

-- Warehouses (2 locations)
CREATE TABLE warehouses (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    address TEXT,
    is_3pl BOOLEAN DEFAULT FALSE,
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
    lead_time_days INTEGER DEFAULT 14,
    supplier_name TEXT,
    shopify_product_id TEXT,
    quickbooks_item_id TEXT,
    katana_product_id TEXT,           -- for migration mapping
    abc_rank CHAR(1) CHECK (abc_rank IN ('A','B','C')),
    active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
);

-- Inventory (stock levels per product per warehouse)
CREATE TABLE inventory (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id) ON DELETE CASCADE,
    warehouse_id UUID REFERENCES warehouses(id) ON DELETE CASCADE,
    quantity_on_hand INTEGER NOT NULL DEFAULT 0,
    quantity_committed INTEGER NOT NULL DEFAULT 0,
    quantity_incoming INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(product_id, warehouse_id)
);

-- Sales Orders (dealer sales — auto-created from Shopify, human-approved)
CREATE TABLE sales_orders (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    order_number TEXT NOT NULL UNIQUE,
    customer_name TEXT NOT NULL,
    customer_email TEXT,
    status TEXT NOT NULL DEFAULT 'PENDING_APPROVAL'
        CHECK (status IN (
            'PENDING_APPROVAL',   -- auto-created, awaiting human approval
            'APPROVED',           -- human approved, inventory committed
            'PARTIAL',            -- partially shipped
            'FULFILLED',          -- fully shipped
            'CANCELLED'
        )),
    source TEXT DEFAULT 'manual'
        CHECK (source IN ('shopify', 'manual', 'dealer', 'customer_app')),
    shopify_order_id TEXT,
    shopify_order_number TEXT,
    shipstation_order_id TEXT,
    tracking_number TEXT,
    tracking_url TEXT,
    order_date DATE NOT NULL DEFAULT CURRENT_DATE,
    approved_at TIMESTAMPTZ,
    shipped_at TIMESTAMPTZ,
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
    auto_generated BOOLEAN DEFAULT FALSE,   -- TRUE if created by forecast engine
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
    warehouse_id UUID REFERENCES warehouses(id),
    created_at TIMESTAMPTZ DEFAULT now()
);

-- Stock Adjustments (manual corrections, transfers, receives, ships)
CREATE TABLE stock_adjustments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id),
    warehouse_id UUID REFERENCES warehouses(id),
    adjustment_type TEXT NOT NULL
        CHECK (adjustment_type IN (
            'ADJUSTMENT', 'TRANSFER_IN', 'TRANSFER_OUT',
            'RECEIVE', 'SHIP', 'RETURN'
        )),
    quantity INTEGER NOT NULL,
    reference TEXT,
    notes TEXT,
    created_at TIMESTAMPTZ DEFAULT now()
);

-- Approval Queue (human-in-the-loop for automated actions)
CREATE TABLE approval_queue (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    action_type TEXT NOT NULL
        CHECK (action_type IN (
            'SALES_ORDER',         -- new SO from Shopify needs approval
            'PURCHASE_ORDER',      -- forecast-generated PO needs approval
            'STOCK_ADJUSTMENT',    -- large adjustment needs review
            'REORDER'              -- reorder recommendation needs approval
        )),
    entity_id UUID,                -- references the SO/PO/etc id
    entity_table TEXT NOT NULL,    -- 'sales_orders', 'purchase_orders', etc
    summary TEXT NOT NULL,         -- human-readable description
    details JSONB,                 -- full context for the action
    urgency TEXT DEFAULT 'MEDIUM'
        CHECK (urgency IN ('CRITICAL','HIGH','MEDIUM','LOW')),
    status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING','APPROVED','REJECTED','EXPIRED')),
    decided_at TIMESTAMPTZ,
    decided_by TEXT,               -- who approved/rejected
    created_at TIMESTAMPTZ DEFAULT now()
);

-- ============================================================
-- SYNC & INTEGRATION TRACKING
-- ============================================================

CREATE TABLE sync_log (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    service TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('PULL','PUSH')),
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    status TEXT NOT NULL CHECK (status IN ('OK','ERROR')),
    details JSONB,
    created_at TIMESTAMPTZ DEFAULT now()
);

-- ============================================================
-- FORECASTING + CASH-AWARE PURCHASING
-- ============================================================

-- Daily sales history (populated from Katana migration + ongoing Shopify sync)
CREATE TABLE sales_history (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id) ON DELETE CASCADE,
    sale_date DATE NOT NULL,
    quantity_sold INTEGER NOT NULL DEFAULT 0,
    revenue NUMERIC(10,2) DEFAULT 0,
    source TEXT DEFAULT 'shopify',
    created_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(product_id, sale_date, source)
);

-- Supplier lead times (learned from actual PO receive dates)
CREATE TABLE supplier_lead_times (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    supplier_name TEXT NOT NULL,
    product_id UUID REFERENCES products(id) ON DELETE CASCADE,
    avg_lead_days INTEGER NOT NULL,
    max_lead_days INTEGER NOT NULL,
    sample_count INTEGER DEFAULT 0,
    last_calculated TIMESTAMPTZ DEFAULT now(),
    UNIQUE(supplier_name, product_id)
);

-- Forecast snapshots
CREATE TABLE forecasts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id) ON DELETE CASCADE,
    forecast_date DATE NOT NULL,
    method TEXT NOT NULL,
    quantity_predicted NUMERIC(10,2) NOT NULL,
    confidence_low NUMERIC(10,2),
    confidence_high NUMERIC(10,2),
    generated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(product_id, forecast_date, method)
);

-- Cash projections (from QuickBooks data)
CREATE TABLE cash_projections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    projection_date DATE NOT NULL UNIQUE,
    bank_balance NUMERIC(12,2),
    accounts_receivable NUMERIC(12,2),
    accounts_payable NUMERIC(12,2),
    open_po_commitments NUMERIC(12,2),
    projected_available NUMERIC(12,2),
    generated_at TIMESTAMPTZ DEFAULT now()
);

-- Reorder recommendations (output of forecast + cash engine)
CREATE TABLE reorder_recommendations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    product_id UUID REFERENCES products(id) ON DELETE CASCADE,
    supplier_name TEXT NOT NULL,
    warehouse_id UUID REFERENCES warehouses(id),
    recommended_qty INTEGER NOT NULL,
    estimated_cost NUMERIC(10,2) NOT NULL,
    urgency TEXT NOT NULL CHECK (urgency IN ('CRITICAL','HIGH','MEDIUM','LOW')),
    stockout_date DATE,
    days_until_stockout INTEGER,
    cash_available_at_order NUMERIC(12,2),
    reason TEXT,
    status TEXT DEFAULT 'PENDING'
        CHECK (status IN ('PENDING','APPROVED','ORDERED','SKIPPED')),
    created_at TIMESTAMPTZ DEFAULT now()
);

-- ============================================================
-- VIEWS
-- ============================================================

-- Backorder summary
CREATE VIEW backorder_status AS
SELECT
    so.order_number,
    so.customer_name,
    so.source,
    p.sku,
    p.name AS product_name,
    sol.quantity_ordered,
    sol.quantity_shipped,
    sol.quantity_backordered,
    COALESCE(inv.quantity_on_hand, 0) AS stock_on_hand,
    COALESCE(inv.quantity_on_hand, 0) - COALESCE(inv.quantity_committed, 0) AS available,
    so.status AS order_status,
    so.order_date
FROM sales_order_lines sol
JOIN sales_orders so ON so.id = sol.sales_order_id
JOIN products p ON p.id = sol.product_id
LEFT JOIN inventory inv ON inv.product_id = sol.product_id
    AND inv.warehouse_id = sol.warehouse_id
WHERE sol.quantity_backordered > 0
ORDER BY so.order_date;

-- Inventory overview across both warehouses
CREATE VIEW inventory_overview AS
SELECT
    p.sku,
    p.name,
    p.abc_rank,
    w.name AS warehouse,
    i.quantity_on_hand,
    i.quantity_committed,
    i.quantity_incoming,
    i.quantity_on_hand - i.quantity_committed AS available,
    i.quantity_on_hand - i.quantity_committed + i.quantity_incoming AS projected,
    p.reorder_point,
    CASE WHEN (i.quantity_on_hand - i.quantity_committed) <= p.reorder_point
         THEN TRUE ELSE FALSE END AS needs_reorder,
    p.supplier_name,
    p.lead_time_days
FROM inventory i
JOIN products p ON p.id = i.product_id
JOIN warehouses w ON w.id = i.warehouse_id
WHERE p.active = TRUE
ORDER BY p.abc_rank, p.sku, w.name;

-- Pending approvals
CREATE VIEW pending_approvals AS
SELECT
    aq.id,
    aq.action_type,
    aq.summary,
    aq.urgency,
    aq.details,
    aq.created_at,
    EXTRACT(EPOCH FROM (now() - aq.created_at)) / 3600 AS hours_waiting
FROM approval_queue aq
WHERE aq.status = 'PENDING'
ORDER BY
    CASE aq.urgency
        WHEN 'CRITICAL' THEN 1
        WHEN 'HIGH' THEN 2
        WHEN 'MEDIUM' THEN 3
        WHEN 'LOW' THEN 4
    END,
    aq.created_at;

-- ============================================================
-- INDEXES
-- ============================================================

CREATE INDEX idx_sales_history_product_date ON sales_history(product_id, sale_date);
CREATE INDEX idx_forecasts_product_date ON forecasts(product_id, forecast_date);
CREATE INDEX idx_sales_orders_status ON sales_orders(status);
CREATE INDEX idx_sales_orders_shopify ON sales_orders(shopify_order_id);
CREATE INDEX idx_purchase_orders_status ON purchase_orders(status);
CREATE INDEX idx_approval_queue_status ON approval_queue(status);
CREATE INDEX idx_sync_log_service ON sync_log(service, created_at);
