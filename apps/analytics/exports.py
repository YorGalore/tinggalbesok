"""Mention data export (FR-20): CSV and XLSX with a configurable row cap and
server-side batched retrieval so an ad-hoc export can never issue one unbounded
query or return more than the cap (FR-20.3).
"""
import csv
from io import BytesIO, StringIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell

MAX_ROWS_DEFAULT = 10000
BATCH_SIZE = 100

COLUMNS = [
    ("id", "mention_id"),
    ("platform__display_name", "platform"),
    ("author_handle", "author"),
    ("sentiment", "sentiment"),
    ("emotion", "emotion"),
    ("posted_at", "posted_at"),
    ("engagement_count", "engagement"),
    ("matched_keyword", "matched_keyword"),
    ("source_url", "source_url"),
    ("content_snippet", "content"),
    # F-08: provenance travels with the file. These four are columns on Mention
    # (not joins), so the batched values() query already carries them and the
    # export stays at one query per batch. A row collected before this stage
    # existed has empty collector/collected_at/checksum, and that empty cell is
    # the honest value — the reader must not mistake it for a real one.
    ("collector", "collector"),
    ("collected_at", "collected_at"),
    ("payload_checksum", "payload_checksum"),
    ("source_identity", "source_identity"),
]
HEADERS = [label for _field, label in COLUMNS]
_FIELDS = [field for field, _label in COLUMNS]


def iter_export_rows(queryset, max_rows=MAX_ROWS_DEFAULT, batch_size=BATCH_SIZE):
    """Yield up to ``max_rows`` rows, fetched from the database in slices of
    ``batch_size`` (never a single unbounded query)."""
    queryset = queryset.order_by("id")
    fetched = 0
    while fetched < max_rows:
        remaining = max_rows - fetched
        window = min(batch_size, remaining)
        batch = list(queryset.values(*_FIELDS)[fetched:fetched + window])
        if not batch:
            break
        for item in batch:
            yield [_stringify(item[field]) for field in _FIELDS]
        fetched += len(batch)
        if len(batch) < window:
            break


def _stringify(value):
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _csv_text(value):
    # CSV has no cell types. Quoting a field alone does not stop a spreadsheet
    # from interpreting the contents as a formula when it opens the file.
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n"))
        or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))
    ):
        return "'" + value
    return value


def rows_to_csv(rows):
    buffer = StringIO()
    writer = csv.writer(buffer)
    writer.writerow(HEADERS)
    yield buffer.getvalue()
    buffer.seek(0)
    buffer.truncate(0)
    for row in rows:
        writer.writerow(_csv_text(value) for value in row)
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)


def rows_to_xlsx(rows):
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("mentions")
    sheet.append(HEADERS)
    for row in rows:
        cells = []
        for value in row:
            if isinstance(value, str):
                cell = WriteOnlyCell(sheet, value=value)
                cell.data_type = "s"
                cells.append(cell)
            else:
                cells.append(value)
        sheet.append(cells)
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()
