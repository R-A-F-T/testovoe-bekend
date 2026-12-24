from db import Database
from errors import ApiError
from repository import Repository


class BonusService:

    def __init__(self, db):
        self.db = db

    def summary(self, user_id):
        with self.db.connection() as con:
            repo = Repository(con)
            if not repo.user_exists(user_id):
                raise ApiError(404, "not_found")
            now = repo.now()
            available = repo.available_bonus(user_id, now)
            burning = [{"amount": int(amount), "expires_at": expires_at.isoformat().replace("+00:00", "Z")}
                       for expires_at, amount in repo.burning_bonuses(user_id, now)]
            pending = repo.pending_bonuses(user_id)
            return available, pending, burning

    def check_available(self, repo, user_id, amount):
        if amount <= 0:
            return
        now = repo.now()
        if repo.available_bonus(user_id, now) < amount:
            raise ApiError(422, "not_enough_bonuses")

    def spend(self, repo, user_id, amount, order_id, reason="order_payment"):
        if amount <= 0:
            return
        repo.lock_user(user_id)
        now = repo.now()
        if repo.available_bonus(user_id, now) < amount:
            raise ApiError(422, "not_enough_bonuses")
        remaining = amount
        for lot_id, lot_remaining, expires_at in repo.spendable_lots(user_id, now):
            if remaining == 0:
                break
            take = min(remaining, lot_remaining)
            repo.consume_lot(lot_id, take)
            repo.insert_order_bonus_spend(order_id, lot_id, take, expires_at)
            repo.insert_bonus_ledger(user_id, -take, reason, order_id, lot_id, expires_at, now)
            remaining -= take

    def credit(self, repo, user_id, amount, reason, order_id=None, expires_at=None):
        if amount <= 0:
            return None
        now = repo.now()
        lot_id = repo.insert_bonus_lot(user_id, amount, expires_at, reason, order_id, now)
        repo.insert_bonus_ledger(user_id, amount, reason, order_id, lot_id, expires_at, now)
        return lot_id

    def restore_order_bonuses(self, repo, order_id, user_id, amount):
        if amount <= 0 or not user_id:
            return
        repo.lock_user(user_id)
        spends = repo.order_bonus_spends(order_id)
        restored = 0
        for lot_id, spend_amount, expires_at in spends:
            self.credit(repo, user_id, spend_amount, "order_cancel", order_id, expires_at)
            restored += spend_amount
        if restored < amount:
            self.credit(repo, user_id, amount - restored, "order_cancel", order_id)

    def credit_order_split(self, repo, order, delivered):
        user_id, qty, _, _, _, _, _, clan, cashback, referral, *_ = order
        if delivered <= 0 or not user_id:
            return
        user = repo.get_user_relations(user_id)
        if not user:
            return
        if user[2] and clan:
            self.credit(repo, user[2], clan * delivered // qty, "clan")
        if cashback:
            self.credit(repo, user[0], cashback * delivered // qty, "cashback")
        if user[1] and referral:
            self.credit(repo, user[1], referral * delivered // qty, "referral")

    def grant(self, user_id, amount, expires_at=None):
        if amount <= 0:
            return
        with self.db.connection() as con:
            self.credit(Repository(con), user_id, amount, "test", None, expires_at)
