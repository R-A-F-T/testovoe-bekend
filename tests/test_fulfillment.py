import time

import httpx
import psycopg

from support import create_user, order_body, pay_webhook, supplier_webhook


def wait_for(check, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("не дождались")


def test_обычный_закуп_одной_штуки(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    fields = {"player_id": "71234567"}
    o = api.post("/orders", json=order_body(u, fields=fields)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert len(vendor.orders) == 1
    supplier = next(iter(vendor.orders.values()))
    assert (supplier["client_ref"], supplier["sku"], supplier["fields"], supplier["status"]) == (
        o["id"], "SA100", fields, "COMPLETED")
    assert set(vendor.order_keys) == {f"{o['id']}:0"}
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1


def test_обычный_закуп_двух_штук(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    fields = {"player_id": "71234568"}
    o = api.post("/orders", json=order_body(u, qty=2, fields=fields)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 2)
    assert len(vendor.orders) == 2
    for supplier in vendor.orders.values():
        assert (supplier["client_ref"], supplier["sku"], supplier["fields"], supplier["status"]) == (
            o["id"], "SA100", fields, "COMPLETED")
    assert set(vendor.order_keys) == {f"{o['id']}:0", f"{o['id']}:1"}
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 2
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 2


def test_обычный_закуп_гостя(api, vendor):
    fields = {"player_id": "71234569"}
    o = api.post("/orders", json=order_body(None, fields=fields)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert len(vendor.orders) == 1
    assert set(vendor.order_keys) == {f"{o['id']}:0"}
    assert vendor.refunds == []


def test_каждая_штука_хранится_отдельной_строкой(api, vendor, database_url):
    o = api.post("/orders", json=order_body(create_user(api), qty=3)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    with psycopg.connect(database_url) as con:
        rows = con.execute(
            "select unit_index, status, supplier_order_id from order_units where order_id = %s order by unit_index",
            (o["id"],)).fetchall()
    assert len(rows) == 3
    assert [row[0] for row in rows] == [0, 1, 2]
    assert all(row[1] == "completed" and row[2] for row in rows)


def test_временные_отказы_повторяются_без_отмены(api, vendor):
    vendor.answers = ["error_not_created", "rate_limit", "error_created"]
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed", seconds=10)
    assert len(vendor.orders) == 1
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1


def test_вебхук_поставщика_завершает_штуку_и_не_откатывает_терминальный_статус(
        api, main_module, vendor, database_url):
    main_module.stop_workers()
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("update order_units set status = 'pending', supplier_order_id = 'supplier-1' "
                    "where order_id = %s", (o["id"],))
    assert supplier_webhook(api, "supplier-1", o["id"], "COMPLETED", event_id="ev-1").status_code == 200
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1
    assert supplier_webhook(api, "supplier-1", o["id"], "COMPLETED", event_id="ev-1").status_code == 200
    assert supplier_webhook(api, "supplier-1", o["id"], "PROCESSING", event_id="ev-2").status_code == 200
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1
    assert vendor.orders == {}


def test_ранний_вебхук_поставщика_применяется_после_ответа_на_запрос(
        api, main_module, vendor, database_url):
    main_module.stop_workers()
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    assert supplier_webhook(api, "supplier-early", o["id"], "COMPLETED", event_id="ev-early").status_code == 200
    assert api.get(f"/orders/{o['id']}").json()["status"] == "processing"
    with main_module.repository(main_module.DB) as tx:
        unit = tx.claim_due_unit("test-worker", 30)
        assert unit is not None
        assert tx.mark_unit_submitting(unit[0], "test-worker") == 1
        assert tx.record_unit_submitted(unit[0], "test-worker", "supplier-early")
        main_module.apply_supplier_events(tx, "supplier-early")
        main_module.close_order_if_ready(tx, o["id"])
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert vendor.orders == {}


def test_поздний_вебхук_не_меняет_уже_закрытую_штуку(
        api, main_module, database_url):
    main_module.stop_workers()
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("update order_units set status = 'failed', supplier_order_id = 'supplier-2' "
                    "where order_id = %s", (o["id"],))
    with main_module.repository(main_module.DB) as tx:
        main_module.close_order_if_ready(tx, o["id"])
    assert api.get(f"/orders/{o['id']}").json()["status"] == "cancelled"
    assert supplier_webhook(api, "supplier-2", o["id"], "COMPLETED", event_id="ev-late").status_code == 200
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("cancelled", 0)
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 0


def test_лимит_запросов_ждёт_retry_after(api, vendor, monkeypatch):
    delays = []
    real_delay = __import__("main").retry_delay

    def capture(attempts, retry_after=0.0):
        delays.append((attempts, retry_after))
        return 0.01

    monkeypatch.setattr(__import__("main"), "retry_delay", capture)
    vendor.answers = ["rate_limit", "error_not_created", "error_not_created", "error_not_created"]
    o = api.post("/orders", json=order_body(create_user(api))).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    assert delays[0][1] == 1.0
    assert real_delay(1) < real_delay(2) < real_delay(3) < real_delay(4)
    assert real_delay(10) == 8.0


def test_штука_с_повторным_использованием_ключа_закрывается_ошибкой(
        api, main_module, vendor, database_url):
    main_module.stop_workers()
    o = api.post("/orders", json=order_body(create_user(api))).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    response = httpx.Response(409, json={"detail": {"code": "KEY_REUSED"}})
    assert not main_module.is_permanent_submit_failure(response)
    response = httpx.Response(409, json={"detail": {"code": "PRICE_UNAVAILABLE"}})
    assert not main_module.is_permanent_submit_failure(response)
    response = httpx.Response(503, json={"detail": {"code": "KEY_REUSED"}})
    assert main_module.is_permanent_submit_failure(response)
    with main_module.repository(main_module.DB) as tx:
        unit = tx.claim_due_unit("test-worker", 30)
        assert unit[3] == "new"
        assert tx.mark_unit_submitting(unit[0], "test-worker") == 1
        assert tx.finish_unit_with_lease(unit[0], "test-worker", "failed", "409 KEY_REUSED")
        main_module.close_order_if_ready(tx, o["id"])
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("cancelled", 0)
    assert vendor.orders == {}


def test_просроченная_аренда_штуки_забирается_другим_воркером(api, main_module, database_url):
    main_module.stop_workers()
    o = api.post("/orders", json=order_body(create_user(api))).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    with main_module.repository(main_module.DB) as tx:
        claimed = tx.claim_due_unit("dead-worker", 30)
        assert claimed is not None
        assert tx.claim_due_unit("other-worker", 30) is None
        tx.con.execute("update order_units set lease_until = now() - interval '1 second' where id = %s",
                       (claimed[0],))
        reclaimed = tx.claim_due_unit("other-worker", 30)
        assert reclaimed is not None and reclaimed[0] == claimed[0]
        tx.con.execute("update order_units set lease_until = now() - interval '1 second' where id = %s",
                       (claimed[0],))
        second = tx.claim_due_unit("third-worker", 30)
        assert second is not None and second[0] == claimed[0]
        tx.schedule_unit(claimed[0], "third-worker", "failed", 0, "done")
        main_module.close_order_if_ready(tx, o["id"])
    assert api.get(f"/orders/{o['id']}").json()["status"] == "cancelled"


def test_оплаченный_заказ_из_старой_версии_дозакупается_после_миграции(
        api, main_module, vendor, database_url):
    main_module.stop_workers()
    u = create_user(api)
    o = api.post("/orders", json=order_body(u, qty=2)).json()
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("update orders set status = 'processing', payment_id = 'legacy-payment' where id = %s",
                    (o["id"],))
        con.execute("delete from order_units where order_id = %s", (o["id"],))
        con.execute("delete from schema_migrations where version = 9")
    main_module.apply_migrations(main_module.DB, {"settings": main_module.SETTINGS})
    with psycopg.connect(database_url) as con:
        rows = con.execute(
            "select unit_index, status from order_units where order_id = %s order by unit_index",
            (o["id"],)).fetchall()
        assert rows == [(0, "new"), (1, "new")]
        assert con.execute("select count(*) from schema_migrations where version = 9").fetchone() == (1,)
    main_module.apply_migrations(main_module.DB, {"settings": main_module.SETTINGS})
    with psycopg.connect(database_url) as con:
        assert con.execute("select count(*) from order_units where order_id = %s", (o["id"],)).fetchone() == (2,)
    main_module.startup()
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed", seconds=10)
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 2)
    assert len(vendor.orders) == 2
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 2
