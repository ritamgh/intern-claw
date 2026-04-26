import asyncio
import logging
import signal

from claw.db import ensure_database_schema
from claw.logging import configure_logging
from claw.notify.telegram_app import build_application
from claw.scheduler.jobs import build_scheduler
from claw.tracing import configure_langsmith, traceable

logger = logging.getLogger(__name__)


@traceable(run_type="chain", name="app.run")
async def _run():
    app = build_application()
    scheduler = build_scheduler(app)

    logger.info("Starting InternClaw bot…")

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    async with app:
        await app.start()
        await app.updater.start_polling(drop_pending_updates=True)
        scheduler.start()
        logger.info(
            "Scheduler started (digest=%s %s, followup=4h)",
            __import__("claw.config", fromlist=["settings"]).settings.digest_time,
            __import__("claw.config", fromlist=["settings"]).settings.timezone,
        )
        await stop_event.wait()
        scheduler.shutdown(wait=False)
        await app.updater.stop()
        await app.stop()


def main():
    configure_logging()
    configure_langsmith()
    ensure_database_schema()
    asyncio.run(_run())


if __name__ == "__main__":
    main()
