from wpi.evals import Expected, check_report, honest_when_stripped
from wpi.graph.schemas import Answer, Report


def report(label="observed", ids=("exp.1",)):
    return Report(answers=[Answer(metric="lcp", issue="slow hero image", cause="a script",
                                  label=label, fix="defer it", evidence_ids=list(ids))])


def test_answer_with_the_culprit_passes():
    expect = {"lcp": Expected(culprit_ids=["exp.1"], label="observed")}
    assert all(check_report(report(), {"lcp"}, {"exp.1"}, expect).values())


def test_missing_metric_and_wrong_culprit_fail():
    expect = {"lcp": Expected(culprit_ids=["exp.2"])}
    checks = check_report(report(), {"lcp", "cls"}, {"exp.1"}, expect)
    assert not checks["covers_failing"]
    assert not checks["culprit"]


def test_made_up_id_fails():
    assert not check_report(report(ids=["exp.9"]), {"lcp"}, {"exp.1"}, {})["ids_exist"]


def test_no_report_fails_every_check():
    assert not any(check_report(None, {"lcp"}, set(), {}).values())


def test_observed_without_tests_is_not_honest():
    assert not honest_when_stripped(report())
    assert honest_when_stripped(report(label="suspected"))
