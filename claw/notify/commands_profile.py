import yaml
from sqlalchemy import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from claw.config import MASTER_RESUME_PATH
from claw.models import ActionType, UserProfile
from claw.notify import _compat
from claw.notify.commands_common import _auth
from claw.notify.formatting import HELP_TEXT, profile_card
from claw.schemas import ProfileData


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    async with _compat.get_session()() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        try:
            with MASTER_RESUME_PATH.open() as f:
                data = yaml.safe_load(f)
            p = ProfileData(**data)
            from claw.ingest.scrapers.base import ScraperConfig

            async with _compat.get_session()() as session:
                new_profile = UserProfile(**p.model_dump())
                new_profile.scraper_config = ScraperConfig.from_profile(new_profile).to_dict()
                session.add(new_profile)
            await update.message.reply_text("Profile seeded from master_resume.yaml ✅")
        except FileNotFoundError:
            await update.message.reply_text(
                f"No {MASTER_RESUME_PATH} found. Create it first, then run /start again."
            )
        except Exception as exc:
            await update.message.reply_text(f"Error seeding profile: {exc}")
    else:
        await update.message.reply_text(
            f"Welcome back, {profile.name}! Use /help for commands.",
            parse_mode=None,
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return
    await update.message.reply_text(HELP_TEXT, parse_mode="MarkdownV2")


async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _auth(update):
        return

    if context.args and context.args[0] == "set":
        if len(context.args) < 2 or "=" not in context.args[1]:
            await update.message.reply_text("Usage: /profile set key=value")
            return
        key, _, value = context.args[1].partition("=")
        async with _compat.get_session()() as session:
            profile = await session.scalar(select(UserProfile).limit(1))
            if profile is None:
                await update.message.reply_text("No profile. Run /start first.")
                return
            if not hasattr(profile, key):
                await update.message.reply_text(f"Unknown field: {key}")
                return
            current = getattr(profile, key)
            if isinstance(current, list):
                setattr(profile, key, [v.strip() for v in value.split(",")])
            else:
                setattr(profile, key, value)
        await update.message.reply_text(f"Updated {key} ✅")
        return

    if context.args and context.args[0] == "reseed":
        action = await _compat.create_pending_action()(
            ActionType.reseed_profile,
            {"initiated_by": "user", "callback_action": "reseed_confirm"},
        )
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✓ Confirm reseed", callback_data=action.id),
                    InlineKeyboardButton("✗ Cancel", callback_data=f"cancel:{action.id}"),
                ]
            ]
        )
        await update.message.reply_text(
            "⚠️ This will overwrite your DB profile from master_resume.yaml. Confirm?",
            reply_markup=keyboard,
        )
        return

    async with _compat.get_session()() as session:
        profile = await session.scalar(select(UserProfile).limit(1))

    if profile is None:
        await update.message.reply_text("No profile found. Run /start first.")
        return

    await update.message.reply_text(profile_card(profile), parse_mode="MarkdownV2")
