"""Spectra-owned classification using Workbook Group/Mark rules, never participation."""
from collections import defaultdict
from copy import deepcopy
import re

import pandas as pd

from .match_groups import GroupPlan, applied_state, group_state, normalized, por_group_defaults, row_ids
from .selection_script import canonical_die
from .sme_spectra import file_metadata_dataframe


def _identity(source):
    value = source.identity
    return [value.wafer.strip(), value.lot.strip(), value.pad.strip(), canonical_die(value.die_seq)]


def _definition(state):
    state = applied_state(state)
    state.pop('applied', None)
    state['filters'], state['sort'] = [], []
    state['data_selection'] = {'records':[], 'excluded':[]}
    return state


def empty_groups():
    definition = _definition(por_group_defaults())
    return {'enabled':True, 'definition':definition, 'records':{}}


def validate_groups(saved):
    if saved is None:
        return empty_groups()
    if (not isinstance(saved, dict) or type(saved.get('enabled')) is not bool
            or not isinstance(saved.get('definition'),dict)):
        raise ValueError('Invalid Spectra Group settings.')
    definition = _definition(saved.get('definition'))
    marks = {spec['id'] for spec in definition['mark_values']}
    records = saved.get('records')
    if not isinstance(records, dict):
        raise ValueError('Invalid Spectra Group assignments.')
    for key, record in records.items():
        if (not isinstance(key,str) or not isinstance(record,dict)
                or not isinstance(record.get('identity'),list) or len(record['identity']) != 4
                or not all(isinstance(v,str) for v in record['identity'])
                or not isinstance(record.get('mark'),str) or record['mark'] not in marks
                or not isinstance(record.get('flag'),str)
                or (record['flag'] and not re.fullmatch(r'[+-]?\d+',record['flag']))):
            raise ValueError('Invalid Spectra Group assignment identity, Mark or TestFlag.')
    return {'enabled':saved['enabled'], 'definition':definition, 'records':deepcopy(records)}


def copied_groups(raw, flags, state, spectra):
    """Copy accepted classification by Wafer/Lot/PAD/Die, rejecting ambiguous identities."""
    names = {normalized(c):c for c in raw}
    if 'dieseq' not in names and 'seq' in names:
        names['dieseq'] = names['seq']
    required = ('waferid','lotid','padname','dieseq')
    if any(name not in names for name in required):
        raise ValueError('WKB Groups require Wafer ID, Lot ID, PAD Name and Die Seq.')
    definition = _definition(state)
    plan = GroupPlan(raw, flags, definition)
    lookup = {}
    for i, values in enumerate(raw[[names[name] for name in required]].itertuples(index=False,name=None)):
        key = tuple('' if pd.isna(v) else str(v).strip() for v in values[:3]) + (canonical_die(values[3]),)
        value = (plan.marks[i], plan.flags[i])
        if key in lookup and lookup[key] != value:
            raise ValueError('WKB has conflicting Groups for the same Wafer/Lot/PAD/Die: ' + ' / '.join(key))
        lookup[key] = value
    records = {}
    spectra = tuple(spectra)
    for source in spectra:
        identity = _identity(source)
        if tuple(identity) in lookup:
            mark, flag = lookup[tuple(identity)]
            records[source.key] = {'identity':identity, 'mark':mark, 'flag':flag, 'flag_applied':True}
    definition['mark_rows'] = {}
    definition.pop('flags',None)
    return {'enabled':True,'definition':definition,'records':records}, {
        'matched':len(records), 'unmatched':len(spectra)-len(records)}


def materialized_groups(spectra, saved, test_flags=None):
    """Adapt durable source-key records to the existing GroupControls/GroupPlan seam."""
    spectra = tuple(spectra)
    frame = file_metadata_dataframe(spectra)
    state = _definition(saved['definition'])
    rows, flags = defaultdict(list), []
    for source, identifier in zip(spectra,row_ids(frame)):
        record = saved['records'].get(source.key)
        record = record if record and record['identity'] == _identity(source) else None
        flags.append(str(test_flags.get(source.key,0)) if test_flags is not None else record['flag'] if record else '0')
        if record:
            rows[record['mark']].append(identifier)
    state['mark_rows'], state['flags'] = dict(rows), flags
    return frame, state, pd.DataFrame({'TestFlag':flags})


def display_groups(spectra, saved, test_flags=None):
    spectra = tuple(spectra)
    if not saved['enabled'] or not saved['records']:
        return {}
    frame, state, flags = materialized_groups(spectra,saved,test_flags)
    plan = GroupPlan(frame,flags,state)
    combined = defaultdict(list)
    for spec in state['combined_groups']:
        for row in plan.rows(spec['id']):
            combined[row].append(spec['name'])
    result = {}
    for i, source in enumerate(spectra):
        record = saved['records'].get(source.key)
        if record and record['identity'] == _identity(source):
            groups = [plan.labels[i]] if plan.enabled else []
            groups.extend(combined[i])
            result[source.key] = {'mark':plan.mark_names[plan.marks[i]] if plan.mark_enabled else '',
                                  'head':plan.head(plan.flags[i]) if plan.head_groups else '',
                                  'group':' / '.join(dict.fromkeys(groups))}
    return result


class SpectraGroupOptions:
    """One local Group draft; Workbook copying never changes spectral participation."""
    def __init__(self, owner):
        self.owner, self.source = owner, None
        self.saved, self._cache = empty_groups(), None
        self.dialog = None
        menu = owner.menuBar().addMenu('Groups')
        self.enabled_action = menu.addAction('Enable Groups')
        self.enabled_action.setCheckable(True)
        self.enabled_action.setChecked(True)
        self.enabled_action.toggled.connect(self._enable)
        self.copy_action = menu.addAction('Copy WKB Groups')
        self.copy_action.setEnabled(False)
        self.copy_action.triggered.connect(self.copy_from_workbook)
        self.settings_action = menu.addAction('Group settings…')
        self.settings_action.triggered.connect(self.open_settings)

    def reset(self):
        self.saved, self._cache = empty_groups(), None
        from PyQt6.QtCore import QSignalBlocker
        with QSignalBlocker(self.enabled_action):
            self.enabled_action.setChecked(True)
        if self.dialog is not None:
            self.dialog.close()

    def snapshot(self):
        return deepcopy(self.saved)

    def restore(self, saved):
        from PyQt6.QtCore import QSignalBlocker
        self.saved, self._cache = validate_groups(saved), None
        with QSignalBlocker(self.enabled_action):
            self.enabled_action.setChecked(self.saved['enabled'])
        if self.dialog is not None:
            self._load_details()
        self.owner.refresh_group_labels()

    def commit(self, saved, title, flags=None):
        saved = validate_groups(saved)
        before = self.snapshot()
        previous_flags = dict(self.owner.test_flags)
        next_flags = previous_flags if flags is None else {k:int(v) for k,v in flags.items() if int(v)}
        def apply(settings, values):
            self.owner.test_flags = dict(values)
            self.owner.test_flag_values = list(dict.fromkeys((*self.owner.test_flag_values,*values.values())))
            self.restore(settings)
        if before != saved or previous_flags != next_flags:
            self.owner.record_edit(title, lambda:apply(before,previous_flags), lambda:apply(saved,next_flags))

    def applied_test_flags(self):
        """Local Apply and matched WKB copies establish a refresh value."""
        records = self.saved['records']
        return {s.key: int(record['flag'] or 0) for s in self.owner.catalog.spectra
                if (record := records.get(s.key)) and record.get('flag_applied') is True
                and record['identity'] == _identity(s)}

    def apply_test_flags(self, updates, *, from_chart=False):
        """Change only the applied flags of matching report rows, preserving Group drafts."""
        before = self.saved['records']
        after = before.copy()
        previous = {}
        fallback = self.saved['definition']['mark_values'][0]['id']
        for source in self.owner.catalog.spectra:
            if source.key not in updates:
                continue
            if from_chart:
                previous[source.key] = self.owner.test_flags.get(source.key, 0)
            identity = _identity(source)
            record = before.get(source.key, {})
            if record.get('identity') != identity:
                record = {'identity': identity, 'mark': fallback}
            after[source.key] = {**record, 'flag': str(updates[source.key]), 'flag_applied': True}

        def apply(records, flags):
            self.saved['records'] = records
            if not from_chart:
                self.flags_changed()
                return
            self.owner._apply_test_flags(flags, from_chart=True)

        if before != after or any(updates[key] != value for key, value in previous.items()):
            title = 'Set Test Flag' if from_chart else 'Apply TestFlag to Group'
            self.owner.record_edit(title, lambda: apply(before, previous), lambda: apply(after, updates))

    def group_flags(self):
        return {**self.owner.test_flags, **self.applied_test_flags()}

    def flags_changed(self, *, chart_keys=()):
        self._cache = None
        if self.dialog is not None:
            flags = self.group_flags()
            if chart_keys and self.dialog.isVisible() and self.controls.pending:
                self.controls.set_test_flag_assignments({
                    i: flags.get(s.key, 0) for i, s in enumerate(self._detail_spectra) if s.key in chart_keys
                })
            elif not self.dialog.isVisible() or self.controls.order_model.undo.isClean():
                self.controls.restore(self.controls.state, pd.DataFrame({'TestFlag': [
                    str(flags.get(s.key, 0)) for s in self.owner.catalog.spectra]}))
        self.owner.refresh_group_labels()

    def _enable(self, checked):
        saved = self.snapshot()
        saved['enabled'] = checked
        self.commit(saved,'Show Groups')

    def set_source(self, source):
        self.source = source
        self.refresh_enabled()

    def refresh_enabled(self):
        loaded = bool(self.owner.catalog.spectra)
        self.copy_action.setEnabled(self.source is not None and loaded)
        self.settings_action.setEnabled(loaded)

    def copy_from_workbook(self):
        from PyQt6.QtWidgets import QMessageBox
        if self.source is None:
            return False
        try:
            saved, report = copied_groups(*self.source(), self.owner.catalog.spectra)
            flags = dict(self.owner.test_flags)
            flags.update({key:int(record['flag'] or 0) for key,record in saved['records'].items()})
            self.commit(saved,'Copy WKB Groups',flags)
        except ValueError as error:
            QMessageBox.warning(self.owner,'Cannot copy WKB Groups',str(error))
            return False
        self.owner.status.setText(f"Copied WKB Groups to {report['matched']} spectra; {report['unmatched']} unmatched spectra remain unassigned.")
        return True

    def labels(self):
        sources = self.owner.catalog.spectra
        if self._cache is None or self._cache[0] is not sources:
            labels = display_groups(sources,self.saved,self.group_flags())
            members = defaultdict(set)
            for source in sources:
                i = source.identity
                members[(i.wafer,i.lot,i.pad)].add(source.key)
            self._cache = sources, labels, members
        return self._cache[1]

    def group_caption(self, keys):
        labels = self.labels()
        groups = {labels[key]['group']: labels[key]['mark'] for key in keys
                  if key in labels and labels[key]['group']}
        if not groups:
            return ''
        order = {spec['name']: i for i, spec in enumerate(self.saved['definition']['mark_values'])}
        names = sorted(groups, key=lambda group: (order.get(groups[group], -1), group))
        if any(key not in labels for key in keys):
            names.append('Unassigned')
        return ', '.join(names)

    def legend_label(self, key):
        if key.category == "group":
            return key.legend_label
        self.labels()
        keys = {key.spectrum_key} if key.spectrum_key else self._cache[2].get((key.wafer,key.lot,key.pad),())
        if key.category:
            keys = self.owner._color_members.get(key,())
        prefix = self.group_caption(keys)
        return f'{prefix} | {key.legend_label}' if prefix else key.legend_label

    def assign_mark(self, keys, mark):
        sources = self.owner.catalog.spectra
        saved = self.snapshot()
        if mark not in {spec['id'] for spec in saved['definition']['mark_values']}:
            raise ValueError('Unknown Mark.')
        if not saved['records']:
            fallback = saved['definition']['mark_values'][0]['id']
            saved['records'] = {s.key:{'identity':_identity(s),'mark':fallback,'flag':'0'} for s in sources}
        for source in sources:
            if source.key in keys:
                previous = saved['records'].get(source.key,{})
                saved['records'][source.key] = {**previous, 'identity':_identity(source),'mark':mark,'flag':previous.get('flag','0')}
        saved['enabled'], saved['definition']['mark_enabled'] = True, True
        self.commit(saved,'Set Mark')

    def add_named_mark(self, keys, name, *, append=False):
        from uuid import uuid4
        name = name.strip()
        if not name:
            raise ValueError('Use a non-empty Mark name.')
        saved = self.snapshot()
        specs = saved['definition']['mark_values']
        names = {s['id']:s['name'] for s in specs}
        fallback = specs[0]['id']
        for source in self.owner.catalog.spectra:
            record = saved['records'].setdefault(source.key,{'identity':_identity(source),'mark':fallback,'flag':'0'})
            if source.key not in keys:
                continue
            parts = names[record['mark']].split('/') if append else []
            label = '/'.join(dict.fromkeys((*parts,name)))
            spec = next((s for s in specs if s['name'].casefold() == label.casefold()),None)
            if spec is None:
                spec = {'id':uuid4().hex,'name':label}
                specs.append(spec)
                names[spec['id']] = label
            record['mark'] = spec['id']
        saved['enabled'], saved['definition']['mark_enabled'] = True, True
        self.commit(saved,'Append Mark' if append else 'Replace Mark')

    def add_mark(self):
        from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLineEdit, QRadioButton, QHBoxLayout
        dialog = QDialog(self.owner)
        dialog.setWindowTitle('Add Mark')
        form = QFormLayout(dialog)
        name = QLineEdit()
        form.addRow('Mark name',name)
        row = QHBoxLayout()
        replace, append = QRadioButton('Replace'), QRadioButton('Append')
        replace.setChecked(True)
        row.addWidget(replace)
        row.addWidget(append)
        form.addRow('Assignment',row)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        name.textChanged.connect(lambda text:buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(text.strip())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.add_named_mark(self.owner._selected_keys,name.text(),append=append.isChecked())
        dialog.deleteLater()

    def mark_menu(self, parent, keys=None):
        menu = parent.addMenu('Set Mark')
        keys = set(self.owner._selected_keys if keys is None else keys)
        menu.setEnabled(bool(keys))
        for spec in self.saved['definition']['mark_values']:
            menu.addAction(spec['name'],lambda _=False, mark=spec['id']:self.assign_mark(keys,mark))
        menu.addSeparator()
        menu.addAction('Add Mark…',self.add_mark)
        return menu

    def open_settings(self):
        from .group_settings_ui import GroupSettingsDialog
        from .match_group_ui import GroupControls
        if self.dialog is None:
            self.controls = GroupControls(self.owner)
            self.dialog = GroupSettingsDialog(self.owner,self.controls,'Group settings — Spectra Viewer',
                trend=False, number_source_rows=False,
                hint='Apply updates Spectra Info. Cancel discards changes.')
            self.dialog.rejected.connect(self._load_details)
            self.controls.apply_requested.connect(self.apply_settings)
            self.details = self.dialog.table
        self._load_details()
        self.dialog.showNormal()
        self.dialog.raise_()
        return self.dialog

    def _load_details(self):
        self.controls.configured_flags = None
        self._detail_spectra = self.owner.catalog.spectra
        self.controls.table_rows = self.owner.spectra_group_rows()
        frame,state,flags = materialized_groups(self._detail_spectra,self.saved,self.group_flags())
        state.pop('flags',None)
        self.controls.restore(state,flags)
        self.controls.set_sources(pd.DataFrame(),frame)
        self._show_rows()

    def _show_rows(self):
        rows = self.controls.table_rows
        self.details_model = self.dialog.set_rows(self.controls.raw, rows)
        self.dialog.set_flags_button.setEnabled(bool(rows))

    def refresh_order(self):
        if self.dialog is not None and self.dialog.isVisible():
            if self._detail_spectra is not self.owner.catalog.spectra:
                self._load_details()
            else:
                rows = self.owner.spectra_group_rows()
                if rows != self.controls.table_rows:
                    self.controls.table_rows = rows
                    self.controls.refresh()
                    self._show_rows()

    def apply_settings(self):
        if self.controls.plan is None:
            return
        self.controls.accept_changes()
        definition = _definition(self.controls.state)
        frame = file_metadata_dataframe(self.owner.catalog.spectra)
        plan = GroupPlan(frame,self.controls.flags_frame(),definition)
        records = {s.key:{'identity':_identity(s),'mark':plan.marks[i],'flag':plan.flags[i], 'flag_applied':True}
                   for i,s in enumerate(self.owner.catalog.spectra)}
        flags = dict(self.owner.test_flags)
        visible = set(self.controls.table_rows)
        for i, source in enumerate(self.owner.catalog.spectra):
            record = records[source.key]
            if i in visible:
                flags[source.key] = int(record['flag'] or 0)
            else:
                previous = self.saved['records'].get(source.key, {})
                record['flag'] = previous.get('flag', '0')
                record['flag_applied'] = previous.get('flag_applied', False)
        definition['mark_rows'] = {}
        definition.pop('flags',None)
        if self.controls.configured_flags is not None:
            self.owner.test_flag_values = self.controls.configured_flags
        self.commit({'enabled':True,'definition':definition,'records':records},'Apply Group settings',flags)
        if self.dialog is not None and self.dialog.isVisible():
            self.dialog.accept()
