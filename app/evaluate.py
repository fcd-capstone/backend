"""Offline run-level LOO evaluation; no model is automatically enabled in replay."""
import argparse
import csv
import json
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median, pstdev

from .core import derive, load_calibration, parse
from .labels import EXPERIMENT, load_labels

ROOT = Path(__file__).resolve().parents[1]
BASELINE_START_SECONDS = 40
BASELINE_END_SECONDS = 15
MIN_BASELINE_SAMPLES = 10
MIN_BASELINE_SPAN_SECONDS = 15


def _overlaps_other_run(run, runs):
    start = run['start_ts'] - BASELINE_START_SECONDS
    end = run['end_ts']
    return any(
        other['run'] != run['run']
        and start < other['end_ts']
        and other['start_ts'] < end
        for other in runs
    )


def _pre_event_baseline(rows, times, start, min_samples):
    lo = bisect_left(times, start - BASELINE_START_SECONDS)
    hi = bisect_left(times, start - BASELINE_END_SECONDS)
    baseline = {}
    for sensor in ('eco2', 'tvoc'):
        values = [(r['ts'], r[sensor]) for r in rows[lo:hi] if r[sensor] is not None]
        if (len(values) < min_samples
                or values[-1][0] - values[0][0] < MIN_BASELINE_SPAN_SECONDS):
            return None
        baseline[sensor] = median(value for _, value in values)
    return baseline


def _leave_one_run_out(vectors):
    names = sorted({cause for cause, _ in vectors.values()})
    matrix = {actual: {predicted: 0 for predicted in names} for actual in names}
    predictions = []
    for rid, (actual, test) in vectors.items():
        train = [(cause, vector) for other, (cause, vector) in vectors.items() if other != rid]
        if any(not any(cause == name for cause, _ in train) for name in names):
            continue
        pool = defaultdict(list)
        for _, vector in train:
            for key, value in vector.items():
                pool[key].append(value)
        scales = {key: pstdev(values) for key, values in pool.items()}
        common = sorted(
            key for key in test
            if scales.get(key, 0) > 1e-9
            and all(any(cause == name and key in vector for cause, vector in train)
                    for name in names)
        )
        if not common:
            continue

        def distance(name):
            return mean(
                ((test[key] - mean(vector[key] for cause, vector in train
                                   if cause == name and key in vector)) / scales[key]) ** 2
                for key in common
            )

        predicted = min(names, key=distance)
        matrix[actual][predicted] += 1
        predictions.append((actual, predicted))
    pairs = Counter((actual, predicted) for actual, predicted in predictions if actual != predicted)
    return dict(
        confusion_matrix=matrix,
        scored_run_count=len(predictions),
        unscored_loo_run_count=len(vectors) - len(predictions),
        accuracy=(sum(matrix[name][name] for name in names) / len(predictions)
                  if predictions else None),
        top_confusions=[
            dict(actual=actual, predicted=predicted, count=count)
            for (actual, predicted), count in pairs.most_common()
        ],
    )


def evaluate(root=ROOT, min_baseline_samples=MIN_BASELINE_SAMPLES):
    root = Path(root)
    cal = load_calibration(root / 'calib_params_v3.json')
    runs = load_labels(root / 'data')
    nodes = defaultdict(list)
    with (root / 'data' / EXPERIMENT).open(newline='', encoding='utf-8-sig') as source:
        for row in csv.DictReader(source):
            parsed = parse(row)
            nodes[parsed['node']].append(parsed)
    times = {}
    for node, rows in nodes.items():
        rows.sort(key=lambda row: row['ts'])
        times[node] = [row['ts'] for row in rows]

    vectors = {}
    excluded = Counter()
    recording_start = min(values[0] for values in times.values() if values)
    recording_end = max(values[-1] for values in times.values() if values)
    for run in runs:
        start, end, rid = run['start_ts'], run['end_ts'], run['run']
        if start < recording_start or end > recording_end:
            raise ValueError(f'Run {rid} outside recording')
        if run['excluded_reason'] or run['source'] == 'pilot':
            excluded['label_or_pilot_exclusion'] += 1
            continue
        if _overlaps_other_run(run, runs):
            excluded['overlap_or_contaminated_baseline'] += 1
            continue
        baseline = {}
        insufficient = False
        for node, rows in nodes.items():
            baseline[node] = _pre_event_baseline(rows, times[node], start, min_baseline_samples)
            if baseline[node] is None:
                insufficient = True
                break
        if insufficient:
            excluded['insufficient_pre_event_baseline'] += 1
            continue

        vector = {}
        for node, rows in nodes.items():
            i, j = bisect_left(times[node], start), bisect_right(times[node], end)
            if i == j:
                insufficient = True
                break
            series = defaultdict(list)
            motions = []
            for raw in rows[i:j]:
                t = raw['ts'] - start
                for sensor, value in derive(raw, cal, 'experiment', start)['features'].items():
                    if (value is None or (run['mask_pm'] and sensor.startswith('pm'))
                            or (run['mask_a_motion'] and node == 'node-a' and sensor == 'motion')):
                        continue
                    if sensor == 'motion':
                        motions.append((t, value))
                        continue
                    if sensor == 'dp' and t < 10:
                        continue
                    series[sensor].append((t, value))
            rises = [t for (_, before), (t, after) in zip(motions, motions[1:])
                     if before == 0 and after == 1]
            if motions:
                vector[node + '.motion_rise'] = float(bool(rises))
            for sensor, points in series.items():
                values = [value for _, value in points]
                if sensor in ('eco2', 'tvoc'):
                    reference = baseline[node][sensor]
                else:
                    first_time = points[0][0]
                    reference = median(value for t, value in points if t <= first_time + 5)
                differences = [after - before for before, after in zip(values, values[1:])]
                for suffix, value in (
                    ('delta', median(values[-5:]) - reference),
                    ('excursion', max((value - reference for value in values), key=abs)),
                    ('spread', pstdev(values)),
                    ('step', max(map(abs, differences), default=0)),
                ):
                    vector[f'{node}.{sensor}.{suffix}'] = value
                if sensor == 'dp':
                    vector[node + '.dp.magnitude_median'] = median(values)
        if insufficient or not vector:
            excluded['insufficient_event_data'] += 1
            continue
        vectors[rid] = (run['cause'], vector)

    result = _leave_one_run_out(vectors)
    excluded['not_scorable_in_loo'] += result['unscored_loo_run_count']
    return dict(
        method='leave-one-run-out / standardized nearest centroid',
        baseline_window_seconds=[-BASELINE_START_SECONDS, -BASELINE_END_SECONDS],
        minimum_baseline_samples=min_baseline_samples,
        eligible_run_count=len(vectors),
        run_count=result['scored_run_count'],
        excluded_run_count=sum(excluded.values()),
        exclusions=dict(sorted(excluded.items())),
        **result,
        notes=[
            'Each eligible run uses per-node eCO2 and TVOC medians from the buffered pre-event interval [-40, -15) seconds.',
            'Runs overlapping another labeled event or whose baseline overlaps another event are excluded.',
            'Feature scaling and class centroids are fit on training runs only; no individual run predictions or raw samples are returned.',
            'This is an offline labeled-window comparison, not a streaming or live detection measurement.',
        ],
    )


def main():
    parser = argparse.ArgumentParser(description='Offline run-level leave-one-run-out evaluation')
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--min-baseline-samples', type=int, default=MIN_BASELINE_SAMPLES)
    args = parser.parse_args()
    if args.min_baseline_samples < 2:
        parser.error('--min-baseline-samples must be at least 2')
    print(json.dumps(evaluate(args.root, args.min_baseline_samples), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
