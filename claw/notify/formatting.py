import re
from datetime import datetime

from claw.models import Job, JobWorkflow, Score, Submission
from claw.schemas import parse_submission_notes
from claw.time_utils import ensure_utc, utc_now


def _escape(text: str) -> str:
    """Escape MarkdownV2 special characters."""
    return re.sub(r"([_*\[\]()~`>#+\-=|{}.!\\])", r"\\\1", str(text))


def _score_breakdown(score: Score) -> str:
    def cell(label: str, val: float, max_val: int) -> str:
        earned = round(val)
        gap = max_val - earned
        gap_str = f"−{gap}" if gap > 0 else "✓"
        return f"{label} {earned}/{max_val} {gap_str}"

    r = [
        cell("Skills", score.skill_match, 35),
        cell("Fit", score.preference, 20),
        cell("Intern", score.internship_suitability, 20),
        cell("Ease", score.ease_of_application, 10),
        cell("Fresh", score.freshness, 10),
        cell("Ref", score.referral_potential, 5),
    ]
    return f"{r[0]}  ·  {r[1]}\n{r[2]}  ·  {r[3]}\n{r[4]}  ·  {r[5]}"


def job_card(job: Job, score: Score | None, workflow: JobWorkflow | None) -> str:
    total = f"{score.total:.0f}/100" if score else "—"
    raw_stage = workflow.stage if workflow else "unknown"
    stage = raw_stage.value if hasattr(raw_stage, "value") else str(raw_stage).split(".")[-1]
    snooze_note = ""
    if workflow and workflow.snoozed_until:
        snoozed_until = ensure_utc(workflow.snoozed_until)
        if snoozed_until is not None and snoozed_until > utc_now():
            snooze_note = f"\n⏰ _Snoozed until {snoozed_until.strftime('%b %d')}_"

    breakdown = f"\n{_score_breakdown(score)}\n" if score else ""
    raw_tip = score.reasoning if score and score.reasoning else ""
    tip_line = f"\n💡 {_escape(raw_tip)}" if raw_tip else ""

    return (
        f"*{_escape(job.company)}* — {_escape(job.title)}\n"
        f"📍 {_escape(job.location or 'Remote/Unknown')}  ·  ⭐ {_escape(total)}  ·  {_escape(stage)}"
        f"{breakdown}"
        f"{tip_line}"
        f"{snooze_note}\n"
        f"🔗 [Link]({job.link})"
    )


def submission_card(job: Job, sub: Submission) -> str:
    status = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
    due = sub.follow_up_due.strftime("%b %d") if sub.follow_up_due else "—"
    notes = _submission_notes_block(sub.notes)
    return (
        f"*{_escape(job.company)}* — {_escape(job.title)}\n"
        f"Status: `{_escape(status)}`  ·  Follow\\-up due: {_escape(due)}\n"
        f"{notes}"
        f"🔗 [Link]({job.link})"
    )


def profile_card(profile) -> str:
    return (
        f"*Profile*\n"
        f"Name: {_escape(profile.name)}\n"
        f"Year: {_escape(profile.year)} · College: {_escape(profile.college)}\n"
        f"Roles: {_escape(', '.join(profile.preferred_roles) or '—')}\n"
        f"Locations: {_escape(', '.join(profile.preferred_locations) or '—')}\n"
        f"Skills: {_escape(', '.join(profile.skill_keywords[:8]) or '—')}\n"
        f"Themes: {_escape(', '.join(profile.startup_themes) or '—')}"
    )


HELP_TEXT = (
    "*/start* — Seed profile from YAML \\(first run\\) or greet\n"
    "*/help* — Show this message\n"
    "*/ingest \\<url\\>* — Fetch \\+ score a job URL\n"
    "*/ingest\\_html \\<text\\>* — Score a pasted job description \\(no URL needed\\)\n"
    "*/top \\[n\\]* — Top N shortlisted jobs by score\n"
    "*/list \\[filter\\]* — List jobs by stage or submission status\n"
    "*/job \\<query\\>* — Lookup by exact job ID or fuzzy company/title\n"
    "*/pack \\<job\\_id\\>* — Generate summary \\+ bullets \\+ outreach\n"
    "*/apply \\<job\\_id\\>* — Mark as applied \\(approval\\-gated\\)\n"
    "*/note \\<job\\_id\\> \\<text\\>* — Append a submission note\n"
    "*/edit \\<job\\_id\\> field\\=value* — Correct editable job fields\n"
    "*/status \\<job\\_id\\> \\<status\\>* — Update submission status\n"
    "*/digest* — Force today's digest\n"
    "*/followups* — Follow\\-ups due today or overdue\n"
    "*/snoozed* — List currently snoozed jobs\n"
    "*/unsnooze \\<job\\_id\\>* — Clear snooze on a job\n"
    "*/restore \\<job\\_id\\>* — Move a skipped job back to discovered\n"
    "*/profile* — Show current profile\n"
    "*/profile set k\\=v* — Update a profile field\n"
    "*/profile reseed* — Re\\-seed profile from YAML \\(confirm\\-gated\\)\n\n"
    "*Pre\\-submit buttons:* ✓ Shortlist  ✗ Skip  ✉ Draft Pack  📝 Mark Applied  ⏰ Snooze 3d  📦 Archive\n"
    "*Post\\-submit buttons:* ⏳ Waiting  ✉ Follow\\-up 1/2  ✓ Interviewing  🎉 Offer  ✓ Accept  ✗ Decline  ✉ Draft Follow\\-up  🙏 Draft Thank\\-you"
)


def pack_card(job, pack) -> str:
    bullets_md = "\n".join(f"• {_escape(b.lstrip('•').strip())}" for b in pack.bullets)
    return (
        f"*Pack ready: {_escape(job.company)} — {_escape(job.title)}*\n\n"
        f"*Summary*\n{_escape(pack.summary)}\n\n"
        f"*Tailored bullets*\n{bullets_md}\n\n"
        f"*Cold outreach draft*\n{_escape(pack.outreach)}"
    )


def materials_ready_card(job, score, workflow, pack) -> str:
    parts = [job_card(job, score, workflow)]

    if pack.summary:
        parts.append(f"*Summary*\n{_escape(pack.summary)}")

    if pack.bullets:
        bullets_md = "\n".join(f"• {_escape(b.lstrip('•').strip())}" for b in pack.bullets)
        parts.append(f"*Tailored bullets*\n{bullets_md}")

    if pack.outreach:
        parts.append(f"*Cold outreach draft*\n{_escape(pack.outreach)}")

    return "\n\n".join(parts)


def digest_card(shortlisted_jobs: list, *, followup_count: int) -> str:
    if not shortlisted_jobs:
        top_lines = "_No new shortlisted roles today\\._"
    else:
        job_lines = []
        for j in shortlisted_jobs[:3]:
            score_str = f"{j.score.total:.0f}" if hasattr(j, "score") and j.score else "—"
            job_lines.append(
                f"  • *{_escape(j.company)}* — {_escape(j.title)}  ⭐{_escape(score_str)}"
            )
        top_lines = "\n".join(job_lines)

    followup_line = (
        f"📬 *{followup_count} follow\\-up{'s' if followup_count != 1 else ''} due today*"
        if followup_count > 0
        else ""
    )
    return f"*🌅 Daily Digest*\n\n*Top shortlisted roles:*\n{top_lines}" + (
        f"\n\n{followup_line}" if followup_line else ""
    )


def followup_reminder_card(job, sub) -> str:
    due = sub.follow_up_due.strftime("%b %d") if sub.follow_up_due else "today"
    status = sub.status.value if hasattr(sub.status, "value") else str(sub.status)
    return (
        f"📬 *Follow\\-up due: {_escape(due)}*\n"
        f"*{_escape(job.company)}* — {_escape(job.title)}\n"
        f"Status: `{_escape(status)}`\n"
        f"🔗 [Link]({job.link})"
    )


def _submission_notes_block(raw_notes: str | None) -> str:
    notes = parse_submission_notes(raw_notes)
    if not notes:
        return ""

    rendered: list[str] = []
    for note in reversed(notes[-3:]):
        text = note.text.strip()
        if not text:
            continue
        trimmed = text if len(text) <= 100 else f"{text[:97].rstrip()}..."
        prefix = "•"

        if note.created_at:
            try:
                created_at = ensure_utc(datetime.fromisoformat(note.created_at))
            except ValueError:
                created_at = None
            if created_at is not None:
                prefix = f"• {_escape(created_at.strftime('%b %d'))}:"

        rendered.append(f"{prefix} {_escape(trimmed)}")

    if not rendered:
        return ""

    return "*Latest notes*\n" + "\n".join(rendered) + "\n"
