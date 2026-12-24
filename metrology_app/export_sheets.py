"""Report sheet names and formula-safe selection over a newly built workbook."""
from openpyxl.formula import Tokenizer

from .wafer_metrics import METRICS_SHEET_TITLE


def report_sheet_bases(report):
    if report.get('kind') == 'dynamic' or any(name.startswith('Pivot ') for name in report['frames']):
        return ('Dynamic',)
    if 'fullmap_parameters' in report:
        return ('FullMap',)
    return (*report['frames'], *dict.fromkeys(plot['sheet'] for plot in report['plots']),
            *(name for name, _contents, _note in report['pictures']))


def export_sheet_names(snapshot, *, matching, native=True, report_outputs=None, frame_outputs=None):
    return list(export_sheet_contents(snapshot, matching=matching, native=native,
                                      report_outputs=report_outputs, frame_outputs=frame_outputs))


def export_sheet_contents(snapshot, *, matching, native=True, report_outputs=None, frame_outputs=None):
    """Plan the writer's visible names without rendering charts or writing cells."""
    from .excel_export import (
        group_show_wafer_sheet_title, sheet_title, stage_suffix)
    names, contents, used = [], {}, set()

    def record(name, kind, source):
        names.append(name)
        contents[name] = kind, source

    def add(title, suffix='', kind='data', source=None):
        record(sheet_title(title, used, suffix), kind, source)

    def fullmap(frame, report=None, *, parameters=(), include_trends=True):
        report = report or {}
        data = report.get('frames', {}).get('Data')
        return (frame if data is None else data, parameters, snapshot.get('plot_labels'),
                report.get('pictures', ()), include_trends, report.get('picture_shapes'))

    def report_names(report, prefix=''):
        for name in report_sheet_bases(report):
            kind, source = 'data', None
            if name == 'Dynamic':
                kind, source = 'dynamic', report
            elif name == 'FullMap':
                kind, source = 'fullmap', fullmap(None, report, parameters=report['fullmap_parameters'],
                    include_trends=report.get('include_fullmap_trends', True))
            else:
                plots = [plot for plot in report['plots'] if plot['sheet'] == name and 'series' in plot]
                pictures = [picture for picture in report['pictures'] if picture[0] == name]
                if plots:
                    kind, source = 'plots', plots
                elif pictures:
                    kind, source = 'pictures', (pictures, report.get('picture_shapes'))
            add(prefix + name, report['suffix'], kind, source)
    if not matching:
        report_names(snapshot)
        return contents
    from .wafer_statistics_export import SHEET_TITLE, statistics_index
    sheet_title('_Plot data', used)
    metrics_title = sheet_title(METRICS_SHEET_TITLE, used) if native and snapshot.get('metrics') else None
    reports = snapshot.get('reports', ())
    scopes = set()
    for workbook, result, _raw, stage_frames in snapshot['stages']:
        suffix = stage_suffix(result.result_mode)
        if workbook.type2_tem:
            from .tem_radius import project
            model = project(workbook, result)
            if not model.message and model.points:
                add('TEM Radius', suffix, 'tem_radius', model)
            layer = workbook.tem.get('layer', {})
            if layer.get('wafers') and layer.get('parameters') and 'TEM Measurement' not in names:
                for title in ('TEM Measurement', 'TEM Summary', 'TEM Plot'):
                    add(title)
        add('Match Original', suffix, 'match', (workbook, result, 'original', None, 'all'))
        if result.group_plan.enabled:
            add('Match Group', suffix, 'match', (workbook, result, 'group', False, 'all'))
            shown = set(result.group_plan.state.get(
                'show_wafer_groups', ()))
            if shown.intersection(result.group_plan.row_groups[row] for row in result.source_rows):
                record(group_show_wafer_sheet_title(used, suffix), 'match', (workbook, result, 'group', None, 'all'))
        add('Match Wafer', suffix, 'match', (workbook, result, 'wafer', None, 'all'))
        if result.group_plan.enabled:
            for key in result.group_plan.group_keys:
                add('Match ' + result.group_plan.label(key), suffix, 'match',
                    (workbook, result, 'group', None, key))
        if workbook.workbook_type == 'type2' or str(workbook.match_type).upper() in {'NOVA', 'KLA'}:
            for parameter in result.parameter_names:
                try:
                    present = len(result.wafer_summary(parameter))
                except ValueError:
                    present = False
                if present:
                    add('RSQ', suffix, 'rsq', result)
                    break
        index = statistics_index(result, trend_order=True) if workbook.workbook_type != 'type2' else ()
        if index:
            add(SHEET_TITLE, suffix, 'wafer_statistics',
                (result, index, snapshot.get('wafer_statistics_options', {})))
        scope = f'map.{workbook.result_mode}'
        scopes.add(scope)
        frames = [name for name, _frame in stage_frames]
        map_index = next((index for index, (_prefix, report) in enumerate(reports)
                          if report.get('scope') == scope), None)
        if map_index is not None and 'FullMap' not in frames:
            frames.append('FullMap')
        for index, name in enumerate(frames):
            if name == 'FullMap':
                frame = stage_frames[index][1] if index < len(stage_frames) else None
                report = reports[map_index][1] if map_index is not None else None
                add(name, suffix, 'fullmap', fullmap(frame, report,
                    parameters=tuple(mapping.name for mapping in workbook.mappings),
                    include_trends=workbook.tem.get('fullmap_trend', False) if workbook.type2_tem else str(workbook.match_type).upper() == 'TEM'))
            else:
                add(sheet_title(name, set(), suffix))
            if index < len(stage_frames) and frame_outputs is not None:
                frame_outputs[workbook.result_mode, index] = names[-1]
            if name == 'FullMap' and map_index is not None and report_outputs is not None:
                report_outputs[map_index] = (names[-1],)
    if metrics_title:
        metrics = snapshot['metrics']
        result = next(result for _, result, _, _ in snapshot['stages'] if result.result_mode == metrics['stage'])
        record(metrics_title, 'metrics', (result, metrics))
    for index, (name, frame) in enumerate(snapshot.get('extra_frames', ())):
        if name.startswith('FullMap'):
            add(name, kind='fullmap', source=fullmap(frame, parameters=snapshot.get('fullmap_parameters', ())))
        else:
            add(name)
        if frame_outputs is not None:
            frame_outputs[None, index] = names[-1]
    for index, (prefix, report) in enumerate(reports):
        if report.get('scope') not in scopes:
            start = len(names)
            report_names(report, prefix)
            if report_outputs is not None:
                report_outputs[index] = tuple(names[start:])
    return contents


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
    if selected is None:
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
                    if caption['source']:
                        references.update(_references(caption['source'], available))
                for _position, _label, source in getattr(chart, '_identity_axis_ticks', ()) or ():
                    if source:
                        references.update(_references(source, available))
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
