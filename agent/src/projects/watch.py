"""One research task per opted-in watchlist, never one dispatch per security."""

from contextlib import closing
from datetime import datetime, timezone
import json
import re
import sqlite3

from src.config.paths import get_runtime_root

_OWNER = object()
WATCH = "research-watch/v1"


def preview(store, idea, config):
    """Read a selected Paper portfolio or the idea's own instrument list.

    Args:
        store: Project store.
        idea: Selected idea.
        config: Account selection and rule.

    Returns:
        Proposed membership and changes since the last confirmed list.
    """
    account = config.get("account")
    rule = config.get("rule")
    if not isinstance(rule, str) or not rule.strip():
        raise ValueError("provide a research rule")
    members = sorted(set(idea.instruments))
    theme = config.get("theme")
    paper = config.get("paper")
    details = {}
    if paper:
        from .thesis_case import _ref

        record = store.get_revision(paper)
        if account or theme or not record or record.schema not in ("panel-paper/v1", "basket-replay/v1"):
            raise ValueError("choose one archived project simulation")
        saved = json.loads(_ref(store, idea, paper, record.schema).content)["result"]
        if "members" not in saved or not saved["rows"] or saved["rows"][-1]["day"] != saved["through"]:
            raise ValueError("replay through a complete session before preview")
        members = saved["members"]
        details = dict(paper=paper, scope=saved["scope"], through=saved["through"])
    if theme:
        from .thesis_case import _ref

        if account:
            raise ValueError("choose theme or account")
        members = json.loads(_ref(store, idea, theme, "theme/v1").content)["result"]["members"]
    if account:
        path = get_runtime_root() / "paper" / "paper.db"
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("BEGIN")
                if not db.execute("SELECT 1 FROM accounts WHERE id=? AND hidden=0", (account,)).fetchone():
                    raise ValueError("portfolio unavailable")
                members = [
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT symbol FROM positions WHERE account_id=? AND qty>0 ORDER BY symbol", (account,)
                    )
                ]
        except sqlite3.Error as exc:
            raise ValueError("portfolio unavailable; retained last watchlist") from exc
    prior = next(
        (
            r
            for r in store.list_notes(idea.project_id)
            if r.idea_id == idea.idea_id
            and r.schema == WATCH
            and (json.loads(r.content)["account"] or None) == (account or None)
            and bool(json.loads(r.content).get("theme")) == bool(theme)
            and json.loads(r.content).get("paper") == paper
        ),
        None,
    )
    old = set(json.loads(prior.content)["members"] if prior else [])
    return dict(
        **details,
        **({"theme": theme} if theme else {}),
        account=account,
        rule=rule,
        members=members,
        previous=prior and prior.revision_id,
        added=sorted(set(members) - old),
        removed=sorted(old - set(members)),
    )


def confirm(store, idea, config, source):
    """Confirm the exact preview without creating a job.

    Args:
        store: Project store.
        idea: Selected idea.
        config: Confirmed preview.
        source: Identity of the writer.

    Returns:
        Version pin and a prompt usable in a single existing scheduled job.
    """
    if source != "user" or preview(store, idea, config) != config:
        raise ValueError("owner must confirm current preview")
    revision, created = store.save_note(
        project_id=idea.project_id,
        idea_id=idea.idea_id,
        schema=WATCH,
        source=source,
        _watch_proof=_OWNER,
        subject="Watch · " + idea.idea_id,
        content=json.dumps(config, sort_keys=True),
        data_as_of=datetime.now(timezone.utc).isoformat(),
    )
    return dict(
        revision=revision.revision_id,
        created=created,
        prompt=None if config.get("paper") else "watch:" + revision.revision_id,
    )


def watch_prompt(job):
    """Resolve one user-confirmed membership rule inside an attached project.

    Args:
        job: Existing authorized job.

    Returns:
        A single grouped task within the original budget.
    """
    from .shared import get_store

    pin = re.fullmatch(r"watch:(note_[a-f0-9]{12}_r[1-9]\d*)", job.prompt.strip())
    if not pin:
        return job.prompt
    store = get_store()
    rev = store.get_revision(pin[1])
    if (
        not rev
        or rev.schema != WATCH
        or rev.project_id != job.project_id
        or rev.source != "user"
        or getattr(job, "project_attachment_failed", False)
    ):
        raise ValueError("watch requires original confirmed project")
    config = json.loads(rev.content)
    if config.get("paper"):
        raise ValueError("archived Paper lists are read-only")
    idea = store.get_idea(rev.idea_id)
    current = preview(store, idea, config)
    if current["previous"] != pin[1]:
        raise ValueError("watch superseded, select the latest approved revision")
    today = datetime.now(timezone.utc).date().isoformat()
    prior = [
        json.loads(n.content)
        for n in store.list_notes(job.project_id)
        if n.idea_id == idea.idea_id and n.schema == "watch-day/v1" and n.subject == job.prompt.strip()
    ]
    if any(m["day"] == today for m in prior):
        raise ValueError("daily watch already dispatched")
    last = set(prior[0]["members"] if prior else config["members"])
    members = set(current["members"])
    snapshot = dict(day=today, members=sorted(members), added=sorted(members - last), removed=sorted(last - members))
    store.save_note(
        project_id=job.project_id,
        idea_id=idea.idea_id,
        source="user",
        _watch_proof=_OWNER,
        schema="watch-day/v1",
        subject=job.prompt.strip(),
        content=json.dumps(snapshot),
        data_as_of=today,
    )
    return (
        f"One research digest for {job.prompt}. Group all matches by portfolio. "
        "Stay within this task budget. No child jobs or orders. State missing coverage. "
        + config["rule"]
        + "\n"
        + json.dumps(snapshot)
    )
