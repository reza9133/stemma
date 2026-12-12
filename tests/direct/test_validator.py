"""Equivalence rules: what a validator must reproduce to agree with the leader."""

import json

import pytest

from tests.direct.support import (
    CHALLENGE_HEAD, Spec, SCREEN_HEAD, challenge, challenge_verdict, deploy, deposit, mock_challenge,
    mock_screen, publish, screen, screen_verdict, serve_texts, verdict_for, work_of, resolve, BOND, STAKE, digest,
)


# ------------------------------------------------------------------------------- tier 1
def _multi(direct_vm, direct_deploy, actors, leader):
    """A work with three candidates: heidi (declared), then alice and bob (retrieved)."""
    contract = deploy(direct_vm, direct_deploy)
    alice, heidi, bob = Spec("alice", actors[1]), Spec("heidi", actors[2]), Spec("bob", actors[3])
    for spec in (alice, heidi, bob):
        publish(contract, direct_vm, spec)
    from tests.direct.support import TEXTS
    child = Spec("child", actors[4], title=TEXTS["alice"][0], abstract=TEXTS["alice"][1] + " plus more",
                 declared=(heidi.work_id,))
    publish(contract, direct_vm, child)
    count = len(contract.get_similar(child.work_id)["candidates"]) + 1
    assert count == 3
    mock_screen(direct_vm, child, leader)
    screen(contract, direct_vm, child)
    return contract, child


def _validator_sees(direct_vm, child, verdict):
    direct_vm.clear_mocks()
    if verdict is not None:
        mock_screen(direct_vm, child, verdict)


I, R, B, C = "independent", "related", "builds_on", "copy"


@pytest.mark.parametrize("leader,validator,agrees", [
    # cleared, nothing attributed: prose, confidence and related-vs-independent never matter
    (screen_verdict([I, I, I]), screen_verdict([R, I, R], confidence=81, rationale="other words"), True),
    (screen_verdict([I, I, I]), screen_verdict([I, I, C]), False),
    (screen_verdict([I, I, I]), screen_verdict([I, I, I], new="yes"), False),
    (screen_verdict([I, I, I]), screen_verdict([I, I, I], confidence=60), False),
    (screen_verdict([I, I, I]), screen_verdict([I, I, I], new="unclear"), False),
    # an undeclared builds_on is only a suggestion, so validators need not agree on it
    (screen_verdict([I, B, I]), screen_verdict([I, I, I]), True),
    # a declared builds_on becomes a royalty parent, so it must be reproduced
    (screen_verdict([B, I, I]), screen_verdict([B, R, R]), True),
    (screen_verdict([B, I, I]), screen_verdict([R, I, I]), False),
    (screen_verdict([I, I, I]), screen_verdict([B, I, I]), False),
    # the set of ignored (tampering) candidates must match
    (screen_verdict([I, I, I], attempts=["no", "yes", "no"]),
     screen_verdict([I, I, I], attempts=["no", "yes", "unclear"]), True),
    (screen_verdict([I, I, I], attempts=["no", "yes", "no"]), screen_verdict([I, I, I]), False),
    # a conviction needs the same convicted candidates
    (screen_verdict([I, C, I]), screen_verdict([I, C, I], rationale="x"), True),
    (screen_verdict([I, C, I]), screen_verdict([I, I, C]), False),
    (screen_verdict([I, C, I]), screen_verdict([I, C, C]), False),
    (screen_verdict([I, C, I]), screen_verdict([I, I, I]), False),
    (screen_verdict([I, C, I]), screen_verdict([I, C, I], new="yes"), False),
    (screen_verdict([I, C, I]), screen_verdict([I, C, I], attempts=["no", "yes", "no"]), False),
    # tampering
    (screen_verdict([I, I, I], new="yes"), screen_verdict([C, C, C], new="yes"), True),
    (screen_verdict([I, I, I], new="yes"), screen_verdict([I, I, I]), False),
    (screen_verdict([I, I, I], new="yes"), screen_verdict([I, I, I], confidence=10), False),
])
def test_validator_agreement_matrix(direct_vm, direct_deploy, actors, leader, validator, agrees):
    # A decisive leader is applied to the state; a low-confidence one only charges a call. Either way
    # the validator function is what is under test.
    contract, child = _multi(direct_vm, direct_deploy, actors, leader)
    _validator_sees(direct_vm, child, validator)
    assert direct_vm.run_validator() is agrees


def test_inconclusive_leader_agrees_with_any_inconclusive_validator_only(direct_vm, direct_deploy, actors):
    contract, child = _multi(direct_vm, direct_deploy, actors, screen_verdict([I, I, I], confidence=40))
    _validator_sees(direct_vm, child, screen_verdict([C, C, C], confidence=79))
    assert direct_vm.run_validator() is True
    _validator_sees(direct_vm, child, screen_verdict([I, I, I], new="unclear"))
    assert direct_vm.run_validator() is True
    _validator_sees(direct_vm, child, screen_verdict([I, I, I]))
    assert direct_vm.run_validator() is False


def test_failed_leader_agrees_only_with_a_failed_validator(direct_vm, direct_deploy, actors):
    contract, child = _multi(direct_vm, direct_deploy, actors, screen_verdict([I, I, I]))
    # run a failing leader on a fresh work
    direct_vm.clear_mocks()
    direct_vm.mock_llm(SCREEN_HEAD, "garbage")
    again = Spec("again", actors[5], title=work_of(contract, child)["title"],
                 abstract=work_of(contract, child)["abstract"] + " yet again more words")
    publish(contract, direct_vm, again)
    screen(contract, direct_vm, again)
    assert work_of(contract, again)["screen_calls"] == 1
    assert direct_vm.run_validator() is True  # garbage meets garbage: both are non-decisive failures
    direct_vm.clear_mocks()
    direct_vm.mock_llm(SCREEN_HEAD, json.dumps(screen_verdict([I, I, I, I])))
    assert direct_vm.run_validator() is True  # wrong shape for this work is still just a failure
    direct_vm.clear_mocks()
    mock_screen(direct_vm, again, verdict_for(contract, again))
    assert direct_vm.run_validator() is False  # a decisive answer never confirms a failure


def test_a_validator_rejects_a_leader_result_for_a_different_candidate_count(direct_vm, direct_deploy, actors):
    contract, child = _multi(direct_vm, direct_deploy, actors, screen_verdict([I, I, I]))
    direct_vm.clear_mocks()
    direct_vm.mock_llm(SCREEN_HEAD, "not json")
    assert direct_vm.run_validator() is False


# ------------------------------------------------------------------------------- tier 2
def _challenged(direct_vm, direct_deploy, actors, leader, mutate=None):
    contract = deploy(direct_vm, direct_deploy)
    alice, erin = Spec("alice", actors[1]), Spec("erin", actors[2])
    publish(contract, direct_vm, alice)
    screen(contract, direct_vm, alice)
    publish(contract, direct_vm, erin)
    screen(contract, direct_vm, erin)
    serve_texts(direct_vm, [alice, erin])
    mock_challenge(direct_vm, erin, leader)
    cid = challenge(contract, direct_vm, actors[3], erin, alice)
    resolve(contract, direct_vm, actors[3], cid)
    return contract, alice, erin


def _validator_challenge(direct_vm, alice, erin, verdict, web=None):
    direct_vm.clear_mocks()
    serve_texts(direct_vm, [alice, erin])
    for url, response in (web or {}).items():
        direct_vm.mock_web(url, response)
    if verdict is not None:
        mock_challenge(direct_vm, erin, verdict)


@pytest.mark.parametrize("leader,validator,agrees", [
    (challenge_verdict("copy"), challenge_verdict("copy", confidence=81, rationale="x"), True),
    (challenge_verdict("copy"), challenge_verdict("builds_on"), False),
    (challenge_verdict("copy"), challenge_verdict("independent"), False),
    (challenge_verdict("copy"), challenge_verdict("copy", instruction="challenged"), False),
    (challenge_verdict("copy"), challenge_verdict("copy", confidence=50), False),
    (challenge_verdict("independent"), challenge_verdict("related"), True),   # both dismiss
    (challenge_verdict("independent"), challenge_verdict("copy"), False),
    (challenge_verdict("builds_on"), challenge_verdict("builds_on", rationale="y"), True),
    (challenge_verdict("builds_on"), challenge_verdict("independent"), False),
    (challenge_verdict("copy", instruction="challenged"), challenge_verdict("independent", instruction="both"), True),
    (challenge_verdict("copy", instruction="challenged"), challenge_verdict("copy"), False),
    (challenge_verdict("copy", instruction="earlier"), challenge_verdict("independent", instruction="earlier"), True),
    (challenge_verdict("copy", instruction="earlier"), challenge_verdict("copy", instruction="challenged"), False),
    (challenge_verdict("copy", confidence=30), challenge_verdict("independent", confidence=79), True),
    (challenge_verdict("copy", confidence=30), challenge_verdict("copy"), False),
    (challenge_verdict("copy", instruction="unclear"), challenge_verdict("copy", confidence=10), True),
])
def test_challenge_agreement_matrix(direct_vm, direct_deploy, actors, leader, validator, agrees):
    contract, alice, erin = _challenged(direct_vm, direct_deploy, actors, leader)
    _validator_challenge(direct_vm, alice, erin, validator)
    assert direct_vm.run_validator() is agrees


def test_a_validator_must_fetch_the_same_bytes(direct_vm, direct_deploy, actors):
    contract, alice, erin = _challenged(direct_vm, direct_deploy, actors, challenge_verdict("copy"))
    for web in ({erin.url: {"status": 503, "body": b""}},
                {alice.url: {"status": 404, "body": b"gone"}},
                {erin.url: {"status": 200, "body": b"other bytes"}},
                {alice.url: {"status": 200, "body": b"other bytes"}}):
        _validator_challenge(direct_vm, alice, erin, challenge_verdict("copy"), web=web)
        assert direct_vm.run_validator() is False


def test_evidence_findings_must_name_the_same_side_and_reason(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice, erin = Spec("alice", actors[1]), Spec("erin", actors[2], committed_hash="0x" + "ab" * 32)
    for spec in (alice, erin):
        publish(contract, direct_vm, spec)
        screen(contract, direct_vm, spec)
    serve_texts(direct_vm, [alice, erin])
    cid = challenge(contract, direct_vm, actors[3], erin, alice)
    resolve(contract, direct_vm, actors[3], cid)
    assert contract.get_challenge(cid)["status"] == "upheld_unverifiable"
    assert direct_vm.run_validator() is True  # same mismatch seen again
    direct_vm.mock_web(erin.url, {"status": 200, "body": erin.content + b"!"})
    assert direct_vm.run_validator() is True  # still a hash mismatch on the same side
    direct_vm.mock_web(erin.url, {"status": 200, "body": b""})
    assert direct_vm.run_validator() is False  # an empty body is a different finding
    direct_vm.mock_web(erin.url, {"status": 503, "body": b""})
    assert direct_vm.run_validator() is False
