"""Portable classification recipes; imports never change data participation."""
from copy import deepcopy
import json

import pandas as pd

from .match_groups import GroupPlan, flag_value, group_state, normalized, row_ids
from .selection_script import canonical_die, confirm_script_coverage

FIELDS = ('waferid', 'lotid', 'padname', 'dieseq')
OPTIONS = ('enabled', 'mark_enabled', 'head_names', 'mark_values', 'combined_groups',
           'group_order', 'show_wafer_groups', 'trend_order', 'use_group_card')
RADIUS_DEFAULTS = {'radius_order': False, 'radius_basis': 'absolute'}


def _identities(raw):
    columns = {normalized(c):c for c in raw}
    if 'waferid' not in columns or 'dieseq' not in columns:
        raise ValueError('Group Script requires Wafer ID and Die Seq columns.')
    result = []
    for row in raw.to_dict('records'):
        values = [row.get(columns.get(c), '') for c in FIELDS]
        values = ['' if pd.isna(v) else str(v).strip() for v in values]
        values[-1] = canonical_die(values[-1])
        if not values[0] or not values[-1]:
            raise ValueError('Group Script requires non-empty Wafer ID and Die Seq.')
        result.append(tuple(values))
    return result


def export_group_script(raw, flags, state):
    state = group_state({k:v for k,v in state.items() if k not in ('applied','flags')})
    plan = GroupPlan(raw, flags, state)
    records = {}
    for identity, mark, flag in zip(_identities(raw), plan.marks, plan.flags):
        value = {'identity':list(identity), 'mark':mark, 'flag':flag}
        if identity in records and records[identity] != value:
            raise ValueError('Conflicting Groups for the same Wafer / Lot / PAD / Die.')
        records[identity] = value
    definition = {key: state[key] for key in OPTIONS}
    definition.update({key: state[key] for key, default in RADIUS_DEFAULTS.items() if state[key] != default})
    return json.dumps({'format':'metrology-group-script', 'version':1,
                       'definition':definition,
                       'records':list(records.values())}, ensure_ascii=False, indent=2)


def import_group_script(text, raw, current, *, current_flags=None, confirm_partial=None):
    try:
        script = json.loads(text)
        if (not isinstance(script, dict) or script.get('format') != 'metrology-group-script'
                or script.get('version') != 1 or not isinstance(script.get('definition'), dict)
                or not set(OPTIONS) <= script['definition'].keys() <= (set(OPTIONS) | RADIUS_DEFAULTS.keys())
                or not isinstance(script.get('records'), list)):
            raise ValueError('Invalid Group Script format or version.')
        state = deepcopy(current)
        state.update(RADIUS_DEFAULTS)
        state.update(script['definition'])
        state['mark_rows'] = {}
        state = group_state(state)
        if any(type(state[k]) is not bool for k in ('enabled','mark_enabled','use_group_card')):
            raise ValueError('Invalid Group Script options.')
        known = {s['id'] for s in state['mark_values']}
        records = {}
        for record in script['records']:
            identity = record['identity']
            if (not isinstance(identity,list) or len(identity) != 4
                    or any(not isinstance(v,str) for v in identity) or record['mark'] not in known
                    or not isinstance(record['flag'],str)):
                raise ValueError('Invalid Group Script assignment.')
            identity = tuple(identity[:3]) + (canonical_die(identity[3]),)
            value = record['mark'], flag_value(record['flag'])
            if identity in records and records[identity] != value:
                raise ValueError('Conflicting Groups for the same Wafer / Lot / PAD / Die.')
            records[identity] = value
        identities = _identities(raw)
        missing = sum(identity not in records for identity in identities)
        if missing and confirm_partial is None:
            raise ValueError(f'Group Script has no assignment for {missing} target rows; no changes applied.')
        if missing and missing == len(identities):
            raise ValueError('No Group Script records match this table. Nothing was imported.')
        if missing:
            draft = GroupPlan(raw, current_flags, {k:v for k,v in current.items() if k not in ('applied','flags')})
            by_name = {s['name'].casefold(): s['id'] for s in state['mark_values']}
        state['mark_rows'] = {}
        flags = []
        for index, (identity, identifier) in enumerate(zip(identities, row_ids(raw))):
            if identity in records:
                mark, flag = records[identity]
            else:
                # Keep local Mark names even when the incoming definition reuses an ID.
                flag = current_flags.iat[index, 0] if current_flags is not None else draft.flags[index]
                original = draft.marks[index]
                name = draft.mark_names[original]
                mark = by_name.get(name.casefold())
                if mark is None:
                    mark = original
                    while mark in known:
                        mark += '_local'
                    state['mark_values'].append({'id': mark, 'name': name})
                    known.add(mark)
                    by_name[name.casefold()] = mark
            state['mark_rows'].setdefault(mark, []).append(identifier)
            flags.append(flag)
        state.pop('flags', None)
        GroupPlan(raw, pd.DataFrame({'TestFlag':flags}), {k:v for k,v in state.items() if k != 'applied'})
        if confirm_partial is not None:
            confirm_script_coverage(identities, records, confirm_partial)
        return state, pd.DataFrame({'TestFlag':flags})
    except (TypeError, KeyError, AttributeError, json.JSONDecodeError) as error:
        raise ValueError('Invalid Group Script. Paste a complete exported script.') from error
