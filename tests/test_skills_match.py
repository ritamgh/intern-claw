
from claw.scoring.skills import fuzzy_match_skills


def test_exact_match():
    assert fuzzy_match_skills(["Python"], ["Python"]) == 1.0


def test_case_insensitive():
    assert fuzzy_match_skills(["python"], ["PYTHON"]) == 1.0


def test_fuzzy_pytorch():
    assert fuzzy_match_skills(["Pytorch"], ["PyTorch"]) == 1.0


def test_no_match():
    assert fuzzy_match_skills(["COBOL"], ["Python", "React"]) == 0.0


def test_partial():
    ratio = fuzzy_match_skills(["Python", "COBOL"], ["Python"])
    assert ratio == 0.5


def test_empty_job():
    assert fuzzy_match_skills([], ["Python"]) == 0.0


def test_empty_profile():
    assert fuzzy_match_skills(["Python"], []) == 0.0


def test_multi_hit():
    ratio = fuzzy_match_skills(["Python", "FastAPI", "Docker"], ["Python", "FastAPI", "Docker"])
    assert ratio == 1.0
