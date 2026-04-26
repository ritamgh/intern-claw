import sys

from claw.config import settings as _settings
from claw.db import get_session as _get_session
from claw.tracker.service import (
    append_submission_note as _append_submission_note,
    create_pending_action as _create_pending_action,
    log_event as _log_event,
    transition_stage as _transition_stage,
    unsnooze_job as _unsnooze_job,
    update_job_field as _update_job_field,
    update_scraper_config as _update_scraper_config,
    update_submission_status as _update_submission_status,
)


def _handler_attr(name: str, default):
    handlers = sys.modules.get("claw.notify.handlers")
    return getattr(handlers, name, default) if handlers is not None else default


def settings():
    handler_settings = _handler_attr("settings", _settings)
    if handler_settings is not _settings:
        return handler_settings
    import claw.config as config

    return config.settings


def get_session():
    return _handler_attr("get_session", _get_session)


def create_pending_action():
    return _handler_attr("create_pending_action", _create_pending_action)


def log_event():
    return _handler_attr("log_event", _log_event)


def transition_stage():
    return _handler_attr("transition_stage", _transition_stage)


def unsnooze_job():
    return _handler_attr("unsnooze_job", _unsnooze_job)


def update_job_field():
    return _handler_attr("update_job_field", _update_job_field)


def append_submission_note():
    return _handler_attr("append_submission_note", _append_submission_note)


def update_scraper_config():
    return _handler_attr("update_scraper_config", _update_scraper_config)


def update_submission_status():
    return _handler_attr("update_submission_status", _update_submission_status)
