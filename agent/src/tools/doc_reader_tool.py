"""Universal document reader: dispatches by file extension.

Supported formats:
  - PDF (.pdf) — pypdfium2 + OCR fallback for image pages
  - Word (.docx) — python-docx (paragraphs + table cells)
  - Excel (.xlsx/.xls) — pandas preview, all sheets
  - PowerPoint (.pptx) — python-pptx (slide text)
  - Images (.png/.jpg/.jpeg/.gif/.bmp/.webp/.tiff) — OCR
  - Plain text (.txt/.md/.log/.json/.yaml/.yml/.toml/.ini/.cfg/.csv/.tsv/
                .html/.xml/.rst/.sql/.sh and common source-code extensions)

All handlers return the same JSON envelope: status, file, format, char_count,
truncated, text. PDF/Excel add format-specific metadata (pages, sheets, ...).
"""

from __future__ import annotations

from src.tools.tool_errors import status_error
from src.tools.path_utils import FileRoots

import json
import zipfile
from pathlib import Path
from typing import Any, Callable

from src.kernel.progress import emit_progress
from src.agent.tools import BaseTool, FileBoundTool
from src.security.scanner import with_security_warnings
from src.tools.ocr import get_ocr_engine, get_ocr_install_hint
from src.tools.path_utils import safe_document_path

_MAX_CHARS = 15000
_MIN_TEXT_PER_PAGE = 50
_MAX_DOCUMENT_BYTES = 50 * 1024 * 1024  # 50 MB on-disk cap
_MAX_TEXT_READ_BYTES = 5 * 1024 * 1024  # 5 MB plain-text read cap
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB OOXML ZIP cap
_MAX_ARCHIVE_MEMBERS = 2000
_MAX_PDF_PAGES = 200
_MAX_EXCEL_SHEETS = 50
_MAX_EXCEL_ROWS = 10_000
_MAX_IMAGE_PIXELS = 25_000_000
_ENCODING_FALLBACK = ("utf-8", "utf-8-sig", "gbk", "gb2312", "big5", "latin-1")

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tiff", ".tif"}
_TEXT_EXTS = {
    # docs / structured
    ".txt", ".md", ".log", ".rst",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env",
    ".csv", ".tsv", ".html", ".htm", ".xml",
    # source code (best-effort, LLM can read raw)
    ".py", ".pyi", ".js", ".jsx", ".ts", ".tsx",
    ".go", ".rs", ".java", ".kt", ".swift",
    ".c", ".h", ".cpp", ".hpp", ".cc",
    ".rb", ".php", ".pl", ".lua",
    ".sh", ".bash", ".zsh", ".ps1", ".bat",
    ".sql", ".r", ".m",
    ".dockerfile", ".makefile", ".cmake",
}


_cached_ocr_engine = None
_cached_ocr_checked = False


def _err(msg: str) -> str:
    return status_error(msg)


def _get_ocr():
    """Return the configured OCR engine (cached), or None."""
    global _cached_ocr_engine, _cached_ocr_checked
    if not _cached_ocr_checked:
        _cached_ocr_engine = get_ocr_engine()
        _cached_ocr_checked = True
    return _cached_ocr_engine


def _ocr_available() -> bool:
    return _get_ocr() is not None


def _ocr_image_array(img) -> str:
    """Run OCR on a numpy image via the pluggable engine."""
    engine = _get_ocr()
    if engine is None:
        return ""
    return engine.recognize(img)


# ---------------- shared helpers ----------------


def _truncate(text: str) -> tuple[str, bool]:
    """Clip to _MAX_CHARS, return (text, was_truncated)."""
    if len(text) <= _MAX_CHARS:
        return text, False
    return text[:_MAX_CHARS] + f"\n\n... (truncated, total {len(text)} chars)", True


def _envelope(path: Path, fmt: str, text: str, **extra: Any) -> str:
    """Build the standard JSON response."""
    body, truncated = _truncate(text)
    payload: dict[str, Any] = {
        "status": "ok",
        "file": path.name,
        "format": fmt,
        "char_count": len(text),
        "truncated": truncated,
        "text": body,
    }
    payload.update(extra)
    payload = with_security_warnings(payload, fields=("text",))
    return json.dumps(payload, ensure_ascii=False)


def _check_zip_archive_bounds(path: Path) -> str | None:
    """Reject ZIP-backed Office files whose member count or uncompressed size exceeds caps."""
    if not zipfile.is_zipfile(path):
        return None
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ARCHIVE_MEMBERS:
                return _err(
                    f"Document archive has too many entries ({len(infos)} > {_MAX_ARCHIVE_MEMBERS})"
                )
            total_uncompressed = 0
            for info in infos:
                total_uncompressed += max(0, info.file_size)
                if total_uncompressed > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                    return _err(
                        "Document archive uncompressed size exceeds limit "
                        f"({_MAX_ARCHIVE_UNCOMPRESSED_BYTES // (1024 * 1024)} MB)"
                    )
    except zipfile.BadZipFile:
        return None
    return None


# ---------------- PDF ----------------

def _parse_pages(pages_str: str, total: int) -> list[int]:
    """Parse '1-10' / '5' / '1,3,5-8' into zero-based indices."""
    # Word/LLM paste often uses en/em/minus dashes; treat as ASCII hyphen.
    pages_str = (
        pages_str.replace("\u2013", "-")
        .replace("\u2014", "-")
        .replace("\u2212", "-")
    )
    out: list[int] = []
    for part in pages_str.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            start_1 = int(start.strip())
            end_1 = int(end.strip())
            # Mirror alpha_bench_tool._parse_period: reject inverted ranges.
            if start_1 > end_1:
                raise ValueError(f"inverted page range: {part!r}")
            s = max(start_1 - 1, 0)
            e = min(end_1, total)
            out.extend(range(s, e))
        elif part.isdigit():
            out.append(int(part) - 1)
    return sorted(set(out))


def _read_pdf(path: Path, pages: str, min_text_per_page: int = _MIN_TEXT_PER_PAGE) -> str:
    """Extract PDF text; OCR pages with too little text."""
    try:
        import pypdfium2 as pdfium  # type: ignore
    except ImportError:
        return _err("pypdfium2 not installed; cannot read PDF")

    doc = pdfium.PdfDocument(str(path))
    try:
        total_pages = len(doc)
        targets = _parse_pages(pages, total_pages) if pages.strip() else list(range(total_pages))
        pages_truncated = False
        if len(targets) > _MAX_PDF_PAGES:
            targets = targets[:_MAX_PDF_PAGES]
            pages_truncated = True
        total_targets = len(targets)
        chunks: list[str] = []
        ocr_pages = 0
        ocr_attempted_pages = 0  # pages where OCR ran but returned empty
        skipped_pages = 0
        native_text_without_ocr = False
        qualified_native_pages = 0
        for idx, i in enumerate(targets, start=1):
            if not 0 <= i < total_pages:
                continue
            page = doc[i]
            text = page.get_textpage().get_text_range().strip()
            if len(text) >= min_text_per_page:
                qualified_native_pages += 1
                chunks.append(f"--- Page {i + 1} ---\n{text}")
                emit_progress(
                    "reading_pdf",
                    current=idx,
                    total=total_targets,
                    message=f"page {i + 1}/{total_pages}",
                )
                continue
            if not _ocr_available():
                if text:
                    # Enrich an accepted mixed document with available text;
                    # the qualifying-page gate below preserves OCR refusal.
                    chunks.append(f"--- Page {i + 1} ---\n{text}")
                    native_text_without_ocr = True
                else:
                    skipped_pages += 1
                emit_progress(
                    "reading_pdf",
                    current=idx,
                    total=total_targets,
                    message=(
                        f"page {i + 1}/{total_pages} (native text only: no OCR)"
                        if text
                        else f"page {i + 1}/{total_pages} (skipped: no OCR)"
                    ),
                )
                continue
            bitmap = page.render(scale=300 / 72)
            img = bitmap.to_numpy()
            ocr_text = _ocr_image_array(img)
            if ocr_text.strip():
                chunks.append(f"--- Page {i + 1} [OCR] ---\n{ocr_text}")
                ocr_pages += 1
            elif text:
                # OCR empty but page had some (sub-threshold) native text
                chunks.append(f"--- Page {i + 1} ---\n{text}")
                ocr_attempted_pages += 1
            else:
                # OCR attempted, returned empty, no native text either
                ocr_attempted_pages += 1
            emit_progress(
                "reading_pdf",
                current=idx,
                total=total_targets,
                message=f"page {i + 1}/{total_pages} (OCR)" if ocr_text.strip() else f"page {i + 1}/{total_pages}",
            )
        full = "\n\n".join(chunks)
        if not full and skipped_pages > 0:
            engine = _get_ocr()
            hint = get_ocr_install_hint(engine)
            return _err(
                f"All {total_pages} page(s) are scanned/image pages with no "
                f"extractable text, and no OCR engine is available. {hint}"
            )
        engine = _get_ocr()
        if native_text_without_ocr and not qualified_native_pages and not ocr_pages:
            hint = get_ocr_install_hint(engine)
            return _err(
                "Selected PDF pages contain only native text below "
                f"min_text_per_page ({min_text_per_page}), and no OCR engine "
                f"is available. {hint}"
            )

        # Compute OCR quality metrics
        pages_read = len(targets)
        text_density = len(full) / max(pages_read, 1)

        if ocr_pages == 0:
            if ocr_attempted_pages > 0:
                # OCR was attempted but returned no usable text
                quality_flag = "degraded"
            elif skipped_pages or native_text_without_ocr:
                quality_flag = "no_ocr_engine"
            else:
                quality_flag = "no_ocr_needed"
        elif skipped_pages > 0 or ocr_attempted_pages > 0:
            quality_flag = "degraded"
        else:
            quality_flag = "good"

        ocr_quality = {
            "ocr_pages": ocr_pages,
            "text_density": round(text_density, 1),
            "quality_flag": quality_flag,
        }

        extra_meta: dict[str, Any] = {
            "total_pages": total_pages,
            "pages_read": len(targets),
            "ocr_pages": ocr_pages,
            "skipped_pages": skipped_pages,
            "ocr_engine": engine.name if engine else None,
            "ocr_quality": ocr_quality,
        }
        if pages_truncated:
            extra_meta["pages_truncated"] = True
        return _envelope(path, "pdf", full, **extra_meta)
    finally:
        doc.close()


# ---------------- DOCX ----------------

def _read_docx(path: Path) -> str:
    bound_err = _check_zip_archive_bounds(path)
    if bound_err is not None:
        return bound_err
    try:
        import docx  # type: ignore
        from docx.text.paragraph import Paragraph
    except ImportError:
        return _err("python-docx not installed; run: pip install python-docx")

    doc = docx.Document(str(path))
    parts: list[str] = []
    table_count = 0
    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            if block.text.strip():
                parts.append(block.text)
        else:
            table_count += 1
            parts.append(f"\n--- Table {table_count} ---")
            for row in block.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                parts.append(" | ".join(cells))
    return _envelope(path, "docx", "\n".join(parts), paragraphs=len(doc.paragraphs), tables=len(doc.tables))


# ---------------- Excel ----------------

def _read_excel(path: Path) -> str:
    bound_err = _check_zip_archive_bounds(path)
    if bound_err is not None:
        return bound_err
    try:
        import pandas as pd  # type: ignore
    except ImportError:
        return _err("pandas not installed; cannot read Excel")

    xls = pd.ExcelFile(path)
    parts: list[str] = []
    sheet_info: list[dict[str, Any]] = []
    sheet_names = xls.sheet_names[:_MAX_EXCEL_SHEETS]
    total_sheets = len(sheet_names)
    for idx, name in enumerate(sheet_names, start=1):
        emit_progress(
            "reading_excel",
            current=idx,
            total=total_sheets,
            message=f"sheet {name}",
        )
        df = xls.parse(
            name,
            dtype=str,
            keep_default_na=False,
            na_values=[""],
            nrows=_MAX_EXCEL_ROWS,
        )
        preview = df.head(100).to_string(index=False)
        parts.append(f"--- Sheet: {name} ({len(df)} rows × {len(df.columns)} cols) ---\n{preview}")
        sheet_info.append({"name": name, "rows": len(df), "cols": len(df.columns)})
    return _envelope(path, "excel", "\n\n".join(parts), sheets=sheet_info)


# ---------------- PPTX ----------------

def _read_pptx(path: Path) -> str:
    bound_err = _check_zip_archive_bounds(path)
    if bound_err is not None:
        return bound_err
    try:
        from pptx import Presentation  # type: ignore
        from pptx.enum.shapes import MSO_SHAPE_TYPE
    except ImportError:
        return _err("python-pptx not installed; run: pip install python-pptx")

    prs = Presentation(str(path))
    parts: list[str] = []
    def append_shapes(shapes) -> None:
        """Append native text once in the existing shape-tree order."""
        for shape in shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
                append_shapes(shape.shapes)
            elif shape.has_table:
                for row in shape.table.rows:
                    cells = [
                        cell.text.strip().replace("\n", " ")
                        for cell in row.cells
                        if not cell.is_spanned
                    ]
                    if any(cells):
                        parts.append(" | ".join(cells))
            elif shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    line = "".join(run.text for run in para.runs).strip()
                    if line:
                        parts.append(line)

    for idx, slide in enumerate(prs.slides, start=1):
        parts.append(f"--- Slide {idx} ---")
        append_shapes(slide.shapes)
    return _envelope(path, "pptx", "\n".join(parts), slides=len(prs.slides))


# ---------------- Image OCR ----------------

def _read_image(path: Path) -> str:
    try:
        import numpy as np  # type: ignore
        from PIL import Image  # type: ignore
    except ImportError:
        return _err("Pillow + numpy required for image OCR")

    try:
        with Image.open(path) as opened:
            if opened.width * opened.height > _MAX_IMAGE_PIXELS:
                return _err(
                    f"Image dimensions exceed limit ({opened.width}x{opened.height} > {_MAX_IMAGE_PIXELS} pixels)"
                )
            img = np.array(opened.convert("RGB"))
    except Exception as exc:
        return _err(f"Failed to open image: {exc}")

    if not _ocr_available():
        engine = _get_ocr()
        hint = get_ocr_install_hint(engine)
        return _err(
            f"This image requires OCR to extract text, but no OCR engine is "
            f"available. {hint}"
        )

    text = _ocr_image_array(img)
    engine = _get_ocr()
    if not text.strip():
        ocr_quality = {
            "ocr_pages": 0,
            "text_density": 0.0,
            "quality_flag": "degraded",
        }
        return _envelope(
            path, "image", "",
            ocr_engine=engine.name if engine else None,
            ocr_quality=ocr_quality,
            note="OCR returned no text (empty or unreadable image)",
        )
    # Image = 1 page; text_density is total chars (matches PDF chars/page).
    ocr_quality = {
        "ocr_pages": 1,
        "text_density": float(len(text)),  # single page; no division needed
        "quality_flag": "good",
    }
    return _envelope(
        path, "image", text,
        ocr_engine=engine.name if engine else None,
        ocr_quality=ocr_quality,
    )


# ---------------- Plain text ----------------

def _read_text(path: Path) -> str:
    """Read a text-like file with encoding fallback (bounded to _MAX_TEXT_READ_BYTES)."""
    with path.open("rb") as handle:
        data = handle.read(_MAX_TEXT_READ_BYTES + 1)
    if len(data) > _MAX_TEXT_READ_BYTES:
        return _err(
            f"Text file exceeds maximum supported size ({_MAX_TEXT_READ_BYTES // (1024 * 1024)} MB)"
        )
    # UTF-16 with BOM (Notepad "Unicode", Excel Unicode Text) before latin-1:
    # latin-1 never raises, so BOM+NUL bytes become mojibake without this.
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            decoded = data.decode("utf-16")
            return _envelope(path, "text", decoded, encoding="utf-16", size=len(data))
        except UnicodeDecodeError:
            pass
    last_err: Exception | None = None
    for enc in _ENCODING_FALLBACK:
        try:
            decoded = data.decode(enc)
            return _envelope(path, "text", decoded, encoding=enc, size=len(data))
        except UnicodeDecodeError as exc:
            last_err = exc
    return _err(f"Failed to decode file with any of {_ENCODING_FALLBACK}: {last_err}")


# ---------------- Dispatcher ----------------

_HANDLERS: dict[str, Callable[[Path], str]] = {
    ".docx": _read_docx,
    ".xlsx": _read_excel,
    ".xls": _read_excel,
    ".pptx": _read_pptx,
}


def read_document(file_path: str, pages: str = "", min_text_per_page: int = _MIN_TEXT_PER_PAGE, *, roots: FileRoots) -> str:
    """Read any supported document; dispatch by extension.

    Args:
        file_path: Absolute path to the file.
        pages: Only used for PDF — e.g. "1-10", "5", "1,3,5-8"; empty = all.
        min_text_per_page: Minimum text chars to consider a page as text-extracted
            (below this threshold triggers OCR for PDFs). Default 50.

    Returns:
        JSON envelope: status, file, format, char_count, truncated, text,
        plus format-specific metadata (total_pages, sheets, etc.).
    """
    try:
        path = safe_document_path(file_path, roots=roots)
    except ValueError as exc:
        return _err(str(exc))
    if not path.exists():
        return _err(f"File not found: {file_path}")
    if not path.is_file():
        return _err(f"Not a file: {file_path}")
    file_size = path.stat().st_size
    if file_size > _MAX_DOCUMENT_BYTES:
        return _err(
            f"File exceeds maximum supported size ({_MAX_DOCUMENT_BYTES // (1024 * 1024)} MB)"
        )

    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            return _read_pdf(path, pages, min_text_per_page=min_text_per_page)
        if ext in _HANDLERS:
            return _HANDLERS[ext](path)
        if ext in _IMAGE_EXTS:
            return _read_image(path)
        if ext in _TEXT_EXTS or ext == "":
            return _read_text(path)
        # Unknown extension: best-effort text read
        return _read_text(path)
    except Exception as exc:
        return _err(f"{type(exc).__name__}: {exc}")


class DocReaderTool(FileBoundTool, BaseTool):
    """Universal document reader — PDF/Word/Excel/PowerPoint/images/text."""

    name = "read_document"
    background_safe = True
    description = (
        "Read a document of any common format: PDF, Word (.docx), Excel "
        "(.xlsx/.xls), PowerPoint (.pptx), images (OCR), or plain text "
        "(txt/md/json/yaml/csv/html/code files). Returns extracted text in "
        "a unified JSON envelope. For PDFs, accepts an optional `pages` range."
    )
    catalog_summary = "Extract text from a PDF, Word, Excel, PowerPoint, image (OCR) or plain-text file as a JSON envelope."
    parameters = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Absolute file path or the uploads/<name> handle returned by upload.",
            },
            "pages": {
                "type": "string",
                "description": "PDF only: page range (e.g. '1-10', '5', '1,3,5-8'). Ignored for other formats.",
                "default": "",
            },
            "min_text_per_page": {
                "type": "integer",
                "description": "PDF only: minimum text chars per page before OCR is triggered. Default 50.",
                "default": 50,
            },
        },
        "required": ["file_path"],
    }
    repeatable = True

    def execute(self, **kwargs: Any) -> str:
        file_path = kwargs.get("file_path")
        if not isinstance(file_path, str) or not file_path.strip():
            return _err("file_path is required: pass the uploaded uploads/<name> handle or an absolute file path.")
        return read_document(
            file_path,
            kwargs.get("pages", ""),
            min_text_per_page=kwargs.get("min_text_per_page", _MIN_TEXT_PER_PAGE),
            roots=self.roots,
        )
