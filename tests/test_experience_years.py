import pytest

from team_job_search import _experience_fit, _experience_range


@pytest.mark.parametrize("description, span", [
    ("Experience: 02-05 year(s)", (2, 5)),
    ("Experience: 00-02 year(s)", (0, 2)),
    ("Experience: Entry level", (0, 0)),
    ("Experience: > 10 years", (10, None)),
    ("At least 3 to 5 years of relevant experience", (3, 5)),
    ("Minimum 3-5 years of experience", (3, 5)),
    ("3+ years of professional experience", (3, None)),
    ("1–5+ years of relevant experience", (1, 5)),
    ("3 years of experience preferred", None),
    ("Python and SQL.", None),
])
def test_experience_range_reads_ranges(description, span):
    assert _experience_range(description) == span


def test_higher_minimum_wins_when_feed_and_text_disagree():
    assert _experience_range("We value 2 years of working experience.\n\nExperience: 03-15 year(s)") == (3, 15)
    # The FMMD posting: the feed says 00-05, the text asks for at least 3 to 5 years.
    fmmd = "At least 3 to 5 years of relevant experience in geospatial analysis.\n\nExperience: 00-05 year(s)"
    assert _experience_range(fmmd) == (3, 5)
    assert _experience_fit("Data Analyst", "Data Analyst, FMMD", fmmd) == (4, "要求 3–5 年经验")


@pytest.mark.parametrize("description, points, note", [
    ("Experience: Entry level", 10, "初级岗位，不要求经验"),
    ("Experience: 00-02 year(s)", 10, "要求 0–2 年经验"),
    ("Experience: 02-05 year(s)", 7, "要求 2–5 年经验"),
    ("Experience: 03-05 year(s)", 4, "要求 3–5 年经验"),
    ("Requires 7+ years experience.", 2, "要求至少 7 年经验"),
    ("Python and SQL.", 5, "未找到明确经验年限，按中性分处理"),
])
def test_points_follow_the_minimum_years(description, points, note):
    assert _experience_fit("Data Analyst", "Data Analyst", description) == (points, note)


def test_senior_title_still_gets_no_experience_points():
    assert _experience_fit("Data Analyst", "Senior Data Analyst", "Experience: 00-02 year(s)")[0] == 0
