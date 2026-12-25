from app.cli.seed_demo import seed_demo
from app.cli.seed_maturity import seed
from app.services.calculations import CalculationService


def test_versioned_run(database):
    service = CalculationService(database)
    sid, pid = seed_demo(database)
    first = service.get(service.run_all(sid, pid))
    policy = first.maturity["policy"]
    fields = {"w_" + g: v for g, v in policy["groups"].items()}
    for c, rule in policy["metrics"].items():
        fields.update({c + "_" + k: v for k, v in rule.items()})
        fields[c + "_partial"] = "yes"
    fields.update(FRT_T="0", FRT_U="1")
    second = service.get(service.run_all(sid, pid, fields))
    old = service.get(first.run.id)
    assert old.maturity == first.maturity
    assert old.profile.id == pid != second.profile.id
    assert old.metric.score == 1 and 0 < second.metric.score < 1
    assert old.metric.raw_value == second.metric.raw_value == 1200
    assert old.prs[101].events[-1].event.id == second.prs[101].events[-1].event.id
    assert old.maturity["model"]["value"] is None
    assert service.run_all(sid, second.profile.id) != second.run.id


def test_study_inputs(database):
    a, b = map(CalculationService(database).get, seed(database))
    assert a.maturity["model"]["status"] == "full"
    assert b.maturity["model"]["status"] == "partial"
    assert b.profile.id == a.profile.id
    assert b.metrics["TCI"].admitted and not b.metrics["DDR"].admitted
    assert not b.prs and all(m.raw_value is None for m in b.metrics.values())
