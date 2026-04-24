from telegram.ext import Application, CallbackQueryHandler, CommandHandler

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


def build_application() -> Application:
    app = Application.builder().token(settings.telegram_token).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("ingest", ingest_command))
    app.add_handler(CommandHandler("top", top_command))
    app.add_handler(CommandHandler("list", list_command))
    app.add_handler(CommandHandler("job", job_command))
    app.add_handler(CommandHandler("profile", profile_command))
    app.add_handler(CommandHandler("restore", restore_command))
    app.add_handler(CommandHandler("pack", pack_command))
    app.add_handler(CommandHandler("apply", apply_command))
    app.add_handler(CommandHandler("note", note_command))
    app.add_handler(CommandHandler("edit", edit_command))
    app.add_handler(CommandHandler("digest", digest_command))
    app.add_handler(CommandHandler("followups", followups_command))
    app.add_handler(CommandHandler("snoozed", snoozed_command))
    app.add_handler(CommandHandler("unsnooze", unsnooze_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("ingest_html", ingest_html_command))
    app.add_handler(CommandHandler("scrapers", scrapers_command))
    app.add_handler(CallbackQueryHandler(dispatch_callback))

    return app
