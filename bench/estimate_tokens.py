"""Model token budgets from sanitized task counters; never reports billed usage."""

import argparse
import json
from pathlib import Path


def estimate(data, reply_low=107, reply_mid=592, reply_high=2199,
             image_low=900, image_mid=1250, image_high=1600):
    for values in ((reply_low, reply_mid, reply_high), (image_low, image_mid, image_high)):
        if not 0 <= values[0] <= values[1] <= values[2]:
            raise ValueError('Assumptions must be nonnegative and ordered low <= middle <= high.')
    rows = []
    for row in data['complex_tasks']:
        result = {k: row[k] for k in ('task', 'arm', 'status', 'calls', 'images')}
        result['scenario'] = None
        if row['status'] == 'passed':
            if row['arm'] == 'winsight':
                result['scenario'] = {
                    'reply_text_input_proxy': dict(zip(
                        ('low', 'middle', 'high'),
                        (row['calls'] * x for x in (reply_low, reply_mid, reply_high)), strict=True)),
                    'argument_output_proxy': dict(zip(
                        ('low', 'middle', 'high'), (row['calls'] * x for x in (10, 23, 60)), strict=True)),
                }
            elif row['arm'] == 'screenshot':
                result['scenario'] = {
                    'image_input_proxy': dict(zip(
                        ('low', 'middle', 'high'),
                        (row['images'] * x for x in (image_low, image_mid, image_high)), strict=True)),
                }
            else:
                raise ValueError('Unknown benchmark arm.')
        rows.append(result)
    return {
        'kind': 'assumption-based sensitivity scenarios, not measured task tokens or confidence bounds',
        'billed_usage': False,
        'assumptions': {
            'reply_tokens_per_reported_winsight_call': [reply_low, reply_mid, reply_high],
            'argument_tokens_per_reported_winsight_call': [10, 23, 60],
            'legacy_image_proxy_per_reported_image': [image_low, image_mid, image_high],
            'every_reported_winsight_call_assumed_to_return_one_text_observation': True,
            'excluded': ['prompts', 'schemas', 'skill', 'history replay', 'reasoning',
                         'final answers', 'wrapper code', 'screenshot text replies and arguments'],
        },
        'rows': rows,
    }


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=root / 'docs/data/historical-summary.json')
    parser.add_argument('--output', type=Path)
    for prefix, defaults in [('reply', (107, 592, 2199)), ('image', (900, 1250, 1600))]:
        for name, default in zip(('low', 'mid', 'high'), defaults, strict=True):
            parser.add_argument(f'--{prefix}-{name}', type=int, default=default)
    args = parser.parse_args()
    kwargs = {f'{prefix}_{name}': getattr(args, f'{prefix}_{name}')
              for prefix in ('reply', 'image') for name in ('low', 'mid', 'high')}
    result = estimate(json.loads(args.data.read_text(encoding='utf-8')), **kwargs)
    text = json.dumps(result, indent=2) + '\n'
    if args.output:
        args.output.write_text(text, encoding='utf-8')
    else:
        print(text, end='')


if __name__ == '__main__':
    main()
