import os
import sys
import uuid
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SHOP_DIR = ROOT / "shop"
TESTS_DIR = Path(__file__).resolve().parent
ADMIN_DB = os.getenv("TEST_ADMIN_DB", "postgresql://postgres:postgres@127.0.0.1:5432/postgres")

if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(SHOP_DIR) not in sys.path:
    sys.path.insert(0, str(SHOP_DIR))

from support import FakeHttpx, FakeVendor


@pytest.fixture(scope="session")
def database_url():
    name = f"shop_test_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(ADMIN_DB, autocommit=True) as con:
        con.execute(f'create database "{name}"')
    base = ADMIN_DB.rsplit("/", 1)[0]
    url = f"{base}/{name}"
    os.environ["DATABASE_URL"] = url
    yield url
    with psycopg.connect(ADMIN_DB, autocommit=True) as con:
        con.execute(
            "select pg_terminate_backend(pid) from pg_stat_activity where datname = %s and pid <> pg_backend_pid()",
            (name,),
        )
        con.execute(f'drop database if exists "{name}"')


@pytest.fixture(scope="session")
def main_module(database_url):
    os.environ.setdefault("TEST_MODE", "1")
    os.environ.setdefault("SHOP_FILE", str(ROOT / "shop.json"))
    os.environ.setdefault("VENDOR_URL", "http://127.0.0.1:9000")
    os.environ.setdefault("SUPPLIER_KEY", "test-key")
    os.environ.setdefault("PAY_WEBHOOK_SECRET", "pay-secret")
    os.environ.setdefault("SUPPLIER_WEBHOOK_SECRET", "supplier-secret")
    import main
    return main


@pytest.fixture()
def vendor():
    return FakeVendor()


@pytest.fixture()
def api(database_url, main_module, monkeypatch, vendor):
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("drop table if exists order_bonus_spends, bonus_ledger, bonus_lots, "
                    "order_units, supplier_events, orders, users, promos, clock, "
                    "payments, refunds, schema_migrations cascade")
    monkeypatch.setattr(main_module, "httpx", FakeHttpx(vendor))
    with TestClient(main_module.app, raise_server_exceptions=False) as client:
        yield client
