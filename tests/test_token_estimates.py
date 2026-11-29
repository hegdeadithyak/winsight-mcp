"""Scenario arithmetic must not turn missing or blocked runs into measured usage."""

import runpy
from pathlib import Path

import pytest

estimate = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'bench/estimate_tokens.py'))['estimate']


def row(arm='winsight', status='passed'):
    return {'task': 'scratch', 'arm': arm, 'status': status, 'calls': 4, 'images': 7}


def test_separates_text_arguments_and_images():
    result = estimate({'complex_tasks': [row(), row('screenshot')]})
    assert result['billed_usage'] is False
    assert result['rows'][0]['scenario']['reply_text_input_proxy']['middle'] == 2368
    assert result['rows'][0]['scenario']['argument_output_proxy']['middle'] == 92
    assert result['rows'][1]['scenario']['image_input_proxy']['middle'] == 8750
    assert 'argument_output_proxy' not in result['rows'][1]['scenario']


def test_blocked_run_has_no_completed_task_estimate():
    result = estimate({'complex_tasks': [row('screenshot', 'blocked')]})
    assert result['rows'][0]['scenario'] is None


def test_rejects_inverted_range():
    with pytest.raises(ValueError, match='ordered'):
        estimate({'complex_tasks': []}, reply_low=1000, reply_mid=10)
