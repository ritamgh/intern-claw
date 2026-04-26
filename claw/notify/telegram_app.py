import logging
import time
from collections.abc import Awaitable, Callable

from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler
from telegram.ext import ContextTypes

from claw.config import settings
from claw.notify.callbacks import dispatch_callback
from claw.notify.handlers import (
    apply_command,
    digest_command,
    edit_command,
    followups_command,
    help_command,
    ingest_command,
    ingest_html_command,
    job_command,
    list_command,
    note_command,
    pack_command,
    profile_command,
    restore_command,
    scrapers_command,
    snoozed_command,
    start,
    status_command,
    top_command,
    unsnooze_command,
)
from claw.tracing import traceable

logger = logging.getLogger(__name__)

HandlerCallback = Callable[[Update, ContextTypes.DEFAULT_TYPE], Awaitable[None]]


def _update_context(update: Update) -> dict:
    user = update.effective_user
    chat = update.effective_chat
    message = update.effective_message
    return {
        "user_id": user.id if user else None,
        "chat_id": chat.id if chat else None,
        "message_id": message.message_id if message else None,
    }


def _trace_update_inputs(inputs: dict[str, object]) -> dict[str, object]:
    update = inputs.get("update")
    context = inputs.get("context")
    args = getattr(context, "args", None) or []
    if isinstance(update, Update):
        return {**_update_context(update), "args_count": len(args)}
    return {"args_count": len(args)}


def _trace_empty_output(_output: object) -> dict:
    return {}


def _logged_command(name: str, callback: HandlerCallback) -> HandlerCallback:
    @traceable(
        run_type="chain",
        name=f"telegram.command.{name}",
        process_inputs=_trace_update_inputs,
        process_outputs=_trace_empty_output,
    )
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        started = time.perf_counter()
        args = context.args or []
        logger.info("telegram_command_start command=/%s args=%d %s", name, len(args), _update_context(update))
        try:
            await callback(update, context)
        except Exception:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.exception("telegram_command_failed command=/%s elapsed_ms=%d", name, elapsed_ms)
            raise
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info("telegram_command_done command=/%s elapsed_ms=%d", name, elapsed_ms)

    return wrapped


def _logged_callback(callback: HandlerCallback) -> HandlerCallback:
    @traceable(
        run_type="chain",
        name="telegram.callback",
        process_inputs=_trace_update_inputs,
        process_outputs=_trace_empty_output,
    )
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        started = time.perf_counter()
        query = update.callback_query
        data = query.data if query and query.data else ""
        action = data.split(":", maxsplit=1)[0] if ":" in data else "pending_action"
        logger.info(
            "telegram_callback_start action=%s data_len=%d %s",
            action,
            len(data),
            _update_context(update),
        )
        try:
            await callback(update, context)
        except Exception:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            logger.exception("telegram_callback_failed action=%s elapsed_ms=%d", action, elapsed_ms)
            raise
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.info("telegram_callback_done action=%s elapsed_ms=%d", action, elapsed_ms)

    return wrapped


async def _log_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    if error is None:
        logger.error("telegram_update_error update=%r error=None", update)
        return
    logger.error(
        "telegram_update_error update=%r",
        update,
        exc_info=(type(error), error, error.__traceback__),
    )


def build_application() -> Application:
    app = Application.builder().token(settings.telegram_token).build()

    app.add_handler(CommandHandler("start", _logged_command("start", start)))
    app.add_handler(CommandHandler("help", _logged_command("help", help_command)))
    app.add_handler(CommandHandler("ingest", _logged_command("ingest", ingest_command)))
    app.add_handler(CommandHandler("top", _logged_command("top", top_command)))
    app.add_handler(CommandHandler("list", _logged_command("list", list_command)))
    app.add_handler(CommandHandler("job", _logged_command("job", job_command)))
    app.add_handler(CommandHandler("profile", _logged_command("profile", profile_command)))
    app.add_handler(CommandHandler("restore", _logged_command("restore", restore_command)))
    app.add_handler(CommandHandler("pack", _logged_command("pack", pack_command)))
    app.add_handler(CommandHandler("apply", _logged_command("apply", apply_command)))
    app.add_handler(CommandHandler("note", _logged_command("note", note_command)))
    app.add_handler(CommandHandler("edit", _logged_command("edit", edit_command)))
    app.add_handler(CommandHandler("digest", _logged_command("digest", digest_command)))
    app.add_handler(CommandHandler("followups", _logged_command("followups", followups_command)))
    app.add_handler(CommandHandler("snoozed", _logged_command("snoozed", snoozed_command)))
    app.add_handler(CommandHandler("unsnooze", _logged_command("unsnooze", unsnooze_command)))
    app.add_handler(CommandHandler("status", _logged_command("status", status_command)))
    app.add_handler(CommandHandler("ingest_html", _logged_command("ingest_html", ingest_html_command)))
    app.add_handler(CommandHandler("scrapers", _logged_command("scrapers", scrapers_command)))
    app.add_handler(CallbackQueryHandler(_logged_callback(dispatch_callback)))
    app.add_error_handler(_log_error)

    return app
