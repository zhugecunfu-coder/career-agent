"""Exercise the ranking controls with a simulated widget layer and real matcher."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

pytest.importorskip("streamlit")
pytest.importorskip("openai")
from career_agent import ui
from career_agent.matching_policy import MatchingPolicy
from test_job_matcher import profile
from test_round3 import Source
from team_job_search import SingaporeJobMatcher


class Rerun(Exception):
    pass


class Widgets:
    def __init__(self, mode, weights, area, target):
        self.mode, self.weights, self.area, self.target = mode, weights, area, target
        self.disabled = None
        self.warnings = []
    def expander(self, *args, **kwargs): return nullcontext()
    def caption(self, *args): pass
    def selectbox(self, *args, **kwargs): return self.mode
    def columns(self, n): return [self] * n
    def number_input(self, label, **kwargs):
        key = kwargs['key']
        return self.target if key.endswith('_target') else self.weights[int(key[-1])]
    def text_input(self, *args, **kwargs): return self.area
    def warning(self, text): self.warnings.append(text)
    def button(self, *args, disabled=False, **kwargs):
        self.disabled = disabled
        return not disabled
    def rerun(self): raise Rerun()


@pytest.mark.parametrize('mode,weights,area,target,expected', [
    ('salary', (), '', 6000, 'b'),
    ('location', (), 'Jurong East', 6000, 'a'),
    ('custom', (20,15,40,15,10), '', 6000, 'b'),
])
def test_apply_changes_real_order(monkeypatch, mode, weights, area, target, expected):
    matcher = SingaporeJobMatcher(Source())
    workflow = SimpleNamespace(_matcher=matcher)
    widget = Widgets(mode, weights, area, target)
    monkeypatch.setattr(ui, 'st', widget)
    monkeypatch.setattr(ui, '_t', lambda x: x)
    monkeypatch.setattr(ui, '_flash', lambda x: None)
    results = []
    def search(w, p):
        results.extend(w._matcher.search(p))
        return True
    monkeypatch.setattr(ui, '_search_jobs', search)
    with pytest.raises(Rerun):
        ui._render_ranking_preferences(workflow, profile())
    assert matcher.policy.mode == mode
    assert results[0].job.job_id == expected


@pytest.mark.parametrize('weights,target', [((20,20,20,20,30), 6000), ((20,20,20,20,20), 3000)])
def test_invalid_settings_do_not_search(monkeypatch, weights, target):
    matcher = SingaporeJobMatcher(Source())
    widget = Widgets('custom', weights, '', target)
    monkeypatch.setattr(ui, 'st', widget)
    monkeypatch.setattr(ui, '_t', lambda x: x)
    monkeypatch.setattr(ui, '_search_jobs', lambda *args: pytest.fail('invalid search'))
    ui._render_ranking_preferences(SimpleNamespace(_matcher=matcher), profile())
    assert widget.disabled and widget.warnings
    assert matcher.policy == MatchingPolicy()


def test_failed_search_restores_policy(monkeypatch):
    matcher = SingaporeJobMatcher(Source())
    widget = Widgets('salary', (), '', 6000)
    monkeypatch.setattr(ui, 'st', widget)
    monkeypatch.setattr(ui, '_t', lambda x: x)
    monkeypatch.setattr(ui, '_search_jobs', lambda *args: False)
    ui._render_ranking_preferences(SimpleNamespace(_matcher=matcher), profile())
    assert matcher.policy == MatchingPolicy()
    assert widget.warnings
