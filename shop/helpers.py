import hashlib
import hmac
import os


def money(x):
    return "%.2f" % x


def check_sign(raw, sign, secret_name):
    secret = os.getenv(secret_name, "")
    good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return sign == good
