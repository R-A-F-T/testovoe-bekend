import hashlib
import hmac
import os


def money(x):
    return "%.2f" % x


def check_sign(raw, sign, secret_name):
    secret = os.getenv(secret_name, "")
    if not secret or not isinstance(sign, str):
        return False
    good = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sign, good)
