"""
Unit tests for cli-anything-inventory core modules.
Pure logic tests — no Supabase dependency needed.
Tests that require Supabase are in test_integration.py.
"""

import math
from datetime import date, timedelta
from unittest.mock import MagicMock
import pytest

from cli_anything.inventory.core.forecasting import (
    compute_sales_velocity,
    calculate_reorder_point,
    forecast_demand,
)


# ======================================================================
# Sales Velocity Tests
# ======================================================================

class TestSalesVelocity:
    def test_empty_history(self):
        result = compute_sales_velocity([])
        assert result["avg_daily_30d"] == 0
        assert result["total_units"] == 0

    def test_steady_sales(self):
        """10 units/day for 60 days."""
        today = date.today()
        history = [
            {"sale_date": (today - timedelta(days=i)).isoformat(),
             "quantity_sold": 10, "revenue": 100.0}
            for i in range(60)
        ]
        result = compute_sales_velocity(history)
        assert 9.5 <= result["avg_daily_30d"] <= 10.5
        assert 9.5 <= result["avg_daily_90d"] <= 10.5
        assert result["total_units"] == 600
        assert result["variability"] < 0.5  # stable demand

    def test_trending_up(self):
        """5 units/day for first 30 days, 15 units/day for last 30 days."""
        today = date.today()
        history = []
        for i in range(60):
            d = today - timedelta(days=59 - i)
            qty = 5 if i < 30 else 15
            history.append({
                "sale_date": d.isoformat(),
                "quantity_sold": qty, "revenue": qty * 10.0,
            })
        result = compute_sales_velocity(history)
        assert result["avg_daily_30d"] > result["avg_daily_90d"]
        assert result["trend"] > 0  # upward trend

    def test_lumpy_demand(self):
        """Sporadic sales — some days 0, some days 50."""
        today = date.today()
        history = []
        for i in range(90):
            d = today - timedelta(days=i)
            qty = 50 if i % 10 == 0 else 0
            if qty > 0:
                history.append({
                    "sale_date": d.isoformat(),
                    "quantity_sold": qty, "revenue": qty * 10.0,
                })
        result = compute_sales_velocity(history)
        assert result["variability"] > 1.0  # high variability


# ======================================================================
# Reorder Point Tests
# ======================================================================

class TestReorderPoint:
    def test_basic_rop(self):
        """Simple case: 10 units/day, 14 day lead time."""
        velocity = {
            "avg_daily_30d": 10, "avg_daily_90d": 10, "avg_daily_all": 10,
            "trend": 0, "variability": 0.3, "total_units": 3000,
            "total_revenue": 30000, "active_days": 300,
        }
        result = calculate_reorder_point(velocity, lead_time_days=14)
        assert result["reorder_point"] > 140  # at least lead time demand
        assert result["safety_stock"] > 0
        assert result["daily_usage"] == 10

    def test_high_variability_needs_more_safety(self):
        """Lumpy demand needs more safety stock."""
        stable = {
            "avg_daily_30d": 10, "avg_daily_90d": 10, "avg_daily_all": 10,
            "trend": 0, "variability": 0.2, "total_units": 3000,
            "total_revenue": 30000, "active_days": 300,
        }
        lumpy = {**stable, "variability": 1.5}

        rop_stable = calculate_reorder_point(stable, lead_time_days=14)
        rop_lumpy = calculate_reorder_point(lumpy, lead_time_days=14)

        assert rop_lumpy["safety_stock"] > rop_stable["safety_stock"]
        assert rop_lumpy["reorder_point"] > rop_stable["reorder_point"]

    def test_zero_demand(self):
        velocity = {
            "avg_daily_30d": 0, "avg_daily_90d": 0, "avg_daily_all": 0,
            "trend": 0, "variability": 0, "total_units": 0,
            "total_revenue": 0, "active_days": 30,
        }
        result = calculate_reorder_point(velocity, lead_time_days=14)
        assert result["reorder_point"] == 0
        assert result["safety_stock"] == 0


# ======================================================================
# Forecast Tests
# ======================================================================

class TestForecast:
    def _make_history(self, daily_qty: int, days: int = 90) -> list[dict]:
        today = date.today()
        return [
            {"sale_date": (today - timedelta(days=i)).isoformat(),
             "quantity_sold": daily_qty, "revenue": daily_qty * 10.0}
            for i in range(days)
        ]

    def test_steady_forecast(self):
        """Steady 10/day should forecast ~10/day."""
        history = self._make_history(10, 90)
        result = forecast_demand(history, horizon_days=30)
        assert 7 <= result["daily_forecast"] <= 13
        assert 210 <= result["total_forecast"] <= 390

    def test_short_history_uses_simple(self):
        """< 14 days of history should use simple average."""
        history = self._make_history(10, 10)
        result = forecast_demand(history, horizon_days=30)
        assert result["method"] == "simple_avg"

    def test_confidence_interval(self):
        """CI should exist and low < forecast < high."""
        history = self._make_history(10, 90)
        result = forecast_demand(history, horizon_days=30)
        assert result["confidence_low"] <= result["total_forecast"]
        assert result["confidence_high"] >= result["total_forecast"]

    def test_zero_demand(self):
        result = forecast_demand([], horizon_days=30)
        assert result["daily_forecast"] == 0
        assert result["total_forecast"] == 0

    def test_forced_weighted_avg(self):
        history = self._make_history(10, 90)
        result = forecast_demand(history, horizon_days=30, method="weighted_avg")
        assert result["method"] == "weighted_avg"

    def test_forced_ets(self):
        history = self._make_history(10, 90)
        result = forecast_demand(history, horizon_days=30, method="ets")
        assert result["method"] == "ets"


# ======================================================================
# Product / Stock / CLI tests are in test_integration.py
# (they require supabase client importable)
# ======================================================================
