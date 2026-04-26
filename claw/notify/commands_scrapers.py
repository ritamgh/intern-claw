from sqlalchemy import select
from telegram import Update
from telegram.ext import ContextTypes

from claw.models import UserProfile
from claw.notify import _compat
from claw.notify.formatting import _escape


async def scrapers_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if user is None or user.id != _compat.settings().telegram_allowed_user_id:
        return
    message = update.message or update.effective_message
    if message is None:
        return

    args = context.args or []

    if args and args[0] == "run":
        from claw.scheduler.jobs import _platform_ingest_job

        msg = await message.reply_text("⏳ Running scrapers…")
        try:
            result = await _platform_ingest_job(context.application)
            if result.status == "skipped":
                reason = (
                    "scraper ingest is disabled"
                    if result.reason == "disabled"
                    else "no profile exists; run /start first"
                )
                await msg.edit_text(f"⚠️ Scraper run skipped: {reason}.")
                return
            await msg.edit_text(
                "✅ Scraper run complete: "
                f"{result.total_new} new jobs, {result.total_scanned} scanned. "
                "Use /top to see results."
            )
        except Exception as exc:
            await msg.edit_text(f"❌ Scrape failed: {exc}")
        return

    if args and args[0] == "set":
        from claw.ingest.scrapers.base import ScraperConfig

        rest = " ".join(args[1:])
        if "=" not in rest:
            await message.reply_text("Usage: /scrapers set key=value")
            return
        key, _, value = rest.partition("=")
        key = key.strip()
        value = value.strip()

        bool_keys = {name for name in ScraperConfig.__dataclass_fields__ if name.endswith("_enabled")}

        coerced: object
        if key in bool_keys:
            if value.lower() not in ("true", "false", "1", "0"):
                await message.reply_text(f"❌ {key} must be true/false/1/0")
                return
            coerced = value.lower() in ("true", "1")
        elif key in {"results_per_site", "yc_batch_size", "jobspy_hours_old", "jobspy_max_pages"}:
            try:
                coerced = int(value)
            except ValueError:
                await message.reply_text(f"❌ {key} must be an integer")
                return
        elif key == "score_threshold":
            try:
                coerced = float(value)
            except ValueError:
                await message.reply_text("❌ score_threshold must be a number")
                return
        else:
            coerced = value

        try:
            await _compat.update_scraper_config()({key: coerced})
            await message.reply_text(f"✅ Set {key} = {coerced!r}")
        except ValueError as exc:
            await message.reply_text(f"❌ {exc}")
        return

    async with _compat.get_session()() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await message.reply_text("No profile found. Run /start first.")
        return

    from claw.ingest.scrapers.base import ScraperConfig

    cfg = ScraperConfig.merged_for_profile(profile).to_dict()

    settings = _compat.settings()
    bool_emoji = {True: "✅", False: "❌"}
    results_per_site = cfg.get("results_per_site", 20)
    yc_batch_size = cfg.get("yc_batch_size", settings.yc_batch_size)
    jobspy_hours_old = cfg.get("jobspy_hours_old", settings.platform_jobspy_hours_old)
    jobspy_max_pages = cfg.get("jobspy_max_pages", settings.platform_jobspy_max_pages)
    score_threshold = cfg.get("score_threshold", 40)
    score_threshold_display = str(float(score_threshold))
    lines = [
        "*Scraper Config*",
        "",
        f"Query: {_escape(cfg.get('query', '') or '—')}",
        f"Location: {_escape(cfg.get('location', '') or '—')}",
        f"Results/site: {_escape(results_per_site)}",
        f"YC batch size: {_escape(yc_batch_size)}",
        f"JobSpy freshness: {_escape(jobspy_hours_old)}h",
        f"JobSpy max pages: {_escape(jobspy_max_pages)}",
        f"Score threshold: {_escape(score_threshold_display)}",
        "",
        f"YC:        {bool_emoji.get(cfg.get('yc_enabled', True), '?')}",
        f"LinkedIn:  {bool_emoji.get(cfg.get('linkedin_enabled', True), '?')}",
        f"Indeed:    {bool_emoji.get(cfg.get('indeed_enabled', True), '?')}",
        f"Glassdoor: {bool_emoji.get(cfg.get('glassdoor_enabled', True), '?')}",
        f"Naukri:    {bool_emoji.get(cfg.get('naukri_enabled', True), '?')}",
        "",
        _escape("/scrapers set key=value to change · /scrapers run to trigger now"),
    ]

    await message.reply_text("\n".join(lines), parse_mode="MarkdownV2")
