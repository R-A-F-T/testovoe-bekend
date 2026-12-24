def init(cur):
    cur.execute("""create table if not exists clock (
        id int primary key,
        offset_seconds bigint not null default 0)""")
    cur.execute("insert into clock (id, offset_seconds) values (1, 0) on conflict (id) do nothing")


def now(cur):
    cur.execute("select now() + (offset_seconds * interval '1 second') from clock where id = 1")
    return cur.fetchone()[0]


def advance(cur, seconds):
    cur.execute("update clock set offset_seconds = offset_seconds + %s where id = 1", (seconds,))
