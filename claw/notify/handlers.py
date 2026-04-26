"""Compatibility facade for Telegram command handlers.

Command implementations are split by domain in `claw.notify.commands_*`.
This module intentionally re-exports the historical names used by
telegram_app, callbacks, tests, and older scripts.
"""

from claw.config import MASTER_RESUME_PATH, settings
from claw.db import get_session
from claw.ingest.url import ingest_url
from claw.notify.commands_common import _auth
from claw.notify.commands_digest import digest_command, followups_command
from claw.notify.commands_ingest import ingest_command, ingest_html_command
from claw.notify.commands_jobs import (
    _load_job_bundle,
    edit_command,
    job_command,
    list_command,
    note_command,
    restore_command,
    snoozed_command,
    status_command,
    top_command,
    unsnooze_command,
)
from claw.notify.commands_pack import apply_command, pack_command
from claw.notify.commands_profile import help_command, profile_command, start
from claw.notify.commands_scrapers import scrapers_command
from claw.notify.ui import (
    _LIST_FILTER_LABELS,
    _is_snoozed,
    _job_keyboard,
    _list_filter_keyboard,
    _lookup_list_card,
    _normalize_list_filter,
    _parse_edit_value,
    _send_job_surface,
    _send_list_results,
    _stage_value,
    _submission_keyboard,
)
from claw.scoring.rules import score_job
from claw.tracker.service import (
    append_submission_note,
    create_pending_action,
    log_event,
    transition_stage,
    unsnooze_job,
    update_job_field,
    update_scraper_config,
    update_submission_status,
)

__all__ = [
    "MASTER_RESUME_PATH",
    "append_submission_note",
    "apply_command",
    "create_pending_action",
    "digest_command",
    "edit_command",
    "followups_command",
    "get_session",
    "help_command",
    "ingest_command",
    "ingest_html_command",
    "ingest_url",
    "job_command",
    "list_command",
    "log_event",
    "note_command",
    "pack_command",
    "profile_command",
    "restore_command",
    "score_job",
    "scrapers_command",
    "settings",
    "snoozed_command",
    "start",
    "status_command",
    "top_command",
    "transition_stage",
    "unsnooze_command",
    "unsnooze_job",
    "update_job_field",
    "update_scraper_config",
    "update_submission_status",
    "_LIST_FILTER_LABELS",
    "_auth",
    "_is_snoozed",
    "_job_keyboard",
    "_list_filter_keyboard",
    "_load_job_bundle",
    "_lookup_list_card",
    "_normalize_list_filter",
    "_parse_edit_value",
    "_send_job_surface",
    "_send_list_results",
    "_stage_value",
    "_submission_keyboard",
]
