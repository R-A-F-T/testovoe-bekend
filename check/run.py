"""Запускает поставщика и сервис на чистой базе и гоняет сценарии.

    python check/run.py               страховочная сетка
    python check/run.py --task 2.1    сетка и сценарии задания 2.1
"""
import argparse
import importlib
import sys
import tempfile
import traceback
import uuid
from pathlib import Path

import httpx
import psycopg
from psycopg import sql

import common
from common import ROOT, SHOP, VENDOR, Service

DATA = ROOT / "check" / "data"
TASKS = {
    "1.1": {},
    "1.2": {"shop": DATA / "shop_three_games.json", "catalog": DATA / "catalog_three_games.json"},
    "2.1": {},
    "2.2": {},
    "3.1": {},
    "3.2": {},
    "3.3": {},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", choices=sorted(TASKS), help="номер задания; без него идёт только страховочная сетка")
    ap.add_argument("--start", default=f"{sys.executable} -m uvicorn main:app --port {{port}} --log-level warning",
                    help="команда запуска сервиса; вместо {port} подставится порт")
    ap.add_argument("--cwd", default=str(ROOT / "shop"), help="папка, из которой её запускать")
    ap.add_argument("--db", default="postgresql://postgres:postgres@127.0.0.1:5432/shop")
    ap.add_argument("--only", default="", help="запустить сценарии, где в названии есть этот текст")
    args = ap.parse_args()
    task = TASKS.get(args.task, {})

    importlib.import_module("base")
    net = len(common.SCENARIOS)
    module = importlib.import_module("task_" + args.task.replace(".", "_")) if args.task else None

    name = "check_" + uuid.uuid4().hex[:8]
    with psycopg.connect(args.db, autocommit=True) as c:
        c.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    db = psycopg.conninfo.make_conninfo(args.db, dbname=name)
    if hasattr(module, "prepare"):
        module.prepare(db)  # база прежней версии с данными
    logs = Path(tempfile.mkdtemp(prefix="check-"))
    env = {
        "DATABASE_URL": db, "VENDOR_URL": VENDOR, "SHOP_URL": SHOP,
        "SHOP_FILE": str(task.get("shop", ROOT / "shop.json")),
        "CATALOG_FILE": str(task.get("catalog", ROOT / "vendor" / "catalog.json")),
        "SUPPLIER_KEY": "test-key", "SUPPLIER_WEBHOOK_SECRET": "supplier-secret", "PAY_WEBHOOK_SECRET": "pay-secret",
        "SUPPLIER_B_URL": VENDOR + "/b", "SUPPLIER_B_TOKEN": "b-token",
        "TEST_MODE": "1",
    }
    vendor = Service([sys.executable, "-m", "uvicorn", "app:app", "--port", "9000", "--log-level", "warning"],
                     ROOT / "vendor", env, f"{VENDOR}/openapi.json", open(logs / "vendor.log", "w"))
    common.service = Service(args.start, args.cwd, env, f"{SHOP}/games", open(logs / "service.log", "w"))
    failed = total = 0
    shown = None
    try:
        vendor.start()
        common.service.start()
        for n, (title, fn) in enumerate(common.SCENARIOS):
            if args.only.lower() not in title.lower():
                continue
            group = "Страховочная сетка" if n < net else f"Задание {args.task}"
            if group != shown:
                print(("\n" if shown else "") + group)
                shown = group
            total += 1
            common.state(funds=True, check_down=False, refund_failures=0)
            common.supplier_b(reset=True)
            try:
                fn()
                print(f"  ок    {title}", flush=True)
            except Exception as e:
                failed += 1
                if isinstance(e, AssertionError):
                    text = e
                elif isinstance(e, KeyError):
                    text = f"в ответе сервиса нет поля {e}"
                elif isinstance(e, httpx.HTTPStatusError):
                    text = f"{e.request.method} {e.request.url} ответил {e.response.status_code}"
                else:
                    text = traceback.format_exc(limit=-2)
                print(f"  НЕТ   {title}\n        {text}", flush=True)
    finally:
        common.service.kill()
        vendor.kill()
    print(f"\nПрошло {total - failed} из {total}. Логи: {logs}, база: {name}")
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
