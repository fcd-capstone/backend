"""Offline stability replay using candidate-only rules and the production Engine."""
import argparse
import csv
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .analysis import Engine, load_config
from .core import derive, load_calibration, parse
from .labels import EXPERIMENT

ROOT = Path(__file__).resolve().parents[1]
TZ = ZoneInfo('Asia/Seoul')
WINDOW_START = datetime(2026, 11, 19, 14, 28, tzinfo=TZ).timestamp()
WINDOW_END = datetime(2026, 11, 21, 14, 28, tzinfo=TZ).timestamp()


def _candidate_engine_config(candidate, settings):
    if candidate['enabled'] or candidate['rules']:
        raise ValueError('Candidate config must remain disabled and contain no production rules')
    names = (
        'pm_relative_drop_less_than',
        'pm_absolute_decrease_at_least',
        'pm_missing_seconds_at_least',
        'tvoc_delta_a_greater_than',
        'tvoc_delta_b_greater_than',
        'hold_seconds',
        'recovery_seconds',
    )
    values = {name: settings[name] for name in names}
    if any(not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0
           for value in values.values()):
        raise ValueError('Candidate thresholds must be finite non-negative numbers')
    if values['pm_relative_drop_less_than'] > 1:
        raise ValueError('PM relative drop threshold must be at most 1')
    rules = []
    for sensor in ('pm25', 'pm10'):
        rules.append({
            'id': f'candidate-{sensor}-decrease',
            'cause': 'sensor_fault',
            'hold_seconds': values['hold_seconds'],
            'recovery_seconds': values['recovery_seconds'],
            'priority_score': 50,
            'conditions': [
                {'node': 'node-a', 'sensor': sensor, 'feature': 'relative_drop',
                 'op': 'lt', 'threshold': values['pm_relative_drop_less_than']},
                {'node': 'node-a', 'sensor': sensor, 'feature': 'delta',
                 'op': 'le', 'threshold': -values['pm_absolute_decrease_at_least']},
            ],
        })
        rules.append({
            'id': f'candidate-{sensor}-missing',
            'cause': 'sensor_fault',
            'hold_seconds': values['hold_seconds'],
            'recovery_seconds': values['recovery_seconds'],
            'priority_score': 50,
            'conditions': [
                {'node': 'node-a', 'sensor': sensor, 'feature': 'missing_seconds',
                 'op': 'ge', 'threshold': values['pm_missing_seconds_at_least']},
            ],
        })
    for node, setting in (
        ('node-a', 'tvoc_delta_a_greater_than'),
        ('node-b', 'tvoc_delta_b_greater_than'),
    ):
        rules.append({
            'id': f'candidate-{node}-tvoc-delta',
            'cause': 'external_inflow',
            'hold_seconds': values['hold_seconds'],
            'recovery_seconds': values['recovery_seconds'],
            'priority_score': 50,
            'conditions': [
                {'node': node, 'sensor': 'tvoc', 'feature': 'delta',
                 'op': 'gt', 'threshold': values[setting]},
            ],
        })
    config = dict(candidate)
    config.update(version='stability-candidate-only', enabled=False, rules=rules)
    return config, values


def _minute_means(rows, start, minute_count):
    sensors = ('co2', 'pm25', 'pm10')
    bins = {index: {sensor: [] for sensor in sensors} for index in range(minute_count)}
    for row in rows:
        index = int((row['ts'] - start) // 60)
        if 0 <= index < minute_count:
            for sensor in sensors:
                value = row[sensor]
                if value is not None:
                    bins[index][sensor].append(value)
    return {
        index: {
            sensor: sum(values) / len(values) if values else None
            for sensor, values in sensor_values.items()
        }
        for index, sensor_values in bins.items()
    }


def _baseline_flags(means, covered=None):
    flags = {}
    for index, values in means.items():
        if (covered is not None and not covered.get(index, False)) \
                or values['co2'] is None \
                or any(values[k] is None for k in ('pm25','pm10')):
            flags[index] = None
            continue
        flags[index] = values['co2'] > 1000 or values['pm25'] > 35 or values['pm10'] > 75
    return flags


def _deduplicate_window(rows, start, end):
    unique = {}
    duplicates = 0
    for row in rows:
        if not start <= row['ts'] < end:
            continue
        key = (row['node'], row['ts'])
        if key in unique:
            duplicates += 1
        else:
            unique[key] = row
    return sorted(unique.values(), key=lambda row: (row['ts'], row['node'])), duplicates


def benchmark(root=ROOT, candidate_path=None, drop_first_minute=False, overrides=None, csv_path=None):
    root = Path(root)
    candidate_path = Path(candidate_path or root / 'rules.candidate.json')
    candidate = load_config(candidate_path)
    settings = dict(candidate.get('candidate_settings', {}))
    for key, value in (overrides or {}).items():
        if value is not None:
            settings[key] = value
    config, settings = _candidate_engine_config(candidate, settings)
    cal = load_calibration(root / 'calib_params_v3.json')

    start = WINDOW_START + (60 if drop_first_minute else 0)
    minute_count = int((WINDOW_END - WINDOW_START) // 60) - int(drop_first_minute)
    parsed_rows = []
    experiment_csv = Path(csv_path or root / 'data' / EXPERIMENT)
    with experiment_csv.open(newline='', encoding='utf-8-sig') as source:
        for row in csv.DictReader(source):
            parsed_rows.append(parse(row))
    window_rows, duplicates = _deduplicate_window(parsed_rows, start, WINDOW_END)
    rows = [row for row in window_rows if start <= row['ts'] < WINDOW_END]
    if not rows:
        raise ValueError('No records found in the requested replay interval')
    node_a_rows = [row for row in rows if row['node'] == 'node-a']
    means = _minute_means(node_a_rows, start, minute_count)
    b_means = _minute_means([r for r in rows if r['node']=='node-b'], start, minute_count)
    covered = {}
    for i, vals in means.items():
        covered[i] = all(vals[k] is not None and b_means[i][k] is not None for k in ('pm25','pm10'))
        if covered[i]:
            for k in ('pm25','pm10'): vals[k] = max(vals[k], b_means[i][k])
    baseline = _baseline_flags(means, covered)

    engine = Engine(config, 'offline-stability-replay', 1, start)
    for row in rows:
        engine.consume(row, derive(row, cal, 'experiment', WINDOW_START))
    engine.close(WINDOW_END, 'dataset_ended')

    baseline_minutes = {start + index * 60 for index, matched in baseline.items() if matched is True}
    by_rule = Counter(event['rule_id'] for event in engine.events.values())
    overlap_by_rule = Counter()
    for event in engine.events.values():
        minute = start + int((event['detected_ts'] - start) // 60) * 60
        if minute in baseline_minutes:
            overlap_by_rule[event['rule_id']] += 1
    observed = {int((e['detected_ts']-start)//60) for e in engine.events.values()}
    comparable = {i for i,f in baseline.items() if f is not None}
    return dict(
        method='offline replay through app.analysis.Engine; candidate settings only',
        mode='replay',
        interval_kst=['2026-11-19T14:28:00+09:00', '2026-11-21T14:28:00+09:00'],
        interval_semantics='half-open',
        dropped_first_minute=bool(drop_first_minute),
        minute_count=minute_count,
        unique_record_count=len(rows),
        duplicate_node_timestamp_count=duplicates,
        baseline_a=dict(
            rule='node-minute means: A CO2 > 1000 OR either node PM2.5 > 35 OR either node PM10 > 75',
            alarm_minute_count=sum(flag is True for flag in baseline.values()),
            evaluated_minute_count=sum(flag is not None for flag in baseline.values()),
            unavailable_minute_count=sum(flag is None for flag in baseline.values()),
        ),
        candidate=dict(
            validated=False,
            production_rules_enabled=False,
            settings=settings,
            alarm_minute_count=len(observed & comparable) if config['rules'] else None,
            evaluated_minute_count=len(comparable),
            event_count=len(engine.events),
            event_count_by_rule=dict(sorted(by_rule.items())),
            events_detected_on_baseline_alarm_minute=dict(sorted(overlap_by_rule.items())),
        ),
        notes=[
            'Candidate rules are constructed for this offline replay only and never alter rules.json.',
            'PM decrease requires relative_drop < configured threshold AND absolute decrease >= configured threshold; missing duration is a separate rule.',
            'Node-A and node-B TVOC delta thresholds are independent configurable candidates.',
            'Only aggregate counts are returned; no raw CSV rows, labels, or event identifiers are emitted.',
        ],
    )


def main():
    parser = argparse.ArgumentParser(description='Offline stability replay benchmark')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--candidate-config', type=Path)
    parser.add_argument('--experiment-csv', type=Path)
    parser.add_argument('--drop-first-minute', action='store_true')
    parser.add_argument('--pm-relative-drop-less-than', type=float)
    parser.add_argument('--pm-absolute-decrease-at-least', type=float)
    parser.add_argument('--pm-missing-seconds-at-least', type=float)
    parser.add_argument('--tvoc-delta-a-greater-than', type=float)
    parser.add_argument('--tvoc-delta-b-greater-than', type=float)
    args = parser.parse_args()
    keys = (
        'pm_relative_drop_less_than',
        'pm_absolute_decrease_at_least',
        'pm_missing_seconds_at_least',
        'tvoc_delta_a_greater_than',
        'tvoc_delta_b_greater_than',
    )
    arguments = (
        args.pm_relative_drop_less_than,
        args.pm_absolute_decrease_at_least,
        args.pm_missing_seconds_at_least,
        args.tvoc_delta_a_greater_than,
        args.tvoc_delta_b_greater_than,
    )
    print(json.dumps(benchmark(
        args.root, args.candidate_config, args.drop_first_minute,
        dict(zip(keys, arguments)), args.experiment_csv
    ), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
