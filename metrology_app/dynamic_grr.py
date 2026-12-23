"""Evaluate Dynamic measurements with a local, formula-preserving Excel template."""

from base64 import b64encode
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import json
from math import isfinite
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock, Thread

from . import settings


CYCLE_COUNT = 9
DIE_COUNT = 13
INPUT_ROWS = (12, 13, 14, 18, 19, 20, 24, 25, 26)
RESULT_RANGE = "M96:R98"
_EXCEL_LOCK = Lock()
_EXCEL_USERS_LOCK = Lock()
_EXCEL_TIMEOUT = 60
_excel_users = 0
_warm_excel = None


class ExcelPrewarm:
    """Keep a private Excel session ready while a Dynamic window is open."""

    def __init__(self):
        global _excel_users
        self._closed = False
        with _EXCEL_USERS_LOCK:
            _excel_users += 1
            if _excel_users == 1:
                Thread(target=_sync_warm_excel, daemon=True).start()

    def close(self):
        global _excel_users
        with _EXCEL_USERS_LOCK:
            if self._closed:
                return
            self._closed = True
            _excel_users -= 1
            if not _excel_users:
                Thread(target=_sync_warm_excel, daemon=True).start()


def _sync_warm_excel():
    global _warm_excel
    with _EXCEL_LOCK:
        with _EXCEL_USERS_LOCK:
            wanted = bool(_excel_users)
        if wanted and _warm_excel is None:
            try:
                _warm_excel = _start_excel(prewarm=True)
            except OSError:
                # Opening Dynamic is valid without Excel. Report an error on actual use.
                pass
        elif not wanted and _warm_excel is not None:
            _warm_excel.close()
            _warm_excel = None


def template_path():
    directory = settings.SETTINGS_PATH.parent
    if directory == settings.APP_DIRECTORY:
        directory = settings.APPLICATION_ROOT
    return directory / "grr_template.xlsx"


def cached_template_path():
    target = template_path()
    if target.is_file():
        return target
    legacy = settings.SETTINGS_PATH.with_name(target.name)
    return legacy if legacy.is_file() else target


def input_values(pivot, *, cycles=None, dies=None):
    """Read the leading Cycle 脳 Die measurements in the Dynamic table's order."""
    cycles = [label for label in pivot.index if label != "3 Sigma"] if cycles is None else cycles
    dies = pivot.columns if dies is None else dies
    selection = pivot.reindex(index=list(cycles)[:CYCLE_COUNT], columns=list(dies)[:DIE_COUNT])
    return _validated_values(selection.to_numpy())


def _validated_values(values):
    if len(values) != CYCLE_COUNT or any(len(row) != DIE_COUNT for row in values):
        raise ValueError("GRR requires at least 9 cycles and 13 dies.")
    matrix = tuple(tuple(float(value) for value in row) for row in values)
    if any(not isfinite(value) for row in matrix for value in row):
        raise ValueError("GRR requires a finite measurement in every cell of the first 9 cycles and 13 dies.")
    return matrix


@dataclass(frozen=True)
class GrrRequest:
    template: Path
    stamp: tuple[int, int]
    parameters: tuple[tuple[str, tuple[tuple[float, ...], ...]], ...]


@dataclass(frozen=True)
class GrrReport:
    results: tuple[tuple[str, str], ...]
    content: bytes


def _stamp(path):
    metadata = path.stat()
    return metadata.st_mtime_ns, metadata.st_size


def request(parameters, template=None):
    path = Path(template) if template is not None else cached_template_path()
    inputs = tuple((str(name), _validated_values(values)) for name, values in parameters)
    if not inputs:
        raise ValueError("No selected Dynamic parameters have complete GRR measurements.")
    return GrrRequest(path, _stamp(path), inputs)


def _grr_sheet(path):
    from openpyxl import load_workbook

    book = load_workbook(path, keep_links=False)
    try:
        matches = [sheet.title for sheet in book.worksheets
                   if any(str(region) == RESULT_RANGE for region in sheet.merged_cells.ranges)]
        if len(matches) != 1:
            raise ValueError(f"The GRR template must have exactly one worksheet with merged {RESULT_RANGE}.")
        return matches[0], tuple(book.sheetnames)
    finally:
        book.close()


def load_template(source):
    """Read and validate one snapshot of the selected master."""
    source = Path(source)
    if source.suffix.lower() != ".xlsx":
        raise ValueError("Select an Excel .xlsx GRR template.")
    content = source.read_bytes()
    _grr_sheet(BytesIO(content))
    return source, content


def install_loaded_template(template, destination=None):
    source, content = template
    destination = Path(destination) if destination is not None else template_path()
    if source.resolve() != destination.resolve():
        destination.parent.mkdir(parents=True, exist_ok=True)
        write_report(destination, content)


def install_template(source, destination=None):
    """Validate and atomically replace the cached master."""
    install_loaded_template(load_template(source), destination)


def write_report(target, content, *, before_replace=None):
    """Publish a complete Excel file, without generating a backup."""
    target = Path(target)
    temporary = NamedTemporaryFile(dir=target.parent, prefix=".grr-", suffix=".xlsx", delete=False)
    try:
        with temporary:
            temporary.write(content)
        if before_replace is not None:
            before_replace()
        os.replace(temporary.name, target)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def evaluate(job):
    # Serialize Excel instances and reuse the report when Save follows a preview.
    with _EXCEL_LOCK:
        return _evaluate(job)


def parameter_sheets(parameters, reserved):
    used = {name.casefold() for name in reserved}
    for name, stage_suffix, values in parameters:
        base = re.sub(r"[][\\/:*?]", "_", name).strip(" '") or "Parameter"
        number = 1
        while True:
            suffix = ("_GRR" if number == 1 else f"_{number}_GRR") + stage_suffix
            label = base.encode("utf-16-le")[:2 * (31 - len(suffix))].decode("utf-16-le", errors="ignore")
            sheet = label + suffix
            if sheet.casefold() not in used:
                used.add(sheet.casefold())
                yield sheet, values
                break
            number += 1


def saved_ratings(path, parameters):
    """Reuse only cached Excel ratings whose input cells still match the pivot."""
    try:
        sheets = _saved_inputs(path, _stamp(path))
    except Exception:
        # A missing, locked or invalid companion file must not block Dynamic.
        return {}
    results = {}
    for sheet, (name, values) in parameter_sheets(
            ((name, "", (name, values)) for name, values in parameters.items()), ()):
        if sheet in sheets and sheets[sheet][0] == values:
            results[name] = sheets[sheet][1]
    return results


@lru_cache(maxsize=2)
def _saved_inputs(path, stamp):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        results = {}
        for sheet in book:
            if not sheet.title.endswith("_GRR"):
                continue
            rows = list(sheet.iter_rows(min_row=1, max_row=96, min_col=4, max_col=16, values_only=True))
            grade = rows[95][9]  # M96
            if isinstance(grade, str) and grade.strip() and not grade.startswith("#"):
                results[sheet.title] = (tuple(rows[i - 1] for i in INPUT_ROWS), grade.strip())
        return results
    finally:
        book.close()


@lru_cache(maxsize=4)
def _evaluate(job):
    with TemporaryDirectory(prefix="metrology-grr-") as directory:
        copy = Path(directory) / "report.xlsx"
        shutil.copyfile(job.template, copy)
        if _stamp(job.template) != job.stamp:
            raise ValueError("The GRR template changed. Evaluate the current template again.")
        sheet_name, all_sheets = _grr_sheet(copy)
        source = None
        if len(job.parameters) > 1:
            source = Path(directory) / "master.xlsx"
            shutil.copyfile(copy, source)
        batches = [
            {
                "name": name,
                "blocks": [
                    {"address": f"D{INPUT_ROWS[index]}:P{INPUT_ROWS[index + 2]}",
                     "values": matrix[index:index + 3]}
                    for index in range(0, CYCLE_COUNT, 3)
                ],
            }
            for name, matrix in parameter_sheets(((name, "", matrix) for name, matrix in job.parameters), all_sheets)
        ]
        ratings = _excel_recalculate(copy, source, sheet_name, batches)
        return GrrReport(
            tuple((name, rating) for (name, _), rating in zip(job.parameters, ratings, strict=True)),
            copy.read_bytes(),
        )


def prepare_excel_reports(book):
    """Register selectable GRR sheets and their Dynamic dependencies before export."""
    reports = (sheet._grr_inputs for sheet in book if hasattr(sheet, "_grr_inputs"))
    parameters = ((name, suffix, (job, formulas)) for job, suffix, references in reports
                  for name, formulas in references)
    for title, (job, formulas) in parameter_sheets(parameters, book.sheetnames):
        sheet = book.create_sheet(title)
        sheet["A1"] = formulas[0][0]
        sheet._grr_export = job, formulas


def take_excel_reports(book):
    """Remove planning placeholders before Excel opens the temporary file."""
    reports = []
    active = book.active
    before = None
    for sheet in reversed(list(book)):
        if not hasattr(sheet, "_grr_export"):
            before = sheet.title
            continue
        if sheet.sheet_state == "visible":
            reports.append((sheet.title, *sheet._grr_export, before))
        book.remove(sheet)
    if not reports:
        return []
    # GRR-only exports depend on a hidden Dynamic sheet. Excel and openpyxl
    # require one visible sheet until the first template copy is in place.
    visible = next((sheet for sheet in book if sheet.sheet_state == "visible"), None)
    hide = None
    if visible is None:
        visible = book.worksheets[0]
        hide = visible.title
        visible.sheet_state = "visible"
    book.active = active if active in book.worksheets else visible
    return [(title, job, formulas, {"before": anchor, "opening": active.title if active else reports[-1][0],
                                   "hide": hide})
            for title, job, formulas, anchor in reversed(reports)]


def append_excel_reports(path, reports):
    """Add native template copies with formulas linked to the exported Dynamic tables."""
    _, job, _formulas, _placement = reports[0]
    if any((other.template, other.stamp) != (job.template, job.stamp) for _, other, _, _ in reports):
        raise ValueError("The GRR template changed during export. Export the workbook again.")
    with TemporaryDirectory(prefix="metrology-grr-export-") as directory:
        master = Path(directory) / "master.xlsx"
        shutil.copyfile(job.template, master)
        if _stamp(job.template) != job.stamp:
            raise ValueError("The GRR template changed during export. Export the workbook again.")
        sheet_name, _template_names = _grr_sheet(master)
        batches = [
            {"name": label, **placement, "blocks": [
                {"address": f"D{INPUT_ROWS[index]}:P{INPUT_ROWS[index + 2]}",
                 "formulas": formulas[index:index + 3]}
                for index in range(0, CYCLE_COUNT, 3)]}
            for label, _, formulas, placement in reports
        ]
        with _EXCEL_LOCK:
            _excel_recalculate(path, master, sheet_name, batches, merge=True)


_EXCEL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Invoke-GrrCalculation($excel, $books, $request) {
    $book = $null
    $source = $null
    $sheets = $null
    $masterSheets = $null
    $sheet = $null
    $cell = $null
    $after = $null
    $openingSheetName = $null
    try {
        $book = $books.Open([string]$request.path, 0, $false)
        $excel.Calculation = -4135
        $excel.CalculateBeforeSave = $false
        $sheets = $book.Sheets
        if ($request.source) {
            $source = $books.Open([string]$request.source, 0, $true)
            $masterSheets = $source.Sheets
        }
        if ($request.merge) {
            $openingSheetName = [string]$request.batches[0].opening
            $sheet = $masterSheets.Item([string]$request.sheet)
        } else {
            $sheet = $sheets.Item([string]$request.sheet)
        }
        $sheetIndex = $sheet.Index
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($sheet)
        $sheet = $null
        $parameterNames = @()
        foreach ($batch in $request.batches) {
            if (-not $request.merge -and $parameterNames.Count -eq 0) {
                $sheet = $sheets.Item([string]$request.sheet)
            } else {
                # Copy the whole group so cross-sheet formulas follow their own measurements.
                if ($request.merge -and $batch.before) {
                    $after = $sheets.Item([string]$batch.before)
                    $insertAt = [int]$after.Index - 1
                    [void]$masterSheets.Copy($after)
                } else {
                    if ($request.merge) {
                        $after = $sheets.Item($sheets.Count)
                    } else {
                        $after = $sheets.Item($parameterNames[-1])
                    }
                    $insertAt = [int]$after.Index
                    [void]$masterSheets.Copy([System.Type]::Missing, $after)
                }
                $sheet = $sheets.Item($insertAt + $sheetIndex)
                $sheet.Visible = -1
                for ($offset = 1; $offset -le $masterSheets.Count; $offset++) {
                    if ($offset -ne $sheetIndex) {
                        $helper = $sheets.Item($insertAt + $offset)
                        $helper.Visible = 0
                        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($helper)
                    }
                }
                [void][Runtime.InteropServices.Marshal]::ReleaseComObject($after)
                $after = $null
            }
            $sheet.Name = [string]$batch.name
            $sheet.Visible = -1
            $sheet.Tab.ColorIndex = -4142
            $parameterNames += [string]$batch.name
            foreach ($block in $batch.blocks) {
                $inputRows = $block.values
                if ($request.merge) { $inputRows = $block.formulas }
                $rowCount = $inputRows.Count
                $columnCount = $inputRows[0].Count
                $values = [object[,]]::new($rowCount, $columnCount)
                for ($row = 0; $row -lt $rowCount; $row++) {
                    for ($column = 0; $column -lt $columnCount; $column++) {
                        if ($request.merge) {
                            $values[$row, $column] = [string]$inputRows[$row][$column]
                        } else {
                            $values[$row, $column] = [double]$inputRows[$row][$column]
                        }
                    }
                }
                $cell = $sheet.Range([string]$block.address)
                if ($request.merge) { $cell.Formula = $values } else { $cell.Value2 = $values }
                [void][Runtime.InteropServices.Marshal]::ReleaseComObject($cell)
                $cell = $null
            }
            [void][Runtime.InteropServices.Marshal]::ReleaseComObject($sheet)
            $sheet = $null
        }
        [void]$excel.CalculateFull()
        $excel.Calculation = -4105
        $ratings = @()
        foreach ($name in $parameterNames) {
            $sheet = $sheets.Item($name)
            $cell = $sheet.Range('M96')
            $value = $cell.Value2
            if ($value -isnot [string] -or [string]::IsNullOrWhiteSpace($value)) {
                throw "The GRR formula at $name!M96 did not return an evaluation label."
            }
            $ratings += $value
            [void][Runtime.InteropServices.Marshal]::ReleaseComObject($cell)
            $cell = $null
            [void][Runtime.InteropServices.Marshal]::ReleaseComObject($sheet)
            $sheet = $null
        }
        if ($openingSheetName) { [void]$sheets.Item($openingSheetName).Activate() }
        if ($request.merge -and $request.batches[0].hide) {
            $sheets.Item([string]$request.batches[0].hide).Visible = 0
        }
        [void]$book.Save()
        return @{ratings = $ratings}
    } finally {
        if ($null -ne $source) { [void]$source.Close($false) }
        if ($null -ne $book) { [void]$book.Close($false) }
        foreach ($comObject in @($cell, $sheet, $after, $masterSheets, $sheets, $source, $book)) {
            if ($null -ne $comObject) {
                [void][Runtime.InteropServices.Marshal]::ReleaseComObject($comObject)
            }
        }
    }
}

function Start-GrrSession([bool]$prewarm) {
    $excel = $null
    $books = $null
    try {
        $excel = New-Object -ComObject Excel.Application
        $excel.DisplayAlerts = $false
        $excel.EnableEvents = $false
        $excel.AutomationSecurity = 3
        $books = $excel.Workbooks
        if ($prewarm) {
            $blank = $books.Add()
            try {
                [void]$excel.CalculateFull()
            } finally {
                [void]$blank.Close($false)
                [void][Runtime.InteropServices.Marshal]::ReleaseComObject($blank)
            }
        }
        [Console]::Out.WriteLine('{"ready":true}')
        while ($null -ne ($line = [Console]::In.ReadLine())) {
            $reply = Invoke-GrrCalculation $excel $books ($line | ConvertFrom-Json)
            [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject $reply))
        }
    } catch {
        [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject @{error = $_.Exception.Message}))
    } finally {
        if ($null -ne $books) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($books) }
        if ($null -ne $excel) {
            [void]$excel.Quit()
            [void][Runtime.InteropServices.Marshal]::ReleaseComObject($excel)
        }
    }
}
"""


class _ExcelSession:
    def __init__(self, command):
        self._process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._replies = Queue()
        self._reader = Thread(target=self._read_replies, daemon=True)
        self._reader.start()
        try:
            if self._reply("start") != {"ready": True}:
                raise OSError("Excel did not initialize the GRR session.")
        except OSError:
            self.close()
            raise

    def _read_replies(self):
        try:
            with self._process.stdout as stream:
                for line in stream:
                    self._replies.put(line)
        finally:
            self._replies.put(None)

    def _reply(self, operation):
        try:
            line = self._replies.get(timeout=_EXCEL_TIMEOUT)
        except Empty as error:
            raise OSError(f"Excel did not {operation} within {_EXCEL_TIMEOUT} seconds.") from error
        if line is None:
            raise OSError("The GRR Excel session ended unexpectedly.")
        try:
            reply = json.loads(line)
        except ValueError as error:
            raise OSError("Excel returned an invalid GRR response.") from error
        if not isinstance(reply, dict):
            raise OSError("Excel returned an invalid GRR response.")
        if "error" in reply:
            raise OSError(f"Excel could not calculate the GRR template. {reply['error']}")
        return reply

    def calculate(self, path, source, sheet, batches, *, merge=False):
        payload = json.dumps(
            {"path": str(path), "source": str(source) if source else None, "sheet": sheet,
             "batches": batches, "merge": merge},
            allow_nan=False,
        )
        try:
            self._process.stdin.write(payload + "\n")
            self._process.stdin.flush()
        except OSError as error:
            raise OSError("The GRR Excel session ended unexpectedly.") from error
        ratings = self._reply("finish calculating the GRR report").get("ratings")
        if not isinstance(ratings, list) or len(ratings) != len(batches):
            raise OSError("Excel did not return one GRR rating per parameter.")
        return ratings

    def close(self):
        try:
            self._process.stdin.close()
        except OSError:
            pass
        try:
            self._process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait()
        self._reader.join(timeout=1)


def _start_excel(*, prewarm):
    if os.name != "nt":
        raise OSError("GRR formula calculation requires Microsoft Excel on Windows.")
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    setting = "$true" if prewarm else "$false"
    script = b64encode(f"{_EXCEL_SCRIPT}\nStart-GrrSession {setting}".encode("utf-16-le")).decode("ascii")
    return _ExcelSession([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", script])


def _excel_recalculate(path, source, sheet, batches, *, merge=False):
    global _warm_excel
    session = _warm_excel
    if session is None:
        session = _start_excel(prewarm=False)
        with _EXCEL_USERS_LOCK:
            if _excel_users:
                _warm_excel = session
    keep_open = session is _warm_excel
    try:
        if merge:
            return session.calculate(path, source, sheet, batches, merge=True)
        return session.calculate(path, source, sheet, batches)
    except OSError:
        if keep_open:
            _warm_excel = None
            session.close()
        raise
    finally:
        if not keep_open:
            session.close()


def match_inputs(snapshot):
    """Select the most recently used Dynamic window's accepted GRR measurements."""
    scopes = snapshot.states
    preferred = scopes.get("match_ui", {}).get("grr_scope")
    dynamic = {}
    for scope, state in scopes.items():
        if state.get("workspace_type") == "dynamic":
            grr = state.get("analysis_states", {}).get("grr") or {}
            if grr.get("parameters"):
                dynamic[scope] = grr
    if preferred in dynamic:
        return preferred, dynamic[preferred]
    return next(iter(dynamic.items()), (None, None))


def match_report_path(path):
    path = Path(path)
    return path.with_name(f"GRR_{path.stem}.xlsx")


def existing_match_report(path):
    """Find the companion report published after the latest Workbook save."""
    path = Path(path)
    report = match_report_path(path)
    try:
        if report.is_file() and report.stat().st_mtime_ns >= path.stat().st_mtime_ns:
            return report
    except OSError:
        pass
    return None


class GrrReportWriteError(OSError):
    """The companion Excel file could not be replaced or written."""

    def __init__(self, path):
        super().__init__(str(path))
        self.path = path


def save_match_report(path, revision, inputs):
    from .workspace_store import file_revision

    target = match_report_path(path)
    parameters = inputs.get("parameters", ())
    if not parameters:
        return ""
    valid = [(name, values) for name, values in parameters if values is not None]
    if not valid:
        raise ValueError("No selected Dynamic parameter has 9 complete cycles and 13 dies.")
    report = evaluate(request(valid))

    def verify_revision():
        if file_revision(path) != revision:
            raise OSError("The Match Workbook changed before its GRR report was saved.")

    try:
        write_report(target, report.content, before_replace=verify_revision)
    except PermissionError as error:
        raise GrrReportWriteError(target) from error
    skipped = [name for name, values in parameters if values is None]
    return f"GRR omitted incomplete parameters: {', '.join(skipped)}" if skipped else ""
