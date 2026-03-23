"""
Demand Forecasting + Cash-Aware Reorder Engine

Solves the core problem: "I'm always out of stock because I suck at forecasting
and ordering, and I need to know if I can afford the POs."

Approach:
  1. Pull sales history per SKU from Supabase
  2. Classify SKUs by demand pattern (smooth, lumpy, seasonal)
  3. Run appropriate forecast model (ETS, weighted moving avg, or ensemble)
  4. Calculate dynamic reorder points using actual supplier lead times
  5. Score urgency based on days-until-stockout
  6. Check projected cash to see if you can afford the PO
  7. Generate ranked reorder recommendations with human approval
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from collections import defaultdict
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from cli_anything.inventory.utils.supabase_client import InventoryDB


# ======================================================================
# Sales Velocity & ABC Analysis
# ======================================================================

def compute_sales_velocity(history: list[dict], window_days: int = 30) -> dict:
    """
    Compute sales velocity metrics from daily sales history.

    Returns:
        {
            "avg_daily_30d": float,    # recent 30-day average
            "avg_daily_90d": float,    # 90-day average
            "avg_daily_all": float,    # all-time average
            "trend": float,            # positive = accelerating, negative = decelerating
            "variability": float,      # coefficient of variation (0=stable, >1=lumpy)
            "total_units": int,
            "total_revenue": float,
            "active_days": int,
        }
    """
    if not history:
        return {
            "avg_daily_30d": 0, "avg_daily_90d": 0, "avg_daily_all": 0,
            "trend": 0, "variability": 0, "total_units": 0,
            "total_revenue": 0, "active_days": 0,
        }

    today = date.today()

    # Parse into daily quantities
    daily = {}
    for row in history:
        d = row["sale_date"] if isinstance(row["sale_date"], date) \
            else date.fromisoformat(str(row["sale_date"])[:10])
        daily[d] = daily.get(d, 0) + row["quantity_sold"]

    if not daily:
        return {
            "avg_daily_30d": 0, "avg_daily_90d": 0, "avg_daily_all": 0,
            "trend": 0, "variability": 0, "total_units": 0,
            "total_revenue": 0, "active_days": 0,
        }

    min_date = min(daily.keys())
    total_span = max(1, (today - min_date).days)

    # Fill zeros for days with no sales
    all_days = []
    current = min_date
    while current <= today:
        all_days.append(daily.get(current, 0))
        current += timedelta(days=1)

    arr = np.array(all_days, dtype=float)

    # Windowed averages
    avg_30 = float(np.mean(arr[-30:])) if len(arr) >= 30 else float(np.mean(arr))
    avg_90 = float(np.mean(arr[-90:])) if len(arr) >= 90 else float(np.mean(arr))
    avg_all = float(np.mean(arr))

    # Trend: compare recent 30d avg vs prior 30d avg
    if len(arr) >= 60:
        recent = float(np.mean(arr[-30:]))
        prior = float(np.mean(arr[-60:-30]))
        trend = (recent - prior) / max(prior, 0.01)
    else:
        trend = 0.0

    # Variability (coefficient of variation)
    mean_val = float(np.mean(arr))
    std_val = float(np.std(arr))
    variability = std_val / max(mean_val, 0.01)

    total_units = sum(r["quantity_sold"] for r in history)
    total_revenue = sum(float(r.get("revenue", 0)) for r in history)

    return {
        "avg_daily_30d": round(avg_30, 2),
        "avg_daily_90d": round(avg_90, 2),
        "avg_daily_all": round(avg_all, 2),
        "trend": round(trend, 3),
        "variability": round(variability, 2),
        "total_units": total_units,
        "total_revenue": round(total_revenue, 2),
        "active_days": total_span,
    }


def compute_abc_ranking(db: InventoryDB) -> list[dict]:
    """
    ABC analysis: rank products by revenue contribution.
    A = top 80% of revenue (typically ~20% of SKUs)
    B = next 15% of revenue
    C = bottom 5% of revenue
    """
    products = db.list_products(active_only=True)
    product_revenue = []

    for p in products:
        history = db.get_sales_history(p["id"], days=365)
        total_rev = sum(float(r.get("revenue", 0)) for r in history)
        product_revenue.append({"product": p, "revenue": total_rev})

    # Sort by revenue descending
    product_revenue.sort(key=lambda x: x["revenue"], reverse=True)
    total = sum(pr["revenue"] for pr in product_revenue) or 1

    cumulative = 0
    results = []
    for pr in product_revenue:
        cumulative += pr["revenue"]
        pct = cumulative / total

        if pct <= 0.80:
            rank = "A"
        elif pct <= 0.95:
            rank = "B"
        else:
            rank = "C"

        results.append({
            "sku": pr["product"]["sku"],
            "name": pr["product"]["name"],
            "revenue_365d": round(pr["revenue"], 2),
            "cumulative_pct": round(pct * 100, 1),
            "abc_rank": rank,
        })

        # Update product in DB
        db.update("products", pr["product"]["id"], {"abc_rank": rank})

    return results


# ======================================================================
# Demand Forecasting
# ======================================================================

def forecast_demand(history: list[dict], horizon_days: int = 30,
                    method: str = "auto") -> dict:
    """
    Forecast future daily demand for a single SKU.

    Methods:
        - "weighted_avg": Weighted moving average (recent data weighted more)
        - "ets": Exponential smoothing (Holt-Winters additive)
        - "auto": Pick best method based on data characteristics

    Returns:
        {
            "method": str,
            "daily_forecast": float,
            "total_forecast": float,       # total over horizon
            "confidence_low": float,        # 80% CI lower
            "confidence_high": float,       # 80% CI upper
            "data_points": int,
        }
    """
    velocity = compute_sales_velocity(history)

    if velocity["active_days"] < 14:
        # Not enough data — use simple average
        return {
            "method": "simple_avg",
            "daily_forecast": velocity["avg_daily_all"],
            "total_forecast": round(velocity["avg_daily_all"] * horizon_days, 1),
            "confidence_low": 0,
            "confidence_high": round(velocity["avg_daily_all"] * horizon_days * 2, 1),
            "data_points": velocity["active_days"],
        }

    if method == "auto":
        # Pick method based on variability
        if velocity["variability"] < 0.5:
            method = "ets"       # smooth demand → exponential smoothing
        elif velocity["variability"] < 1.5:
            method = "weighted_avg"  # moderate variability
        else:
            method = "weighted_avg"  # lumpy demand — keep it simple

    if method == "weighted_avg":
        return _forecast_weighted_avg(history, velocity, horizon_days)
    elif method == "ets":
        return _forecast_ets(history, velocity, horizon_days)
    else:
        return _forecast_weighted_avg(history, velocity, horizon_days)


def _forecast_weighted_avg(history: list[dict], velocity: dict,
                           horizon_days: int) -> dict:
    """Weighted moving average: 50% last 30d, 30% 30-60d, 20% 60-90d."""
    w30 = velocity["avg_daily_30d"]
    w90 = velocity["avg_daily_90d"]
    wall = velocity["avg_daily_all"]

    # Weight recent data more heavily
    if velocity["active_days"] >= 90:
        forecast = 0.5 * w30 + 0.3 * w90 + 0.2 * wall
    elif velocity["active_days"] >= 30:
        forecast = 0.6 * w30 + 0.4 * w90
    else:
        forecast = w30

    # Apply trend adjustment (cap at +/- 30%)
    trend_adj = max(-0.3, min(0.3, velocity["trend"]))
    forecast *= (1 + trend_adj)
    forecast = max(0, forecast)

    # Confidence interval based on variability
    std_est = forecast * velocity["variability"]
    total = forecast * horizon_days
    ci_range = 1.28 * std_est * math.sqrt(horizon_days)  # 80% CI

    return {
        "method": "weighted_avg",
        "daily_forecast": round(forecast, 2),
        "total_forecast": round(total, 1),
        "confidence_low": round(max(0, total - ci_range), 1),
        "confidence_high": round(total + ci_range, 1),
        "data_points": velocity["active_days"],
    }


def _forecast_ets(history: list[dict], velocity: dict,
                  horizon_days: int) -> dict:
    """Simple exponential smoothing with trend (Holt's method)."""
    today = date.today()
    daily = {}
    for row in history:
        d = row["sale_date"] if isinstance(row["sale_date"], date) \
            else date.fromisoformat(str(row["sale_date"])[:10])
        daily[d] = daily.get(d, 0) + row["quantity_sold"]

    min_date = min(daily.keys())
    series = []
    current = min_date
    while current <= today:
        series.append(float(daily.get(current, 0)))
        current += timedelta(days=1)

    if len(series) < 7:
        return _forecast_weighted_avg(history, velocity, horizon_days)

    # Use weekly aggregation to reduce noise
    weekly = []
    for i in range(0, len(series) - 6, 7):
        weekly.append(sum(series[i:i+7]))

    if len(weekly) < 3:
        return _forecast_weighted_avg(history, velocity, horizon_days)

    # Holt's exponential smoothing
    alpha = 0.3   # level smoothing
    beta = 0.1    # trend smoothing

    level = weekly[0]
    trend = (weekly[1] - weekly[0]) if len(weekly) > 1 else 0

    for val in weekly[1:]:
        prev_level = level
        level = alpha * val + (1 - alpha) * (level + trend)
        trend = beta * (level - prev_level) + (1 - beta) * trend

    # Forecast: weeks ahead
    weeks_ahead = max(1, horizon_days / 7)
    weekly_forecast = max(0, level + trend * weeks_ahead)
    daily_forecast = weekly_forecast / 7

    # Residuals for CI
    residuals = []
    l, t = weekly[0], 0
    for val in weekly[1:]:
        pred = l + t
        residuals.append(val - pred)
        prev_l = l
        l = alpha * val + (1 - alpha) * (l + t)
        t = beta * (l - prev_l) + (1 - beta) * t

    if residuals:
        rmse = math.sqrt(sum(r**2 for r in residuals) / len(residuals))
    else:
        rmse = daily_forecast * 0.5

    total = daily_forecast * horizon_days
    ci_range = 1.28 * rmse * math.sqrt(weeks_ahead) / 7 * horizon_days

    return {
        "method": "ets",
        "daily_forecast": round(daily_forecast, 2),
        "total_forecast": round(total, 1),
        "confidence_low": round(max(0, total - ci_range), 1),
        "confidence_high": round(total + ci_range, 1),
        "data_points": velocity["active_days"],
    }


# ======================================================================
# Reorder Point & Safety Stock
# ======================================================================

def calculate_reorder_point(velocity: dict, lead_time_days: int,
                            max_lead_time_days: int | None = None,
                            service_level: float = 0.95) -> dict:
    """
    Dynamic reorder point calculation.

    ROP = (avg daily sales * lead time) + safety stock
    Safety stock = (max daily * max lead time) - (avg daily * avg lead time)

    Returns:
        {
            "reorder_point": int,
            "safety_stock": int,
            "daily_usage": float,
            "lead_time_demand": float,
        }
    """
    daily = velocity["avg_daily_30d"]
    max_lt = max_lead_time_days or int(lead_time_days * 1.5)

    # Estimate max daily demand (mean + 1.65 * std for 95th percentile)
    max_daily = daily * (1 + velocity["variability"] * 1.65)

    safety_stock = max(0, (max_daily * max_lt) - (daily * lead_time_days))
    lead_time_demand = daily * lead_time_days
    rop = lead_time_demand + safety_stock

    return {
        "reorder_point": math.ceil(rop),
        "safety_stock": math.ceil(safety_stock),
        "daily_usage": round(daily, 2),
        "lead_time_demand": round(lead_time_demand, 1),
    }


# ======================================================================
# Cash-Aware Reorder Optimizer
# ======================================================================

def generate_reorder_recommendations(db: InventoryDB,
                                     horizon_days: int = 60) -> list[dict]:
    """
    The main engine: generate smart, cash-aware PO recommendations.

    For each active product:
      1. Forecast demand over horizon
      2. Calculate when stockout will occur
      3. Determine optimal reorder qty
      4. Check if cash is available
      5. Rank by urgency

    Returns list of recommendations sorted by urgency.
    """
    products = db.list_products(active_only=True)
    cash = db.get_latest_cash_projection()
    available_cash = float(cash["projected_available"]) if cash else None

    recommendations = []
    total_po_cost = 0

    for product in products:
        history = db.get_sales_history(product["id"], days=365)
        velocity = compute_sales_velocity(history)

        if velocity["avg_daily_30d"] == 0:
            continue  # no sales, no forecast needed

        # Get stock across all warehouses
        stock_rows = db.get_stock(product["id"])
        total_on_hand = sum(r["quantity_on_hand"] for r in stock_rows)
        total_committed = sum(r["quantity_committed"] for r in stock_rows)
        total_incoming = sum(r["quantity_incoming"] for r in stock_rows)
        available = total_on_hand - total_committed + total_incoming

        # Forecast demand
        forecast = forecast_demand(history, horizon_days=horizon_days)
        daily_demand = forecast["daily_forecast"]

        if daily_demand <= 0:
            continue

        # Days until stockout
        days_to_stockout = available / daily_demand if daily_demand > 0 else 999
        stockout_date = date.today() + timedelta(days=int(days_to_stockout))

        # Lead time
        lead_days = product.get("lead_time_days", 14)

        # Calculate reorder point
        rop = calculate_reorder_point(velocity, lead_days)

        # Do we need to reorder?
        if available > rop["reorder_point"] and days_to_stockout > lead_days * 2:
            continue  # enough stock, skip

        # Optimal order quantity: cover horizon + safety stock - what's already coming
        order_qty = max(
            rop["reorder_point"] + int(daily_demand * horizon_days) - available,
            rop["safety_stock"],
        )
        order_qty = max(1, order_qty)  # at least 1

        unit_cost = float(product.get("unit_cost", 0)) or 0
        estimated_cost = order_qty * unit_cost
        total_po_cost += estimated_cost

        # Urgency scoring
        if days_to_stockout <= lead_days:
            urgency = "CRITICAL"  # will stockout before PO can arrive
        elif days_to_stockout <= lead_days * 1.5:
            urgency = "HIGH"
        elif days_to_stockout <= lead_days * 2.5:
            urgency = "MEDIUM"
        else:
            urgency = "LOW"

        # Cash check
        cash_at_order = None
        if available_cash is not None:
            cash_at_order = available_cash - total_po_cost + estimated_cost

        # Pick primary warehouse for delivery
        wh_id = stock_rows[0]["warehouse_id"] if stock_rows else None

        reason_parts = [
            f"Selling ~{velocity['avg_daily_30d']}/day",
            f"({int(days_to_stockout)}d until stockout)",
        ]
        if velocity["trend"] > 0.1:
            reason_parts.append(f"demand trending UP +{int(velocity['trend']*100)}%")
        elif velocity["trend"] < -0.1:
            reason_parts.append(f"demand trending down {int(velocity['trend']*100)}%")
        if product.get("abc_rank") == "A":
            reason_parts.append("A-rank (top revenue)")

        rec = {
            "product_id": product["id"],
            "supplier_name": product.get("supplier_name", "Unknown"),
            "warehouse_id": wh_id,
            "recommended_qty": order_qty,
            "estimated_cost": estimated_cost,
            "urgency": urgency,
            "stockout_date": stockout_date.isoformat(),
            "days_until_stockout": int(days_to_stockout),
            "cash_available_at_order": cash_at_order,
            "reason": ". ".join(reason_parts),
            "status": "PENDING",
        }
        recommendations.append(rec)

        # Save to DB
        db.save_reorder_recommendation(rec)

    # Sort: CRITICAL > HIGH > MEDIUM > LOW, then by days_until_stockout
    urgency_order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    recommendations.sort(key=lambda r: (
        urgency_order.get(r["urgency"], 4),
        r["days_until_stockout"],
    ))

    return recommendations


def run_full_forecast(db: InventoryDB) -> dict:
    """
    Run complete forecast cycle:
      1. Update ABC rankings
      2. Forecast demand for all products
      3. Save forecasts to DB
      4. Generate reorder recommendations

    Returns summary.
    """
    # ABC ranking
    abc = compute_abc_ranking(db)

    # Per-product forecasts
    products = db.list_products(active_only=True)
    forecast_count = 0
    for product in products:
        history = db.get_sales_history(product["id"], days=365)
        if not history:
            continue

        forecast = forecast_demand(history, horizon_days=30)
        # Save daily forecasts for next 30 days
        for d in range(30):
            forecast_date = date.today() + timedelta(days=d)
            db.save_forecast(
                product_id=product["id"],
                forecast_date=forecast_date,
                method=forecast["method"],
                predicted=forecast["daily_forecast"],
                low=forecast.get("confidence_low"),
                high=forecast.get("confidence_high"),
            )
        forecast_count += 1

    # Reorder recommendations
    recommendations = generate_reorder_recommendations(db)

    total_cost = sum(r["estimated_cost"] for r in recommendations)
    critical = sum(1 for r in recommendations if r["urgency"] == "CRITICAL")
    high = sum(1 for r in recommendations if r["urgency"] == "HIGH")

    return {
        "products_analyzed": len(products),
        "products_forecasted": forecast_count,
        "abc_breakdown": {
            "A": sum(1 for a in abc if a["abc_rank"] == "A"),
            "B": sum(1 for a in abc if a["abc_rank"] == "B"),
            "C": sum(1 for a in abc if a["abc_rank"] == "C"),
        },
        "reorder_recommendations": len(recommendations),
        "critical_reorders": critical,
        "high_reorders": high,
        "total_estimated_po_cost": round(total_cost, 2),
        "recommendations": recommendations,
    }
