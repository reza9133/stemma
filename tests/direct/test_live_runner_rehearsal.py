"""Rehearse the whole live scenario offline against Direct Mode before spending real network time."""

import json
from types import SimpleNamespace

import pytest

from scripts import live_e2e
from tests.direct.support import (
    NOW_TS, at, challenge_verdict, deploy, mock_challenge, mock_screen, screen_verdict, try_call,
)

BASE_URL = "https://fixtures.example.org/stemma/"
SIMULATED_NET_FEE = 2 * 10**14


class DirectChain(live_e2e.Chain):
    """The runner's Chain interface on top of Direct Mode, with a virtual clock and balances."""

    def __init__(self, vm, contract, actors):
        self.vm, self.contract = vm, contract
        self.people = {name: actors[index + 1] for index, name in enumerate(live_e2e.ACCOUNTS)}
        self.clock = NOW_TS
        self.balances = {}

    def now(self):
        return self.clock

    def sleep_until(self, timestamp, reason):
        if timestamp > self.clock:
            self.clock = timestamp
            self.vm.warp(at(self.clock))

    def address(self, name):
        return "0x" + self.people[name].hex()

    def balance(self, name_or_address):
        return self.balances.get(name_or_address, 0)

    def fund(self, name, wei):
        self.balances[name] = self.balances.get(name, 0) + wei
        return True

    def read(self, function, args):
        return json.loads(json.dumps(getattr(self.contract, function)(*args)))

    def write(self, name, function, args, value=0, label="", expect="success"):
        record = live_e2e.TxRecord(label or function, self.address(name), function, expected=expect)
        self.clock += 20
        self.vm.warp(at(self.clock))
        self.vm.sender = self.people[name]
        self.vm.value = value
        credit = int(self.contract.get_available_credit(self.address(name)))
        ok = try_call(self.vm, lambda: getattr(self.contract, function)(*args))
        self.vm.value = 0
        record.result = "FINISHED_WITH_RETURN" if ok else "FINISHED_WITH_ERROR"
        record.tx_hash = "0x" + "00" * 32
        # Direct Mode does not move native value, so the contract's balance is mirrored by hand.
        held = self.vm._balances.get(self.vm._contract_address, 0)
        if ok and value:
            self.balances[name] = self.balances.get(name, 0) - value
            self.vm.deal(self.vm._contract_address, held + value)
        if ok and function == "withdraw_credit":
            self.balances[name] = self.balances.get(name, 0) + credit - SIMULATED_NET_FEE
            self.vm.deal(self.vm._contract_address, held - credit)
        return record


def _fixtures():
    return live_e2e.load_fixtures(BASE_URL, verify=False)


def _install_mocks(vm, fixtures, overrides=None):
    for item in fixtures.values():
        vm.mock_web(item["url"], {"status": 200, "body": item["bytes"]})
    title = {name: SimpleNamespace(title=item["title"]) for name, item in fixtures.items()}
    mock_screen(vm, title["carol"], screen_verdict(["builds_on"], rationale="Extends alice's model to rye."))
    mock_screen(vm, title["bob"], screen_verdict(["copy", "independent"], rationale="Reworded copy."))
    mock_screen(vm, title["dave"], screen_verdict(["independent"] * 3, new="yes", rationale="Addresses the reviewer."))
    mock_challenge(vm, title["erin"], challenge_verdict("copy", rationale="Paraphrase of alice."),
                   earlier=title["alice"])
    mock_challenge(vm, title["carol"], challenge_verdict("independent", rationale="Unrelated fields."),
                   earlier=title["heidi"])


def _run(direct_vm, direct_deploy, actors, mutate=None, allow_existing=False):
    contract = deploy(direct_vm, direct_deploy)
    fixtures = _fixtures()
    _install_mocks(direct_vm, fixtures)
    if mutate:
        mutate(direct_vm, fixtures)
    chain = DirectChain(direct_vm, contract, actors)
    state = {"run_id": "rehearsal", "salts": {name: live_e2e.new_salt() for name in live_e2e.AUTHORS}, "keys": {}}
    report = live_e2e.Report()
    scenario = live_e2e.Scenario(chain, report, fixtures, state, None, allow_existing)
    return contract, scenario, report


def _failures(report):
    return [(c.section, c.name, c.expected, c.observed) for c in report.checks if not c.passed]


def test_the_whole_live_scenario_passes_against_direct_mode(direct_vm, direct_deploy, actors, monkeypatch):
    monkeypatch.setattr(live_e2e.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(live_e2e, "BALANCE_SETTLE_SECONDS", 0)
    contract, scenario, report = _run(direct_vm, direct_deploy, actors)
    scenario.run()
    assert _failures(report) == []
    assert len(report.checks) >= 100
    sections = {check.section for check in report.checks}
    assert len(sections) >= 9
    # every promise the runner makes about the end state is also true when read back directly
    statuses = {name: contract.get_work(scenario.ids[name])["status"] for name in live_e2e.AUTHORS}
    assert statuses == live_e2e.EXPECTED_STATUS
    assert contract.get_accounting()["total_credits"] == 0
    assert set(scenario.findings) >= {"alice", "carol", "bob", "dave", "challenge:erin", "challenge:carol"}


def test_a_non_empty_contract_is_refused_unless_explicitly_allowed(direct_vm, direct_deploy, actors, monkeypatch):
    monkeypatch.setattr(live_e2e.time, "sleep", lambda seconds: None)
    contract, scenario, report = _run(direct_vm, direct_deploy, actors)
    from tests.direct.support import Spec, publish
    publish(contract, direct_vm, Spec("zzz", actors[20]))
    with pytest.raises(live_e2e.ChainError, match="already holds 1 work"):
        scenario.run()


def test_the_runner_notices_when_the_model_disagrees_with_the_fixture(direct_vm, direct_deploy, actors, monkeypatch):
    monkeypatch.setattr(live_e2e.time, "sleep", lambda seconds: None)

    def mutate(vm, fixtures):
        vm.clear_mocks()
        for item in fixtures.values():
            vm.mock_web(item["url"], {"status": 200, "body": item["bytes"]})
        title = {name: SimpleNamespace(title=item["title"]) for name, item in fixtures.items()}
        mock_screen(vm, title["carol"], screen_verdict(["related"]))     # does not confirm the parent
        mock_screen(vm, title["bob"], screen_verdict(["copy", "independent"]))
        mock_screen(vm, title["dave"], screen_verdict(["independent"] * 3, new="yes"))
        mock_challenge(vm, title["erin"], challenge_verdict("copy"), earlier=title["alice"])
        mock_challenge(vm, title["carol"], challenge_verdict("independent"), earlier=title["heidi"])

    contract, scenario, report = _run(direct_vm, direct_deploy, actors, mutate=mutate)
    scenario.run()
    failed = {name for _, name, _, _ in _failures(report)}
    assert any("declared parent is confirmed" in name for name in failed)
    assert not report.all_passed


def test_an_inconclusive_first_answer_is_retried_after_the_cooldown(direct_vm, direct_deploy, actors, monkeypatch):
    monkeypatch.setattr(live_e2e.time, "sleep", lambda seconds: None)
    contract, scenario, report = _run(direct_vm, direct_deploy, actors)
    scenario.phase_funding()
    scenario.phase_publish()
    for name in ("alice", "heidi"):
        scenario._screen_clear(name, "t")
    direct_vm.clear_mocks()
    for item in _fixtures().values():
        direct_vm.mock_web(item["url"], {"status": 200, "body": item["bytes"]})
    title = SimpleNamespace(title=_fixtures()["carol"]["title"])
    mock_screen(direct_vm, title, screen_verdict(["builds_on"], confidence=50))
    calls = []
    original = scenario.chain.sleep_until

    def swap_mock(timestamp, reason):
        calls.append(reason)
        direct_vm.clear_mocks()
        mock_screen(direct_vm, title, screen_verdict(["builds_on"]))
        original(timestamp, reason)

    scenario.chain.sleep_until = swap_mock
    work = scenario.screen_until_decided("carol", "carol", "t", "carol screens")
    assert work["status"] == "attributed" and work["screen_calls"] == 2
    assert calls == ["the screening cooldown"]


def test_main_runs_end_to_end_with_a_chain_factory_and_writes_reports(
    direct_vm, direct_deploy, actors, monkeypatch, tmp_path
):
    monkeypatch.setattr(live_e2e.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(live_e2e, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(live_e2e, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(live_e2e, "BALANCE_SETTLE_SECONDS", 0)
    contract = deploy(direct_vm, direct_deploy)
    _install_mocks(direct_vm, _fixtures())
    holder = {}

    def factory(state):
        holder["chain"] = DirectChain(direct_vm, contract, actors)
        return holder["chain"]

    code = live_e2e.main(["--fixture-base-url", BASE_URL, "--skip-fixture-check"], chain_factory=factory)
    assert code == 0
    reports = sorted((tmp_path / "reports").glob("live-e2e-*"))
    assert [p.suffix for p in reports] == [".json", ".md"]
    markdown = reports[1].read_text()
    assert "Stemma live end-to-end report - PASS" in markdown and "Validator findings" in markdown
    payload = json.loads(reports[0].read_text())
    assert payload["failed"] == 0 and payload["passed"] >= 100 and len(payload["transactions"]) > 30
    assert (tmp_path / "state" / "accounts.json").exists()


def test_check_only_stops_before_any_transaction(direct_vm, direct_deploy, actors, monkeypatch, tmp_path):
    monkeypatch.setattr(live_e2e, "REPORT_DIR", tmp_path / "reports")
    monkeypatch.setattr(live_e2e, "STATE_DIR", tmp_path / "state")
    contract = deploy(direct_vm, direct_deploy)
    chain = DirectChain(direct_vm, contract, actors)
    code = live_e2e.main(["--fixture-base-url", BASE_URL, "--skip-fixture-check", "--check-only"],
                         chain_factory=lambda state: chain)
    assert code == 0 and contract.get_work_count() == 0
