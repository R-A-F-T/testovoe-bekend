import hashlib
import hmac
import os


def money(x):
    return "%.2f" % x


def check_sign(raw, sign, secret_name):
    secret = os.getenv(secret_name, "")
    good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return sign == good


def get_cashback(game, pack):
    if pack == "sa-500":
        return 10
    if pack == "nl-10":
        return 0
    if game == "nova-legends":
        return 50
    return 1


def get_referral(game, pack):
    if pack == "sa-500" or pack == "nl-10":
        return 0
    if game == "nova-legends":
        return 50
    return 1


def get_clan(game, pack):
    return 5
