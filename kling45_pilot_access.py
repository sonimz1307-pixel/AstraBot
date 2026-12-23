"""Single-account eligibility for Kling 4.5, independent of activation flags."""
import os
import re


def _telegram_id(value):
    text = str(value).strip()
    if not re.fullmatch(r'[1-9][0-9]{0,15}', text):
        return None
    return int(text)


def kling45_pilot_account_id():
    return _telegram_id(os.getenv('KLING45_PILOT_TELEGRAM_ID', ''))


def kling45_pilot_allowed(telegram_user_id):
    owner = kling45_pilot_account_id()
    return owner is not None and _telegram_id(telegram_user_id) == owner
