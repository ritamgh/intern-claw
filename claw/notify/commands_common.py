from telegram import Update

from claw.notify import _compat


def _auth(update: Update) -> bool:
    user = update.effective_user
    return user is not None and user.id == _compat.settings().telegram_allowed_user_id
