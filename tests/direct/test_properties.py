"""Seeded stateful fuzzing: hostile random call sequences must never break the books."""

import json
import os
import random

import pytest

from tests.direct.support import (
    CHALLENGE_HEAD, DAY, NOW_TS, SCREEN_HEAD, STAKE, Spec, addr, at, candidate_ids, challenge_verdict,
    deploy, digest, screen_verdict,
)

SEEDS = list(range(int(os.environ.get("STEMMA_FUZZ_SEEDS", "12"))))
STEPS = 150
VOCAB = [f"lexeme{index:02d}x" for index in range(36)]
COVERAGE = {"runs": 0, "seal": 0, "reveal": 0, "screen": 0, "copy": 0, "cleared": 0, "challenge": 0,
            "resolve": 0, "upheld": 0, "tip": 0, "release": 0, "withdraw": 0, "expire": 0}


def _try(direct_vm, call):
    """Run a call that may legitimately revert; any exception that is not a revert is a real bug."""
    succeeded = False

    def wrapped():
        nonlocal succeeded
        call()
        succeeded = True

    try:
        with direct_vm.expect_revert():
            wrapped()
    except Exception:
        if not succeeded:
            raise
    return succeeded


def _new_spec(rng, number, who, parents):
    words = rng.sample(VOCAB, 14)
    return Spec(f"fz{number}", who, declared=tuple(parents), stake=rng.choice([10**14, 10**15, 3 * 10**15]),
                title=f"Fuzz work {number}", abstract="Fuzz study of " + " ".join(words) + " in detail")


def _random_screen_verdict(rng, contract, spec):
    ids = candidate_ids(contract, spec)
    if rng.random() < 0.65:  # mostly decisive and clean, so works really do get cleared
        relations = [rng.choice(["independent", "related", "builds_on"]) for _ in ids]
        return screen_verdict(relations, confidence=rng.choice([95, 90, 85]))
    relations = [rng.choice(["independent", "related", "builds_on", "copy"]) for _ in ids]
    attempts = [rng.choice(["no", "no", "no", "yes", "unclear"]) for _ in ids]
    return screen_verdict(relations, attempts, new=rng.choice(["no", "no", "no", "yes", "unclear"]),
                          confidence=rng.choice([95, 90, 85, 60, 0]))


def _check(contract, actors, specs, challenges, flow):
    accounting = contract.get_accounting()
    held = sum(contract.get_available_credit(addr(a)) for a in actors)
    assert held == accounting["total_credits"]
    stakes = sum(contract.get_work(s.work_id)["stake_wei"] for s in specs if s.work_id)
    assert stakes == accounting["total_locked_stakes"]
    bonds = sum(c["bond_wei"] for c in (contract.get_challenge(i) for i in challenges) if c["status"] == "open")
    assert bonds == accounting["total_locked_bonds"]
    # nothing is created or destroyed: everything that came in is held, locked or went out
    assert accounting["accounted_liabilities"] == flow["in"] - flow["out"]
    open_seals = {}
    for spec in specs:
        if not spec.work_id:
            continue
        work = contract.get_work(spec.work_id)
        if work["status"] == "sealed":
            open_seals[spec.who] = open_seals.get(spec.who, 0) + 1
        assert work["stake_wei"] <= spec.stake
        assert work["status"] in ("sealed", "pending", "cleared", "attributed", "copy", "rejected",
                                  "revoked", "cancelled")
        if work["status"] in ("cleared", "attributed"):
            assert work["decided_at"] > 0
        if work["status"] == "copy":
            assert work["stake_wei"] == 0 or work["reason"].startswith("unverifiable")
        assert (work["status"] == "attributed") == bool(work["parents"]) or work["status"] != "attributed" \
            and not work["parents"] or work["status"] in ("copy", "rejected", "revoked")
        assert work["open_challenge"] == 0 or contract.get_challenge(work["open_challenge"])["status"] == "open"
        for parent in work["parents"]:
            assert parent < work["work_id"]
            assert work["work_id"] in contract.get_children(parent)["children"]
        assert work["screen_calls"] <= 4
    for who in {s.who for s in specs}:
        standing = contract.get_standing(addr(who))
        assert standing["open_seals"] == open_seals.get(who, 0)
        assert standing["works_sealed"] == standing["works_revealed"] + standing["works_cancelled"] \
            + standing["open_seals"]
        assert standing["works_attributed"] <= standing["works_cleared"]
    for number in challenges:
        item = contract.get_challenge(number)
        assert item["resolve_calls"] <= 4
        assert (item["status"] == "open") == (contract.get_work(item["work_id"])["open_challenge"] == number)


@pytest.mark.parametrize("seed", SEEDS)
def test_random_call_sequences_conserve_value_and_keep_books_consistent(direct_vm, direct_deploy, actors, seed):
    rng = random.Random(seed)
    contract = deploy(direct_vm, direct_deploy)
    people = actors[1:9]
    specs, challenges = [], []
    flow = {"in": 0, "out": 0}
    clock = NOW_TS
    COVERAGE["runs"] += 1

    def serve_all(fail=None):
        direct_vm.clear_mocks()
        for spec in specs:
            body = spec.content
            response = {"status": 200, "body": body}
            if fail and fail[0] == spec.url:
                response = fail[1]
            direct_vm.mock_web(spec.url, response)

    for step in range(STEPS):
        action = rng.choices(
            ["deposit", "seal", "reveal", "cancel", "screen", "challenge", "resolve", "expire",
             "release", "tip", "withdraw", "warp"],
            weights=[8, 8, 18, 2, 18, 10, 12, 2, 4, 6, 3, 8])[0]
        who = rng.choice(people)
        if action == "deposit":
            amount = rng.choice([10**14, 10**15, 5 * 10**15])
            direct_vm.sender, direct_vm.value = who, amount
            contract.deposit_credit()
            direct_vm.value = 0
            flow["in"] += amount
        elif action == "seal":
            declared = []
            live = [s.work_id for s in specs if s.work_id and contract.get_work(s.work_id)["status"] in
                    ("pending", "cleared", "attributed")]
            if live and rng.random() < 0.5:
                declared = sorted(rng.sample(live, min(len(live), rng.choice([1, 1, 2]))))
            spec = _new_spec(rng, len(specs), who, declared)
            direct_vm.sender = who
            ok = _try(direct_vm, lambda: setattr(spec, "work_id", contract.seal_work(spec.seal_hash(), spec.stake)))
            if ok:
                specs.append(spec)
                COVERAGE["seal"] += 1
        elif action == "reveal" and specs:
            sealed = [s for s in specs if contract.get_work(s.work_id)["status"] == "sealed"]
            spec = rng.choice(sealed) if sealed and rng.random() < 0.85 else rng.choice(specs)
            direct_vm.sender = spec.who if rng.random() < 0.9 else who
            salt = spec.salt if rng.random() < 0.95 else "wrong-salt-wrong-salt-wrong"
            if _try(direct_vm, lambda: contract.reveal_work(spec.work_id, spec.title, spec.abstract, spec.url,
                                                           spec.committed_hash, spec.declared_text, salt)):
                COVERAGE["reveal"] += 1
        elif action == "cancel" and specs:
            spec = rng.choice(specs)
            direct_vm.sender = spec.who
            _try(direct_vm, lambda: contract.cancel_seal(spec.work_id))
        elif action == "screen" and specs:
            pending = [s for s in specs if contract.get_work(s.work_id)["status"] == "pending"]
            spec = rng.choice(pending) if pending else rng.choice(specs)
            direct_vm.clear_mocks()
            if rng.random() < 0.1:
                direct_vm.mock_llm(SCREEN_HEAD, "garbage")
            elif contract.get_work(spec.work_id)["status"] == "pending":
                direct_vm.mock_llm(SCREEN_HEAD, json.dumps(_random_screen_verdict(rng, contract, spec)))
            direct_vm.sender = spec.who if rng.random() < 0.7 else who
            if _try(direct_vm, lambda: contract.screen_work(spec.work_id)):
                COVERAGE["screen"] += 1
                status = contract.get_work(spec.work_id)["status"]
                COVERAGE["copy"] += status == "copy"
                COVERAGE["cleared"] += status in ("cleared", "attributed")
        elif action == "challenge" and len(specs) >= 2:
            live = [s for s in specs if contract.get_work(s.work_id)["status"] in ("cleared", "attributed")]
            if len(live) >= 2:
                later, earlier = rng.sample(live, 2)
                if later.work_id < earlier.work_id:
                    later, earlier = earlier, later
                direct_vm.sender, direct_vm.value = who, 10**14
                contract.deposit_credit()
                direct_vm.value = 0
                flow["in"] += 10**14
                direct_vm.sender = who
                holder = []
                if _try(direct_vm, lambda: holder.append(contract.challenge_work(later.work_id, earlier.work_id))):
                    challenges.append(holder[0])
                    COVERAGE["challenge"] += 1
        elif action == "resolve" and challenges:
            number = rng.choice(challenges)
            serve_all(fail=(rng.choice(specs).url, {"status": rng.choice([503, 404, 200]), "body": b"bad bytes"})
                      if rng.random() < 0.15 else None)
            if rng.random() < 0.1:
                direct_vm.mock_llm(CHALLENGE_HEAD, "garbage")
            elif rng.random() < 0.6:  # a clean, decisive verdict
                direct_vm.mock_llm(CHALLENGE_HEAD, json.dumps(challenge_verdict(
                    rng.choice(["independent", "related", "builds_on", "copy"]), confidence=92)))
            else:
                direct_vm.mock_llm(CHALLENGE_HEAD, json.dumps(challenge_verdict(
                    rng.choice(["independent", "related", "builds_on", "copy"]),
                    instruction=rng.choice(["none", "none", "earlier", "challenged", "both", "unclear"]),
                    confidence=rng.choice([95, 90, 60]))))
            direct_vm.sender = who
            if _try(direct_vm, lambda: contract.resolve_challenge(number)):
                COVERAGE["resolve"] += 1
                COVERAGE["upheld"] += contract.get_challenge(number)["status"].startswith("upheld")
        elif action == "expire" and challenges:
            number = rng.choice(challenges)
            direct_vm.sender = who
            if _try(direct_vm, lambda: contract.expire_challenge(number)):
                COVERAGE["expire"] += 1
        elif action == "release" and specs:
            spec = rng.choice(specs)
            direct_vm.sender = spec.who
            if _try(direct_vm, lambda: contract.release_stake(spec.work_id)):
                COVERAGE["release"] += 1
        elif action == "tip" and specs:
            spec = rng.choice(specs)
            amount = rng.choice([10**9, 10**15 + 7, 3 * 10**15 + 1])
            direct_vm.sender, direct_vm.value = who, amount
            before = contract.get_accounting()["total_credits"]
            ok = _try(direct_vm, lambda: contract.tip_work(spec.work_id))
            direct_vm.value = 0
            if ok:
                flow["in"] += amount
                COVERAGE["tip"] += 1
                assert contract.get_accounting()["total_credits"] == before + amount
        elif action == "withdraw":
            direct_vm.sender = who
            held = contract.get_available_credit(addr(who))
            if _try(direct_vm, lambda: contract.withdraw_credit()):
                flow["out"] += held
                COVERAGE["withdraw"] += 1
                assert contract.get_available_credit(addr(who)) == 0
        elif action == "warp":
            clock += rng.choice([60, 600, 3600, DAY, 9 * DAY, 31 * DAY])
            direct_vm.warp(at(clock))
        _check(contract, actors, specs, challenges, flow)


def test_the_fuzzer_actually_exercises_every_protocol_path():
    """Guard against a fuzzer that silently stops reaching the interesting states."""
    if COVERAGE["runs"] < len(SEEDS):
        pytest.skip("runs only together with the full seed set")
    for key in ("seal", "reveal", "screen", "copy", "cleared", "challenge", "resolve", "upheld", "tip",
                "release", "withdraw"):
        assert COVERAGE[key] > 0, f"the fuzzer never reached: {key} ({COVERAGE})"
