"""Deliver oversized observations without losing their original result bytes."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

from src.config.limits import TOOL_RESULT_LIMIT, truncate_tool_result
from src.tools.path_utils import FileRoots, safe_run_dir, session_workspace_for_run
from src.tools.redaction import redact_tool_result

logger = logging.getLogger(__name__)


def persist_calculation_result(result: str, run_dir: str | Path | None, *, roots: FileRoots, export_csv: bool = False) -> str:
    """Keep a JSON observation addressable by calculation tools and file readers.

    Args:
        result: Full JSON object as text, before any presentation truncation.
        run_dir: Authorized workspace. None retains the original response.
        roots: File roots used to validate the supplied run directory.
        export_csv: Also save normalized market bars from the result as a CSV.

    Returns:
        Result with a file reference, or a bounded receipt for a large result.
        Persistence errors remain visible without discarding the calculation.

    Raises:
        json.JSONDecodeError: A run directory was provided but the result is invalid JSON.
    """
    if not run_dir:
        return result

    result = redact_tool_result(result)
    payload = json.loads(result)
    try:
        root = safe_run_dir(str(run_dir), roots=roots)
        ref = _persist_result_files(result, root, is_json=True)
        folder = Path(ref["path"]).parent
    except (OSError, ValueError) as exc:
        payload['_artifact_error'] = str(exc)
        return json.dumps(payload, ensure_ascii=False)
    payload['_result_file'] = ref
    if export_csv:
        from src.data_gateway.bar_artifact import export_bars_csv

        try:
            payload['_csv_file'] = export_bars_csv(payload, folder, root)
        except (OSError, ValueError) as exc:
            payload['_csv_error'] = str(exc)
    encoded = json.dumps(payload, ensure_ascii=False)
    if len(encoded) <= TOOL_RESULT_LIMIT:
        return encoded
    receipt = {'_result_file': ref, '_delivery': (
        'Full JSON saved. Pass a __data_ref__ argument to quantlib_call with path, '
        'pointer (e.g. /NVDA.US), column=close, index=trade_date, transform=pct_change. '
        'Inspect the saved JSON before requesting more data. Only if rows are explicitly sampled/truncated and consecutive bars are needed, fetch max_rows=0 for the bounded window. Read parts/1.txt onward for prose inspection.'
    )}
    metadata = ('ok', 'status', 'module', 'function', 'input_sources', '_provenance',
                '_csv_file', '_csv_error', '_data_layout', '_request_window')
    receipt.update((key, payload[key]) for key in metadata if key in payload)
    if len(json.dumps(receipt, ensure_ascii=False)) > TOOL_RESULT_LIMIT // 2 and '_provenance' in receipt:
        receipt.pop('_provenance')
        receipt['_metadata_location'] = 'Source metadata is in the complete result file.'
    summary = payload.get('_summary')
    if isinstance(summary, dict):
        candidate = {**receipt, '_summary': summary, '_delivery': (
            'Full bars saved at _result_file. _summary contains observed counts, endpoints, '
            'sequence checks, statistics and provenance; it does not assert calendar completeness. '
            'Use that summary directly for a snapshot. Read the artifact for calculations needing '
            'other fields or individual bars; no refetch is needed.'
        )}
        # MCP uses _preview to distinguish receipts from inline results.
        candidate['_preview'] = json.dumps(summary, ensure_ascii=False)[:200]
        metadata = ('_unresolved', '_diagnostics', '_recovery', 'complete')
        candidate.update((key, payload[key]) for key in metadata if key in payload)
        encoded = json.dumps(candidate, ensure_ascii=False)
        if len(encoded) <= TOOL_RESULT_LIMIT:
            return encoded
        receipt['_summary_omitted'] = 'Summary exceeds the tool envelope; read the saved artifact.'
    receipt['_preview'] = _json_outline(payload, TOOL_RESULT_LIMIT // 4)
    encoded = json.dumps(receipt, ensure_ascii=False)
    if len(encoded) > TOOL_RESULT_LIMIT:
        receipt.pop('input_sources', None)
        encoded = json.dumps(receipt, ensure_ascii=False)
    if isinstance(summary, dict):
        encoded = _with_summary_last_rows(receipt, summary, encoded)
    return encoded


def _with_summary_last_rows(receipt: dict, summary: dict, encoded: str) -> str:
    """Keep whole symbol tails in receipt order within the existing envelope."""
    tails = {symbol: item['last_rows'][-2:] for symbol, item in summary.items()
             if isinstance(item, dict) and isinstance(item.get('last_rows'), list) and item['last_rows']}
    if not tails:
        return encoded

    retained: dict = {}
    candidate = {**receipt, '_summary': retained, '_last_rows_omitted': len(tails)}
    initial = json.dumps(candidate, ensure_ascii=False)
    if len(initial) > TOOL_RESULT_LIMIT:
        return encoded
    encoded = initial
    for index, (symbol, rows) in enumerate(tails.items(), start=1):
        retained[symbol] = {'last_rows': rows}
        if index < len(tails):
            candidate['_last_rows_omitted'] = len(tails) - index
        else:
            candidate.pop('_last_rows_omitted')
        attempt = json.dumps(candidate, ensure_ascii=False)
        if len(attempt) > TOOL_RESULT_LIMIT:
            break
        encoded = attempt
    return encoded


def _outline(value, depth: int, width: int):
    if isinstance(value, dict):
        if depth <= 0 or not value:
            return {'type': 'object', 'keys': list(value)[:width]}
        return {'type': 'object', 'fields': {
            key: _outline(item, depth - 1, width) for key, item in list(value.items())[:width]}}
    if isinstance(value, list):
        outline = {'type': 'array', 'length': len(value)}
        if value and depth > 0:
            outline['items'] = _outline(value[0], depth - 1, width)
        return outline
    if isinstance(value, bool):
        return {'type': 'boolean'}
    if isinstance(value, (int, float)):
        return {'type': 'number'}
    return {'type': 'null' if value is None else 'string'}


def _json_outline(value, limit: int) -> dict:
    """Describe a JSON value's shape without any of its values.

    A head+tail text excerpt of a large result splices unrelated records
    (one symbol's first prices beside another's last) into what reads as one
    series. An outline names keys, array lengths and value types only.

    Args:
        value: Parsed JSON value.
        limit: Maximum encoded size of the outline in characters.

    Returns:
        The most detailed outline that fits ``limit``; an object or array is
        described at least by its type and key list or length.
    """
    for depth, width in ((3, 40), (2, 40), (2, 10), (1, 10), (0, 10)):
        outline = _outline(value, depth, width)
        if len(json.dumps(outline, ensure_ascii=False)) <= limit:
            break
    if isinstance(value, dict) and len(value) > width:
        outline['omitted_keys'] = len(value) - width
    return outline


def _write_original(path: Path, content: str, root: Path) -> None:
    """Save immutable content inside the workspace, or refuse a changed path."""
    if not path.resolve().is_relative_to(root):
        raise ValueError('Result artifact escapes workspace')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="") as stream:
            stream.write(content)
    except FileExistsError:
        with path.open(encoding="utf-8", newline="") as stream:
            if stream.read() != content:
                raise ValueError("Existing result artifact was modified")


def save_result_parts(content: str, folder: Path, root: Path) -> list[str]:
    """Save immutable parts that fit through the actual read_file JSON envelope.

    Args:
        content: Complete, already redacted result text.
        folder: Directory for sequentially numbered parts.
        root: Workspace boundary that every file must stay within.

    Returns:
        Paths to the parts in their original order.

    Raises:
        ValueError: The path leaves no room for content in the read envelope,
            a part escapes the workspace, or an existing part's content differs.
        OSError: A part or its directory could not be read or written.
    """
    offset, part_count = 0, 0
    while offset < len(content):
        part = folder / f'{part_count + 1}.txt'
        low, high = 0, min(len(content) - offset, TOOL_RESULT_LIMIT)
        while low < high:
            size = (low + high + 1) // 2
            envelope = json.dumps({'status': 'ok', 'path': str(part),
                                   'content': content[offset:offset + size]}, ensure_ascii=False)
            if len(envelope) <= TOOL_RESULT_LIMIT:
                low = size
            else:
                high = size - 1
        if not low:
            raise ValueError('Artifact path leaves no room for readable content')
        _write_original(part, content[offset:offset + low], root)
        part_count += 1
        offset += low
    return [str(folder / f"{index + 1}.txt") for index in range(part_count)]


def _persist_result_files(
    result: str, root: Path, *, is_json: bool, include_characters: bool = False,
) -> dict:
    digest = hashlib.sha256(result.encode()).hexdigest()
    folder = root / 'tool-results' / digest
    path = folder / ('result.json' if is_json else 'result.txt')
    parts_dir = folder / 'parts'
    _write_original(path, result, root)
    parts = save_result_parts(result, parts_dir, root)
    return {
        'path': str(path), 'sha256': digest, 'format': 'json' if is_json else 'text',
        'relative_path': str(path.relative_to(root)),
        'parts_relative_dir': str(parts_dir.relative_to(root)),
        **({'characters': len(result)} if include_characters else {}),
        'parts_dir': str(parts_dir), 'part_count': len(parts),
    }


_FILE_READ_FIELDS = ('path', 'pointer', 'source_chars', 'source_truncated', 'truncated', 'returned_chars',
                     'total_chars', 'returned_lines', 'total_lines', 'offset', 'char_offset',
                     'next_offset', 'next_char_offset')


def _file_read_receipt(payload) -> dict | None:
    """Say what a saved read_file response holds instead of claiming a complete result."""
    if not (isinstance(payload, dict) and payload.get('status') == 'ok'
            and isinstance(payload.get('path'), str) and isinstance(payload.get('content'), str)):
        return None
    receipt = {key: payload[key] for key in _FILE_READ_FIELDS if key in payload}
    pages = ('_result_file holds this read_file response, not the source file; its pages are '
             'parts_relative_dir + /1.txt through part_count, fragments of the response JSON in order.')
    selection = (f'the JSON value at pointer {payload["pointer"]!r} of the source file at path'
                 if isinstance(payload.get('pointer'), str) else 'the source file at path')
    structure = payload.get('_structure')
    navigation = ''
    if isinstance(structure, dict) and structure.get('path') == payload['path']:
        receipt['_structure'] = structure
        navigation = ' Use the JSON pointers in _structure with read_file on the source path.'
    if not payload.get('truncated'):
        receipt['_delivery'] = f'Its content is the complete text of {selection}. {pages}{navigation}'
        return receipt
    shown, total = payload.get('returned_chars'), payload.get('total_chars')
    if payload.get('offset') or payload.get('char_offset'):
        held = f'{shown} of {total} characters starting at line offset {payload.get("offset", 0)}'
        if payload.get('char_offset'):
            held += f', character offset {payload["char_offset"]}'
    else:
        held = f'the first {shown} of {total} characters' if isinstance(shown, int) else f'part of the {total} characters'
    continuation = ''
    if isinstance(payload.get('next_offset'), int):
        continuation = f' Continue with read_file on path using offset={payload["next_offset"]}'
        if isinstance(payload.get('next_char_offset'), int):
            continuation += f', char_offset={payload["next_char_offset"]}'
        if 'pointer' in receipt:
            continuation += ' and the same pointer'
        continuation += '.'
    receipt['_delivery'] = (
        f'Its content is a partial preview: only {held} of {selection}, which is unchanged. '
        f'{pages} Saving the response did not save the rest of the source.{continuation}{navigation}'
    )
    return receipt


_STATEMENT_METADATA = {
    "SECUCODE", "SECURITY_CODE", "SECURITY_NAME_ABBR", "REPORT_DATE", "REPORT_TYPE",
    "NOTICE_DATE", "UPDATE_DATE", "CURRENCY", "PERIOD_START", "PERIOD_DAYS", "PERIOD_TYPE",
    "FISCAL_YEAR", "FISCAL_PERIOD", "FORM", "ACCESSION", "FILED", "LAST_FILED",
    "period_start", "period_end", "endDate",
}


def deliver_tool_result(
    result: str, run_dir: str | Path | None, registry, *, tool_name: str | None = None,
    arguments: dict | None = None,
) -> str:
    """Keep a large result in full, with a bounded valid JSON receipt.

    Args:
        result: Complete tool result. Credentials are scrubbed before saving.
        run_dir: Current task workspace, if available.
        registry: Actual registry, used to check for a local file reader.
        tool_name: Executed tool. A read_file receipt describes the saved response's
            partial or complete source content and keeps the source path. Statement
            previews are created only after saving the complete page.
        arguments: Original tool arguments, including optional statement preview fields.

    Returns:
        The original bounded result or a receipt naming its full file and readable
        parts. If saving or local reading is unavailable, returns the bounded
        presentation without claiming a file was saved.
    """
    result = redact_tool_result(result)
    fields = (arguments or {}).get("fields") if tool_name == "get_financial_statements" else None
    selected = set(fields) if isinstance(fields, list) and all(isinstance(k, str) for k in fields) else set()
    statements = tool_name == "get_financial_statements" and (bool(selected) or "null" in result)
    if not run_dir or (len(result) <= TOOL_RESULT_LIMIT and not statements):
        return truncate_tool_result(result)
    from src.tools.bash_tool import BashTool
    from src.tools.read_file_tool import ReadFileTool

    try:
        shell = registry.get('bash')
        reader = registry.get('read_file')
        readable = isinstance(getattr(shell, "_tool", shell), BashTool)
        if not readable and isinstance(getattr(reader, "_tool", reader), ReadFileTool):
            readable = True
        if readable:
            safe_run_dir(str(run_dir), roots=registry.policy.file_roots)
    except (AttributeError, KeyError, ValueError):
        readable = False
    if not readable:
        return truncate_tool_result(result)
    try:
        payload = json.loads(result)
        is_json = True
    except (ValueError, TypeError):
        payload = None
        is_json = False
    try:
        # The workspace readers derive from the run itself (read_file and
        # __data_ref__ share session_workspace_for_run), so a later turn of the
        # session reaches it; a run with no owning session keeps its own files.
        workspace = session_workspace_for_run(run_dir, roots=registry.policy.file_roots)
        root = workspace if workspace is not None else Path(run_dir).resolve()
        root.mkdir(parents=True, exist_ok=True)
        ref = _persist_result_files(result, root, is_json=is_json, include_characters=True)
    except (OSError, UnicodeError, ValueError):
        logger.warning('Could not preserve complete tool result', exc_info=True)
        return truncate_tool_result(result)

    if statements and isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        companies = [
            c for c in payload["data"].values() if isinstance(c, dict) and isinstance(c.get("periods"), list)
        ]
        # If any period lacks a requested key, show all reported columns on this page.
        rows = (row for c in companies for row in c["periods"] if isinstance(row, dict))
        if selected and any(not selected.issubset(row) for row in rows):
            selected.clear()
        note = "Null fields omitted from periods. Missing values are unknown, never zero."
        if selected:
            note = "Selected fields as reported. Paging is for older periods only."
        for company in companies:
            for i, row in enumerate(company["periods"]):
                if not isinstance(row, dict):
                    continue
                if selected:
                    preview = {
                        k: v for k, v in row.items()
                        if k in selected or k in _STATEMENT_METADATA or k.startswith("_")
                    }
                else:
                    preview = {k: v for k, v in row.items() if v is not None}
                company["periods"][i] = preview
        compact = json.dumps({
            **payload, "_result_file": {"path": ref["path"]},
            "_delivery": note,
        }, ensure_ascii=False, separators=(",", ":"))
        if len(compact) < len(result) and len(compact) <= TOOL_RESULT_LIMIT:
            return compact
    if len(result) <= TOOL_RESULT_LIMIT:
        return result

    receipt = {
        '_result_file': ref,
        '_delivery': (
            'The complete tool result is saved in this task workspace. Load the JSON '
            'file with a quantlib_call __data_ref__ argument. For read_file, use the exact '
            'parts_relative_dir + /1.txt path relative to your current task workspace, '
            'through part_count in order. Do not refetch data because this preview '
            'is shortened. Source row limits/sampling still apply: inspect the '
            'original result coverage before calculating; saving does not fill missing rows.'
        ),
    }
    file_read = _file_read_receipt(payload) if tool_name == 'read_file' else None
    if file_read:
        receipt.update(file_read)
    if isinstance(payload, dict):
        metadata = ('status', 'ok', '_provenance', '_unresolved', '_diagnostics')
        receipt.update((key, payload[key]) for key in metadata if key in payload)
        # Keep compact calculation bases visible beside the artifact reference.
        for key in ('calculation_basis', 'comparisons', 'expiry_scenarios', 'summary', 'inputs'):
            if key in payload:
                candidate = {**receipt, key: payload[key]}
                if len(json.dumps(candidate, ensure_ascii=False)) <= TOOL_RESULT_LIMIT // 2:
                    receipt[key] = payload[key]
    # Store oversized source metadata in the complete artifact.
    if len(json.dumps(receipt, ensure_ascii=False)) > TOOL_RESULT_LIMIT // 2:
        for key in ('_diagnostics', '_provenance', '_unresolved'):
            receipt.pop(key, None)
        receipt['_metadata_location'] = 'Source metadata is in the complete result file.'
    room = max(0, TOOL_RESULT_LIMIT // 4 - len(json.dumps(receipt, ensure_ascii=False)))
    if is_json:
        receipt['_preview'] = _json_outline(payload, room)
        encoded = json.dumps(receipt, ensure_ascii=False)
        if len(encoded) <= TOOL_RESULT_LIMIT:
            return encoded
        room = 0
    # A text preview inside JSON cannot break the surrounding JSON envelope.
    while room:
        receipt['_preview'] = result[:room // 2] + '\n... preview ...\n' + result[-room // 2:]
        encoded = json.dumps(receipt, ensure_ascii=False)
        if len(encoded) <= TOOL_RESULT_LIMIT:
            return encoded
        room //= 2
    receipt.pop('_preview', None)
    encoded = json.dumps(receipt, ensure_ascii=False)
    return encoded if len(encoded) <= TOOL_RESULT_LIMIT else truncate_tool_result(result)
