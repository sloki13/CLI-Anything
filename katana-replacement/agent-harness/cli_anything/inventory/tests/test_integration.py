"""
Integration tests for cli-anything-inventory.
Requires supabase client to be importable (pip install supabase).
Uses mocked DB — does not need a live Supabase instance.

Run: pytest cli_anything/inventory/tests/test_integration.py -v
"""

import pytest
from unittest.mock import MagicMock

try:
    from cli_anything.inventory.utils.supabase_client import InventoryDB
    HAS_SUPABASE = True
except Exception:
    HAS_SUPABASE = False

pytestmark = pytest.mark.skipif(
    not HAS_SUPABASE, reason="supabase client not available"
)


class TestProductOperations:
    def _mock_db(self):
        db = MagicMock(spec=[
            "get_product_by_sku", "list_products", "insert", "update",
            "get_inventory_overview", "list_all", "get_stock",
        ])
        return db

    def test_list_products(self):
        from cli_anything.inventory.core.products import list_products
        db = self._mock_db()
        db.list_products.return_value = [
            {"sku": "A", "name": "Widget A", "active": True},
            {"sku": "B", "name": "Widget B", "active": True},
        ]
        result = list_products(db, active_only=True)
        assert len(result) == 2
        db.list_products.assert_called_once_with(active_only=True)

    def test_get_product(self):
        from cli_anything.inventory.core.products import get_product
        db = self._mock_db()
        db.get_product_by_sku.return_value = {"id": "1", "sku": "A", "name": "Widget"}
        db.get_stock.return_value = [{"quantity_on_hand": 50}]
        result = get_product(db, "A")
        assert result["sku"] == "A"
        assert "stock" in result

    def test_get_product_not_found(self):
        from cli_anything.inventory.core.products import get_product
        db = self._mock_db()
        db.get_product_by_sku.return_value = None
        result = get_product(db, "NONEXISTENT")
        assert result is None

    def test_create_product_duplicate(self):
        from cli_anything.inventory.core.products import create_product
        db = self._mock_db()
        db.get_product_by_sku.return_value = {"sku": "A"}
        with pytest.raises(ValueError, match="already exists"):
            create_product(db, "A", "Widget A")

    def test_update_product_not_found(self):
        from cli_anything.inventory.core.products import update_product
        db = self._mock_db()
        db.get_product_by_sku.return_value = None
        with pytest.raises(ValueError, match="not found"):
            update_product(db, "NONEXISTENT", name="New Name")


class TestStockOperations:
    def _mock_db(self):
        return MagicMock()

    def test_transfer_negative_quantity(self):
        from cli_anything.inventory.core.stock import transfer_stock
        db = self._mock_db()
        with pytest.raises(ValueError, match="positive"):
            transfer_stock(db, "A", "WH1", "WH2", -5)

    def test_transfer_unknown_product(self):
        from cli_anything.inventory.core.stock import transfer_stock
        db = self._mock_db()
        db.get_product_by_sku.return_value = None
        with pytest.raises(ValueError, match="not found"):
            transfer_stock(db, "NONEXISTENT", "WH1", "WH2", 10)


class TestCLI:
    def test_help(self):
        from click.testing import CliRunner
        from cli_anything.inventory.inventory_cli import main
        runner = CliRunner()
        result = runner.invoke(main, ["--help"])
        assert result.exit_code == 0
        assert "inventory" in result.output.lower()

    def test_products_help(self):
        from click.testing import CliRunner
        from cli_anything.inventory.inventory_cli import main
        runner = CliRunner()
        result = runner.invoke(main, ["products", "--help"])
        assert result.exit_code == 0
        assert "list" in result.output

    def test_orders_help(self):
        from click.testing import CliRunner
        from cli_anything.inventory.inventory_cli import main
        runner = CliRunner()
        result = runner.invoke(main, ["orders", "--help"])
        assert result.exit_code == 0
        assert "backorders" in result.output

    def test_forecast_help(self):
        from click.testing import CliRunner
        from cli_anything.inventory.inventory_cli import main
        runner = CliRunner()
        result = runner.invoke(main, ["forecast", "--help"])
        assert result.exit_code == 0
        assert "run" in result.output

    def test_purchase_help(self):
        from click.testing import CliRunner
        from cli_anything.inventory.inventory_cli import main
        runner = CliRunner()
        result = runner.invoke(main, ["purchase", "--help"])
        assert result.exit_code == 0
        assert "receive" in result.output
