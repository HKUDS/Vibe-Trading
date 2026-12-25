"""Resolve report, Lab and explicitly linked Paper evidence for a project."""

from collections import defaultdict
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from src.config.paths import get_runs_dir, get_runtime_root
from src.research_lab.provenance import evidence_json, check_artifacts, check_source_card, check_study_files, matches_report, study_inputs

from .runrefs import to_ref


def local_run(identifier: str) -> Path:
    """Resolve a single run under the active runtime, excluding redirects.

    Args:
        identifier: Directory name from the report list.

    Returns:
        Existing local report directory.

    Raises:
        ValueError: Invalid, missing or redirected report.
    """
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", identifier) or identifier in (".", ".."):
        raise ValueError("invalid report ID")
    path = get_runs_dir() / identifier
    if path.is_symlink() or not path.is_dir():
        raise ValueError("report unavailable")
    return path.resolve()


def _document(root, name):
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing project evidence")
    try:
        data = path.read_bytes()
        value = evidence_json(data)
    except (OSError, ValueError) as exc:
        raise ValueError("unreadable project evidence") from exc
    if not isinstance(value, dict):
        raise ValueError("invalid project evidence")
    return value, sha256(data).hexdigest()


def study_evidence(identifier: str, roots) -> tuple[Path, dict]:
    """Read a completed Lab study and its recorded source reference.

    Args:
        identifier: Generated Lab job ID.
        roots: Allowed run roots for the caller.

    Returns:
        Study root and evidence attributes.

    Raises:
        ValueError: Missing, invalid or unfinished study.
    """
    from src.research_lab.execution import source_run
    from src.tools.path_utils import safe_run_dir

    if not re.fullmatch("[a-f0-9]{32}", identifier):
        raise ValueError("invalid study ID")
    root = safe_run_dir(str(local_run("study-" + identifier)), roots=roots)
    state, _ = _document(root, "study.json")
    if state.get("status") != "completed" or state.get("id") != identifier:
        raise ValueError("study is not complete")
    report, digest = _document(root, "report.json")
    if not matches_report(state, report, digest):
        raise ValueError("study result differs from its report")
    check_study_files(root, report)
    attrs = {"study_id": identifier, "report_sha256": digest}
    request = state.get("request", {})
    if not isinstance(request, dict):
        raise ValueError("invalid study request")
    raw = request.get("run_dir")
    source = None
    if isinstance(raw, str) and raw:
        source = source_run(raw, roots=roots)
        attrs["study_of"] = to_ref(source, file_roots=roots).to_dict()
    attrs["input_hashes"] = study_inputs({**state, "result": report}, source, roots=roots)
    if "source_card_sha256" in attrs["input_hashes"]:
        check_source_card(source, attrs["input_hashes"]["source_card_sha256"])
    return root, attrs


_PAPER_HISTORY = "paper-closes-v4"
_HOLDINGS_HISTORY = "paper-closes-v2"
_ORDERS_HISTORY = "paper-closes-v3"
_PAPER_SECTIONS = ("sessions", "targets", "nav", "holdings", "orders", "fills", "corporate", "transfers", "transfer_details", "baskets")
_PAPER_PROGRESS = (
    "performance_start", "paper_periods", "paper_return", "paper_drawdown", "performance_gap", "performance_gap_date",
    *(f"{name}_sha256" for name in _PAPER_SECTIONS),
    "confirmed_sessions", "confirmed_through", "confirmed_sha256", "history_schema",
    "recorded_baskets", "basket_version_gap",
    "holding_sessions", "recorded_fills", "recorded_orders", "recorded_corporate_events", "attachment_sha256",
)
_PAPER_COMPARISON = ("compared_revision", "new_confirmed_sessions", "confirmed_history_changed", "changed_sections")


def _posted_actions(db, account_id):
    """Group account postings by exchange date, independent of mutable market feeds."""
    from src.paper.calendar import local_day
    from src.paper.prices import normalize

    postings = defaultdict(list)
    for row in db.execute(
        """SELECT instant,id,code,detail FROM events
           WHERE account_id=? AND kind='corporate' ORDER BY instant,id""", (account_id,)
    ):
        try:
            symbol = evidence_json(row[3])["symbol"]
            _, market = normalize(symbol)
            day = local_day(market, datetime.fromisoformat(row[0])).isoformat()
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Cannot date a Paper corporate action. Check the account ledger.") from exc
        postings[day].append(row)
    return postings


def _confirmed_close(db):
    """Use the same eligible ledger rows for progress counts and revision evidence."""
    from src.paper.ledger import OTHER_BASKET_DATES_SQL

    clause = "n.hindsight=0 AND n.provisional=0 AND n.isolation_level IS NOT NULL"
    clause += f" AND t.session_date NOT IN ({OTHER_BASKET_DATES_SQL})"
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_pending'").fetchone():
        clause += " AND NOT EXISTS (SELECT 1 FROM nav_pending p WHERE p.account_id=n.account_id AND p.date=n.date)"
    return clause + " AND t.session_date IN (SELECT value FROM json_each(?))"


def _transfer_details(db, account_id):
    """Group the cash and security instructions and actual postings by exchange day."""
    from backtest.engines._market_hooks import strip_local_prefix

    from src.paper.prices import normalize
    from src.personal.comparison import _transfer_events

    config, = db.execute("SELECT strategy_config FROM accounts WHERE id=?", (account_id,)).fetchone()
    market = normalize(strip_local_prefix(evidence_json(config)["codes"][0]))[1]
    try:
        events = _transfer_events(db, account_id, market)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("Cannot date a Paper transfer. Check the account ledger.") from exc
    assets = {day: (cash, moves) for day, cash, moves in db.execute(
        "SELECT day,cash,moves FROM shadow_assets WHERE account_id=?", (account_id,)
    )}
    return {day: (assets.get(day), events.get(day)) for day in assets.keys() | events.keys()}


def _close_fingerprint(db, account_id, binding_id, currency, baseline, *, eligible=None):
    """Hash confirmed sessions and their dated account evidence in a single read transaction."""
    if eligible is None:
        from src.paper.binding import strategy_closes

        eligible = json.dumps(sorted(strategy_closes(db, account_id, binding_id=binding_id)[0]))
    # Recheck archived notes in their original scope. New filings never
    # claim expansion against a narrower historical baseline.
    schema = baseline.get("verify_schema")
    if schema not in (_HOLDINGS_HISTORY, _ORDERS_HISTORY):
        schema = _PAPER_HISTORY
    postings = _posted_actions(db, account_id) if schema == _PAPER_HISTORY else {}
    corporate_events = 0
    digest = sha256(json.dumps([schema, binding_id, currency]).encode())
    sections = {name: digest.copy() for name in _PAPER_SECTIONS} if schema == _PAPER_HISTORY else {}
    # Keep v4's historical digest byte-compatible. Check transfers and basket receipts
    # independently for filings that captured this additional section.
    transfers = dict(db.execute(
        "SELECT day,amount FROM shadow_flows WHERE account_id=? AND applied=1", (account_id,)
    )) if sections else {}
    # Older v4 notes pinned only the total. Preserve that check independently.
    if baseline.get("verify_schema") and not baseline.get("transfer_details_sha256"):
        sections.pop("transfer_details", None)
    details = _transfer_details(db, account_id) if "transfer_details" in sections else {}
    prior_count = baseline.get("confirmed_sessions")
    differences = []

    def append(kind, values):
        payload = json.dumps([kind, *values], separators=(",", ":")).encode()
        digest.update(payload)
        if not sections:
            return
        if kind == "close":
            # Keep the same column groups as the SELECT below. A changed
            # calendar takes precedence over differences caused by missing rows.
            day = values[0]
            for name, fields in (("sessions", ()), ("targets", values[1:5]),
                                 ("nav", values[5:-1]), ("holdings", values[-1:])):
                sections[name].update(json.dumps([day, *fields], separators=(",", ":")).encode())
        else:
            sections[{"order": "orders", "fill": "fills", "corporate": "corporate"}[kind]].update(payload)

    prior_digest = baseline.get("confirmed_sha256")
    prefix = digest.hexdigest() if prior_count == 0 else None
    count = holdings = fills = orders = 0
    # Count orders by their ledger session, independently of fill count.
    # Include rejected and unfilled instructions without exporting their IDs.
    instructions = iter(())
    if schema != _HOLDINGS_HISTORY:
        instructions = db.execute(
            """SELECT session_date,id,client_order_id,request_hash,symbol,side,qty,type,limit_price,
                      submitted_at,next_fill_instant,phase,commitment_utc,cancel_requested_at,
                      status,reason_code,source,fee_params
               FROM orders WHERE account_id=? ORDER BY session_date,id""", (account_id,)
        )
    order = next(instructions, None)
    # Stream fills separately to avoid repeating large targets and mark lists
    # for every execution. Only dates with a confirmed target enter the hash.
    executions = db.execute(
        """SELECT f.session_date,f.id,f.order_id,f.fill_instant,f.price,f.qty,f.fee,
                  f.fee_breakdown,f.data_source,f.rules_version,o.symbol,o.side,o.source
           FROM fills f LEFT JOIN orders o ON o.id=f.order_id AND o.account_id=f.account_id
           WHERE f.account_id=? AND f.hindsight=0
           ORDER BY f.session_date,f.fill_instant,f.id""", (account_id,)
    )
    fill = next(executions, None)
    # Reading a project must not migrate a Paper ledger. Ledgers predating
    # closing lots have no holding evidence, including for cash-only closes.
    has_holdings = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nav_holdings'"
    ).fetchone()
    marks = "h.marks" if has_holdings else "NULL"
    join = "LEFT JOIN nav_holdings h ON h.account_id=n.account_id AND h.date=n.date" if has_holdings else ""
    # Some strategies skip a basket on non-rebalance dates. Pin absence
    # as well as presence, without making a missing receipt a failed trade.
    baskets = 0
    version_gap = None
    basket_fields = ",b.request_hash,b.result_ref" if sections else ""
    if sections:
        join += """ LEFT JOIN requests b ON b.account_id=t.account_id AND b.kind='basket'
                    AND b.request_id=t.binding_id || ':' || t.session_date"""
    for count, record in enumerate(db.execute(
        f"""SELECT t.session_date,t.version_sha256,t.targets,t.computed_at_utc,t.fee_params,
                  n.nav_base,n.cash_base,n.market_value_base,n.fx,n.benchmark_close,n.isolation_level,{marks}{basket_fields}
           FROM strategy_targets t JOIN nav n ON n.account_id=t.account_id AND n.date=t.session_date
           {join}
           WHERE t.account_id=? AND t.binding_id=? AND {_confirmed_close(db)}
           ORDER BY t.session_date""", (account_id, binding_id) * 2 + (eligible,)
    ), 1):
        if sections:
            version, opened = record[-2:]
            record = record[:-2]
            sections["baskets"].update(json.dumps([record[0], version, opened]).encode())
            if version is not None:
                baskets += 1
                if version != record[1] and version_gap is None:
                    version_gap = record[0]
        holdings += record[-1] is not None
        append("close", record)
        if record[0] in transfers:
            sections["transfers"].update(json.dumps([record[0], transfers[record[0]]]).encode())
        if record[0] in details:
            sections["transfer_details"].update(json.dumps([record[0], *details[record[0]]], sort_keys=True).encode())
        while order is not None and order[0] <= record[0]:
            if order[0] == record[0]:
                append("order", order)
                orders += 1
            order = next(instructions, None)
        while fill is not None and fill[0] <= record[0]:
            if fill[0] == record[0]:
                append("fill", fill)
                fills += 1
            fill = next(executions, None)
        for posting in postings.get(record[0], ()):
            append("corporate", posting)
            corporate_events += 1
        if count == prior_count:
            prefix = digest.hexdigest()
            differences = [name for name, value in sections.items()
                           if baseline.get(f"{name}_sha256") and baseline[f"{name}_sha256"] != value.hexdigest()]
    result = {"confirmed_sha256": digest.hexdigest(), "history_schema": schema,
              "holding_sessions": holdings, "recorded_fills": fills}
    if schema != _HOLDINGS_HISTORY:
        result["recorded_orders"] = orders
    if schema == _PAPER_HISTORY:
        result["recorded_baskets"] = baskets
        if version_gap:
            result["basket_version_gap"] = version_gap
        result["recorded_corporate_events"] = corporate_events
        result.update({f"{name}_sha256": value.hexdigest() for name, value in sections.items()})
    if (baseline.get("history_schema") == schema
            and type(prior_count) is int and prior_count >= 0 and isinstance(prior_digest, str)
            and re.fullmatch("[a-f0-9]{64}", prior_digest)):
        result["compared_revision"] = baseline["compared_revision"]
        if prefix == prior_digest and not differences:
            result["new_confirmed_sessions"] = count - prior_count
        else:
            result["confirmed_history_changed"] = True
            if sections and (count < prior_count or "sessions" in differences):
                result["changed_sections"] = "sessions"
            elif differences:
                result["changed_sections"] = ",".join(dict.fromkeys(
                    "transfers" if name == "transfer_details" else name for name in differences
                ))
    return result


def paper_evidence(account_id: str, *, forward: dict | None = None, progress: dict | None = None, baseline: dict | None = None) -> dict:
    """Check a visible simulation against its currently bound frozen strategy.

    Args:
        account_id: Explicit local simulation ID.
        forward: Optional daily decision audit for stage comparisons.
        progress: Optional sink for confirmed session counts on this binding.
        baseline: Previous review link, or an empty dict for a first filing.
            Other reads omit this to avoid scanning historical decision payloads.

    Returns:
        Reference to the report, account binding and exact strategy version.

    Raises:
        ValueError: Account hidden, unavailable, unbound, or different from the report.
    """
    from src.paper.binding import strategy_closes
    from src.paper.service import binding_performance
    from src.paper.strategy import load_run, read_binding

    path = get_runtime_root() / "paper" / "paper.db"
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            cursor = db.cursor()
            cursor.row_factory = sqlite3.Row
            account = cursor.execute(
                "SELECT * FROM accounts WHERE id=? AND hidden=0 AND mode='strategy'",
                (account_id,),
            ).fetchone()
            if not account or not account["strategy_path"]:
                raise ValueError("one active Paper strategy version required")
            try:
                binding = read_binding(db, account)
            except ValueError as exc:
                raise ValueError("Paper strategy changed. Check the original Paper binding.") from exc
            receipt = binding.receipt
            binding_id = account["binding_id"]
            version = binding.strategy.digest
            eligible = json.dumps(sorted(strategy_closes(db, account_id)[0]))
            sessions, through, conflict = db.execute(
                f"""SELECT count(n.date), max(n.date),
                          min(CASE WHEN b.request_hash != t.version_sha256 THEN n.date END)
                   FROM strategy_targets t JOIN nav n
                     ON n.account_id=t.account_id AND n.date=t.session_date
                   LEFT JOIN requests b ON b.account_id=t.account_id AND b.kind='basket'
                     AND b.request_id=t.binding_id || ':' || t.session_date
                   WHERE t.account_id=? AND t.binding_id=? AND {_confirmed_close(db)}""",
                (account_id, binding_id) * 2 + (eligible,),
            ).fetchone()
            if forward is not None:
                from .forward import trace
                forward.update(trace(db, account, binding, through))
            performance = binding_performance(db, account, binding) if progress is not None else {}
            fingerprint = _close_fingerprint(
                db, account_id, binding_id, account["base_currency"], baseline, eligible=eligible,
            ) if baseline is not None else {}
            if conflict:
                # Keep independent close diagnostics but do not attribute a
                # different version's execution to this strategy.
                performance = {k: v for k, v in performance.items() if k.startswith("performance_gap")}
                fingerprint["basket_version_gap"] = conflict
            # The original binding event may predate report pins. Keep its
            # exact content so a subsequent loss of a pin cannot look legacy.
            attachment_digest = sha256(json.dumps(
                [binding.stored_at, receipt], sort_keys=True, separators=(",", ":"), allow_nan=False
            ).encode()).hexdigest()
    except sqlite3.Error as exc:
        raise ValueError("paper ledger unavailable") from exc
    if "report_sha256" in receipt and not receipt["report_sha256"]:
        raise ValueError("No report at Paper attachment. Bind a completed backtest before linking.")
    path = Path(account["strategy_path"]).expanduser()
    root = local_run(path.name)
    candidate = path if path.is_absolute() else get_runs_dir() / path
    if candidate.resolve() != root or path.suffix == ".py":
        raise ValueError("a local backtest binding is required")
    try:
        _, report_digest = _document(root, "run_card.json")
        if receipt.get("report_sha256", report_digest) != report_digest:
            raise ValueError("Original Paper report changed")
        digest = load_run(root.name, report_sha256=report_digest).digest
    except (OSError, ValueError, SyntaxError, TypeError, KeyError, RuntimeError) as exc:
        raise ValueError("Paper strategy source unavailable") from exc
    if digest != version:
        raise ValueError("Paper strategy differs from the current report")
    if progress is not None:
        progress.update(confirmed_sessions=sessions, confirmed_through=through, **performance, **fingerprint)
    return {"run_id": root.name, "binding_id": binding_id, "version": digest,
            "report_sha256": report_digest, "attachment_sha256": attachment_digest}


def _study_matches(state, attrs, checked_run):
    from src.config.accessor import get_env_config
    from src.research_lab.execution import source_run
    from src.tools.path_utils import FileRoots

    raw = state.get("request", {}).get("run_dir")
    source = None
    parent = attrs.get("study_of")
    if raw:
        roots = FileRoots.from_config(get_env_config().api)
        source = source_run(raw, roots=roots)
        if not source.is_dir() or to_ref(source, file_roots=roots).to_dict() != parent:
            return False
    elif parent:
        return False
    pins = study_inputs(state, source)
    if "source_card_sha256" in pins and checked_run(source)[0] != pins["source_card_sha256"]:
        return False
    return "input_hashes" not in attrs or pins == attrs["input_hashes"]


def _current_backtest(edge):
    from src.config.accessor import get_env_config
    from src.tools.path_utils import FileRoots, safe_run_dir
    from .runrefs import RunRef, resolve

    roots = FileRoots.from_config(get_env_config().api)
    ref = RunRef.from_dict(edge.dst)
    path = safe_run_dir(str(resolve(ref, file_roots=roots)), roots=roots)
    verify_backtest(path, ref, edge.attrs["report_sha256"], roots)


def verify_backtest(path: Path, ref, expected: str, roots) -> None:
    """Recheck a linked backtest within the caller's authorized scope.

    Args:
        path: Resolved directory after the caller's path check.
        ref: Original run reference.
        expected: Pinned run card digest.
        roots: Named roots used to resolve the reference.

    Raises:
        ValueError: The reference, report or its artifacts changed.
    """
    if to_ref(path, file_roots=roots) != ref:
        raise ValueError("Linked run moved")
    verify_report(path, expected)


def verify_report(path: Path, expected: str) -> dict:
    """Verify the pinned card and its declared files before opening a report.

    Args:
        path: Authorized local run directory.
        expected: SHA-256 of the original card.

    Returns:
        Verified card with the original file hashes.

    Raises:
        ValueError: The directory was redirected or the evidence changed.
    """
    if path.is_symlink():
        raise ValueError("Linked report moved")
    card, digest = _document(path, "run_card.json")
    if digest != expected:
        raise ValueError("Linked report changed. Restore the original or link a new run.")
    check_artifacts(path, card)
    return card


def idea_run_records(edges) -> list[dict]:
    """Check an idea's reports and studies together before exposing metrics.

    Args:
        edges: Run links for one idea, including nested CLI paths.

    Returns:
        Link attributes without metrics or validation for changed evidence.
    """
    edges = list(edges)
    records = research_records(edges, idea_detail=True)
    result = []
    for edge, record in zip(edges, records, strict=True):
        item = {"run": edge.dst, **edge.attrs}
        if edge.attrs.get("report_sha256"):
            item["available"] = record["available"]
            if edge.attrs.get("study_id"):
                item.pop("launch_sha256", None)
                if record.get("launch_sha256"):
                    item["launch_sha256"] = record["launch_sha256"]
            if not item["available"]:
                item.pop("metrics", None)
                item.pop("validation", None)
        result.append(item)
    return result


def research_records(edges, *, review_baselines: dict | None = None, idea_detail: bool = False) -> list[dict]:
    """Project the live edge list into navigable evidence, preserving broken links.

    Args:
        edges: Non-stale edges from one project.
        review_baselines: Verified previous Paper links by edge, only for scheduled filing.
        idea_detail: Check CLI links using their named run roots as well.

    Returns:
        Records with only runtime-local IDs and historical version evidence.
    """
    from functools import cache

    # Multiple studies and ideas can reference a long price history. Share
    # checks only within this read, never across separate project requests.
    @cache
    def checked_run(root):
        card, digest = _document(root, "run_card.json")
        return digest, check_artifacts(root, card), card.get("schema_version")

    edges = [edge for edge in edges if edge.kind in {"run", "paper"}]
    records = []
    study_sources = {}
    for edge in edges:
        item = {"entry_id": edge.src, "linked_at": edge.created_at, "kind": edge.kind, "available": False}
        records.append(item)
        try:
            if edge.kind == "paper":
                item.update(run_id=edge.attrs["run_id"], version=edge.attrs["version"])
                progress = {}
                baseline = review_baselines.get(edge.edge_id, {}) if review_baselines is not None else None
                binding = paper_evidence(edge.attrs["account_id"], progress=progress, baseline=baseline)
                if ("attachment_sha256" in edge.attrs
                        and edge.attrs["attachment_sha256"] != binding["attachment_sha256"]):
                    continue
                if edge.dst != binding["binding_id"]:
                    continue
                # Older Paper edges inherit only the unique report pin that
                # was already linked when the simulation was attached.
                expected = edge.attrs.get("report_sha256")
                if expected is None:
                    pins = {e.attrs["report_sha256"] for e in edges if e.kind == "run"
                            and e.dst == {"root": "runs", "path": binding["run_id"]}
                            and e.attrs.get("report_sha256") and not e.attrs.get("study_id")
                            and e.attrs.get("pinned_at", e.created_at) <= edge.created_at}
                    if len(pins) != 1:
                        continue
                    expected = pins.pop()
                if binding["report_sha256"] != expected:
                    continue
                if all(binding[k] == edge.attrs[k] for k in ("run_id", "binding_id", "version")):
                    progress["attachment_sha256"] = binding["attachment_sha256"]
                    if baseline and any(baseline.get(k) != binding[k] for k in (
                        "version", "report_sha256", "attachment_sha256",
                    )):
                        progress = {k: v for k, v in progress.items() if k in _PAPER_PROGRESS}
                    item.update(available=True, account_id=edge.attrs["account_id"], binding_id=binding["binding_id"],
                                report_sha256=expected, **progress)
                continue
            ref = edge.dst
            study = edge.attrs.get("study_id")
            expected = edge.attrs.get("report_sha256")
            if ref.get("root") != "runs":
                if idea_detail and not study and expected:
                    _current_backtest(edge)
                    item.update(available=True, report_sha256=expected, run_id=ref["path"])
                continue
            item["report_sha256"] = expected
            if study:
                item.update(kind="study", study_id=study)
            else:
                item["run_id"] = ref["path"]
                launch = edge.attrs.get("launch_sha256")
                if expected and isinstance(launch, str) and re.fullmatch("[a-f0-9]{64}", launch):
                    item["launch_sha256"] = launch
                if idea_detail:
                    if expected:
                        _current_backtest(edge)
                        item["available"] = True
                    continue
            root = local_run(ref["path"])
            if study:
                if root.name != "study-" + study:
                    continue
                state, _ = _document(root, "study.json")
                if state.get("action") == "replay":
                    item["replay"] = True
                if state.get("action") == "factor_audit":
                    item["factor_audit"] = True
                if state.get("id") != study or state.get("status") != "completed":
                    continue
                parent = edge.attrs.get("study_of") or {}
                if parent.get("root") == "runs":
                    item["run_id"] = parent["path"]
                report, digest = _document(root, "report.json")
                if not matches_report(state, report, digest):
                    continue
                if not _study_matches({**state, "result": report}, edge.attrs, checked_run):
                    continue
                count = check_study_files(root, report)
                # A card first seen when linking a legacy study does not
                # establish which version was present during the experiment.
                source_card = (state.get("input_hashes") or {}).get("source_card_sha256")
                if source_card and source_card == (edge.attrs.get("input_hashes") or {}).get("source_card_sha256"):
                    study_sources[edge.edge_id] = source_card
            else:
                digest, count, schema = checked_run(root)
                if schema == "personal-v1":
                    item["has_lab_prices"] = False
            if expected and expected == digest:
                item.update(available=True, checked_files=count)
                if study and item.get("factor_audit") and state.get("input_hashes", {}).get("audit_sha256"):
                    item["audit_files"] = state["input_hashes"]["audit_files"]
                if study and item.get("replay"):
                    pins = state.get("input_hashes", {})
                    if pins.get("replay_sha256"):
                        item["replay_files"] = pins["replay_files"]
        except (ValueError, KeyError, TypeError, OSError, AttributeError, RuntimeError):
            continue
    current = {(r["run_id"], r["report_sha256"]) for r in records
               if r["kind"] == "run" and r["available"] and r["report_sha256"]}
    # The report can also be linked to other ideas in this project. Only
    # inherit a launch from the exact declared idea and verified source.
    launches = defaultdict(set)
    for record in records:
        if record["kind"] == "run" and record["available"] and record["entry_id"].startswith("idea_"):
            key = (record["entry_id"], record["run_id"], record["report_sha256"])
            launches[key].add(record.get("launch_sha256"))
    for edge, record in zip(edges, records, strict=True):
        if record["kind"] == "paper" and (record.get("run_id"), record.get("report_sha256")) not in current:
            record.update(available=False)
            for key in ("account_id", "binding_id", *_PAPER_PROGRESS, *_PAPER_COMPARISON):
                record.pop(key, None)
        if record["available"] and record["kind"] in {"paper", "study"}:
            digest = record["report_sha256"] if record["kind"] == "paper" else study_sources.get(edge.edge_id)
            candidates = launches.get((record["entry_id"], record.get("run_id"), digest))
            if candidates and len(candidates) == 1 and None not in candidates:
                record["launch_sha256"] = next(iter(candidates))
    return records


def investigation_check(store, revision) -> dict | None:
    """Recheck the filed receipt and only the reports linked to this note.

    Args:
        store: Project store owning the note.
        revision: Selected note revision.

    Returns:
        Receipt and per-report statuses, or None for unrelated notes.
    """
    from src.scheduling.inbox import receipt_checks

    if len(revision.evidence) != 1:
        return None
    evidence = revision.evidence[0]
    if not isinstance(evidence, dict) or evidence.get("kind") != "investigation":
        return None
    if revision.legacy_provenance or revision.source != "user":
        return {"receipt": "no_baseline", "reports": []}
    if not store.verify_revision(revision):
        return {"receipt": "invalid_revision", "reports": []}

    checks = receipt_checks(evidence, note_text=revision.content)
    variants = evidence.get("variants")
    if not isinstance(variants, list) or not variants:
        return {**checks, "reports": []}

    edges = store.edges(revision.project_id, kind="run", src=revision.note_id, include_stale=False)
    current = {(r["run_id"], r["report_sha256"]): r["checked_files"]
               for r in research_records(edges) if r["available"] and r["kind"] == "run"}
    reports = []
    for variant in variants:
        report = {"status": "no_baseline"}
        reports.append(report)
        if not isinstance(variant, dict) or not isinstance(variant.get("run_id"), str):
            continue
        run, digest = variant["run_id"], variant.get("report_sha256")
        report["run_id"] = run
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
            continue
        report.update(status="unavailable", report_sha256=digest)
        if (run, digest) in current:
            report.update(status="matches", checked_files=current[run, digest])
    return {**checks, "reports": reports}
