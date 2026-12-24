-- База прежней версии сервиса: бонусы лежат одним числом в users.balance.
create table users (
    id text primary key, referrer_id text, clan_inviter_id text, balance int not null default 0);
insert into users (id, balance) values ('old-user', 70), ('old-empty', 0);
