"""Report sheet names and formula-safe selection over a newly built workbook."""
from openpyxl.formula import Tokenizer


def _card_order(title):
    if title.endswith('(WO Card)'):
        return 0
    if title.endswith('(W Card)'):
        return 1
    return 2


def export_sheet_names(snapshot, *, matching):
    """Plan the writer's visible names without rendering charts or writing cells."""
    return list(export_sheet_contents(snapshot, matching=matching))


def export_sheet_contents(snapshot, *, matching):
    """Associate each visible sheet name with its source for chart previews."""
    from .excel_export import (
        group_show_wafer_sheet_title, sheet_title, stage_suffix)
    sheets, used = {}, set()
    grr_parameters = []
    def add(title, suffix='', kind='data', source=None):
        sheets[sheet_title(title, used, suffix)] = kind, source
    def report_names(report, prefix=''):
        suffix = report['suffix']
        if report.get('kind') == 'dynamic' or any(name.startswith('Pivot ') for name in report['frames']):
            add(prefix + 'Dynamic', suffix, 'dynamic', report)
            request = report.get('grr_request')
            if request is not None:
                grr_parameters.extend((name, suffix, None) for name, _ in request.parameters)
        elif 'fullmap_parameters' in report:
            add(prefix + 'FullMap', suffix, 'fullmap', (
                report['frames']['Data'], report['fullmap_parameters'], report.get('plot_labels'),
                report['pictures'], report.get('include_fullmap_trends', True), report.get('picture_shapes')))
        else:
            for name in report['frames']:
                add(prefix + name, suffix)
            plots_by_sheet = {}
            for plot in report['plots']:
                plots_by_sheet.setdefault(plot['sheet'], []).append(plot)
            for name, plots in plots_by_sheet.items():
                add(prefix + name, suffix, 'plots', plots)
            for picture in report['pictures']:
                add(prefix + picture[0], suffix, 'pictures', ([picture], report.get('picture_shapes')))
    def with_grr_sheets():
        from .dynamic_grr import parameter_sheets
        sheets.update((name, ('data', None)) for name, _ in parameter_sheets(grr_parameters, sheets))
        return {name: sheets[name] for name in sorted(sheets, key=_card_order)}
    if not matching:
        report_names(snapshot)
        return with_grr_sheets()
    from .wafer_statistics_export import SHEET_TITLE, statistics_index
    reports = snapshot.get('reports', ())
    scopes = set()
    for workbook, result, _raw, stage_frames in snapshot['stages']:
        suffix = stage_suffix(result.result_mode)
        add('Match Original', suffix, 'match', (workbook, result, 'original', False, 'all'))
        if result.group_plan.enabled:
            add('Match Group', suffix, 'match', (workbook, result, 'group', False, 'all'))
            if result.group_plan.group_keys:
                name = group_show_wafer_sheet_title(used, suffix)
                sheets[name] = 'match', (workbook, result, 'group', True, 'all')
        add('Match Wafer', suffix, 'match', (workbook, result, 'wafer', True, 'all'))
        if result.group_plan.enabled:
            for key in result.group_plan.group_keys:
                add('Match ' + result.group_plan.label(key), suffix, 'match',
                    (workbook, result, 'group', True, key))
        index = statistics_index(result, trend_order=True)
        if index:
            if str(workbook.match_type).upper() in {'NOVA', 'KLA'}:
                add('RSQ', suffix, 'rsq', result)
            add(SHEET_TITLE, suffix, 'wafer_statistics', (result, index, snapshot.get('wafer_statistics_options', {})))
        scope = f'map.{workbook.result_mode}'
        scopes.add(scope)
        report = next((report for _prefix, report in reports if report.get('scope') == scope), None)
        frames = list(stage_frames)
        if report and not any(name == 'FullMap' for name, _frame in frames):
            frames.append(('FullMap', report['frames']['Data']))
        for name, frame in frames:
            if name == 'FullMap':
                add(name, suffix, 'fullmap', (report['frames']['Data'] if report else frame,
                    [mapping.name for mapping in workbook.mappings], snapshot.get('plot_labels'),
                    report['pictures'] if report else (), str(workbook.match_type).upper() == 'TEM',
                    report.get('picture_shapes') if report else None))
            else:
                add(sheet_title(name, set(), suffix))
    for name, frame in snapshot.get('extra_frames', ()):
        if name.startswith('FullMap'):
            add(name, kind='fullmap', source=(frame, snapshot.get('fullmap_parameters', ()),
                                            snapshot.get('plot_labels'), (), True, None))
        else:
            add(name)
    for prefix, report in reports:
        if report.get('scope') not in scopes:
            report_names(report, prefix)
    return with_grr_sheets()


def _references(expression, available):
    for token in Tokenizer('=' + expression.lstrip('=')).items:
        if token.type == 'OPERAND' and token.subtype == 'RANGE' and '!' in token.value:
            name = token.value.rsplit('!', 1)[0]
            if name.startswith("'") and name.endswith("'"):
                name = name[1:-1].replace("''", "'")
            if name in available:
                yield name


def select_export_sheets(book, selected):
    """Drop unused outputs; keep required formula sources hidden and editable."""
    from .dynamic_grr import prepare_excel_reports
    prepare_excel_reports(book)
    active = book.active
    for position, name in enumerate(sorted(book.sheetnames, key=_card_order)):
        offset = position - book.index(book[name])
        if offset:
            book.move_sheet(name, offset=offset)
    if selected is None:
        if active is not None:
            book.active = active
        return
    selected = set(selected)
    available = set(book.sheetnames)
    if not selected or selected - available:
        raise ValueError('Select at least one available output sheet.')
    required, pending = set(selected), list(selected)
    while pending:
        sheet = book[pending.pop()]
        references = set()
        for cell in sheet._cells.values():
            if cell.data_type == 'f':
                references.update(_references(cell.value, available))
        if sheet.title in selected:
            for chart in sheet._charts:
                for child in chart._charts:
                    for series in child.series:
                        for node in series.to_tree().iter():
                            if node.tag.rsplit('}', 1)[-1] == 'f' and node.text:
                                references.update(_references(node.text, available))
                for caption in getattr(chart, '_identity_captions', ()) or ():
                    references.update(_references(caption['source'], available))
        for name in references - required:
            required.add(name)
            pending.append(name)
    for sheet in list(book):
        if sheet.title not in required:
            book.remove(sheet)
        elif sheet.title in selected:
            sheet.sheet_state = 'visible'
        else:
            sheet.sheet_state = 'hidden'
            sheet._charts.clear()
            sheet._images.clear()
    book.active = next(index for index, sheet in enumerate(book) if sheet.title in selected)
