from career_agent.matching_policy import MatchingPolicy
from team_job_search import SingaporeJobMatcher
from test_round3 import Source
from test_job_matcher import profile


def test_missing_priority_and_coverage():
    matcher = SingaporeJobMatcher(Source())
    matcher.configure_ranking(MatchingPolicy.preset('salary', preferred_area='Jurong East', target_salary=6000))
    results = matcher.search(profile())
    missing = next(x for x in results if x.job.job_id == 'd')
    assert 'preferred_area' in missing.unknown_fields
    assert any('信息覆盖率：45%' in r for r in missing.match_reasons)
    assert any('优先因素待核实：薪酬' in r for r in missing.match_reasons)
    assert results[0].job.job_id == 'b'


def test_known_other_area_not_unknown():
    matcher = SingaporeJobMatcher(Source())
    matcher.configure_ranking(MatchingPolicy.preset('location', preferred_area='Jurong East', target_salary=6000))
    results = matcher.search(profile())
    other = next(x for x in results if x.job.job_id == 'b')
    assert 'preferred_area' not in other.unknown_fields
    assert any('信息覆盖率：100%' in r for r in other.match_reasons)
    assert results[0].job.job_id == 'a'
