"""Incentives and limits: what attacks cost, and what the documented caps actually do."""

import pytest

from tests.direct.support import (
    BOND, MIN_STAKE, STAKE, TEXTS, TIP, Spec, addr, challenge, challenge_verdict, check_books, clear_pair,
    credit, deploy, deposit, mock_challenge, mock_screen, publish, resolve, screen, serve_texts, tip,
    verdict_for, work_of,
)


def _cleared(contract, vm, spec):
    publish(contract, vm, spec)
    screen(contract, vm, spec)
    return spec


def test_a_sybil_plagiarist_who_challenges_their_own_copy_still_loses_seventy_percent(
    direct_vm, direct_deploy, actors
):
    contract = deploy(direct_vm, direct_deploy)
    victim = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    copier = _cleared(contract, direct_vm, Spec("erin", actors[2]))           # evades tier 1
    accomplice = actors[3]
    serve_texts(direct_vm, [victim, copier])
    mock_challenge(direct_vm, copier, challenge_verdict("copy"), earlier=victim)
    cid = challenge(contract, direct_vm, accomplice, copier, victim)
    resolve(contract, direct_vm, accomplice, cid)
    attacker_net = (credit(contract, accomplice) + credit(contract, copier.who)) - (STAKE + BOND)
    assert attacker_net == -(STAKE * 7000 // 10000)
    assert credit(contract, victim.who) == STAKE * 7000 // 10000
    check_books(contract, actors, [victim, copier], [cid])


def test_a_frivolous_challenger_loses_the_whole_bond_to_the_victim(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    a, b = (_cleared(contract, direct_vm, Spec(n, actors[i + 1])) for i, n in enumerate(("alice", "heidi")))
    serve_texts(direct_vm, [a, b])
    mock_challenge(direct_vm, b, challenge_verdict("independent"), earlier=a)
    cid = challenge(contract, direct_vm, actors[5], b, a)
    resolve(contract, direct_vm, actors[5], cid)
    assert credit(contract, actors[5]) == 0 and credit(contract, b.who) == BOND


def test_tips_already_paid_to_a_work_that_is_later_found_to_be_a_copy_are_not_clawed_back(
    direct_vm, direct_deploy, actors
):
    contract = deploy(direct_vm, direct_deploy)
    victim = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    copier = _cleared(contract, direct_vm, Spec("erin", actors[2]))
    tip(contract, direct_vm, actors[6], copier, TIP)
    assert credit(contract, copier.who) == TIP
    serve_texts(direct_vm, [victim, copier])
    mock_challenge(direct_vm, copier, challenge_verdict("copy"), earlier=victim)
    cid = challenge(contract, direct_vm, actors[3], copier, victim)
    resolve(contract, direct_vm, actors[3], cid)
    assert work_of(contract, copier)["status"] == "copy" and credit(contract, copier.who) == TIP
    with direct_vm.expect_revert():
        tip(contract, direct_vm, actors[6], copier, TIP)  # but no more tips are accepted
    check_books(contract, actors, [victim, copier], [cid])


def test_registering_ones_own_text_twice_is_a_copy_whose_stake_returns_to_the_same_author(
    direct_vm, direct_deploy, actors
):
    contract = deploy(direct_vm, direct_deploy)
    first = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    second = Spec("bob", actors[1], salt="same-author-second-registration-01")
    publish(contract, direct_vm, second)
    mock_screen(direct_vm, second, verdict_for(contract, second, {1: "copy"}))
    screen(contract, direct_vm, second)
    assert work_of(contract, second)["status"] == "copy"
    assert credit(contract, first.who) == STAKE  # the forfeit lands back with the same address
    check_books(contract, actors, [first, second])


def test_undisclosed_derivation_slash_is_proportional_to_the_remaining_stake(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    erin = Spec("erin", actors[2], stake=MIN_STAKE + 3)  # an awkward number: slash rounds down
    _cleared(contract, direct_vm, erin)
    serve_texts(direct_vm, [alice, erin])
    mock_challenge(direct_vm, erin, challenge_verdict("builds_on"), earlier=alice)
    cid = challenge(contract, direct_vm, actors[3], erin, alice)
    resolve(contract, direct_vm, actors[3], cid)
    slash = (MIN_STAKE + 3) * 2500 // 10000
    assert credit(contract, alice.who) == slash
    assert work_of(contract, erin)["stake_wei"] == MIN_STAKE + 3 - slash
    check_books(contract, actors, [alice, erin], [cid])


def test_the_parent_cap_voids_further_attributions(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parents = [_cleared(contract, direct_vm, Spec(f"p{i}", actors[1 + i])) for i in range(7)]   # ids 1..7
    child = Spec("child", actors[9], declared=(1, 2, 3))
    publish(contract, direct_vm, child)
    mock_screen(direct_vm, child, verdict_for(contract, child, {1: "builds_on", 2: "builds_on", 3: "builds_on"}))
    screen(contract, direct_vm, child)
    assert work_of(contract, child)["parents"] == [1, 2, 3]
    serve_texts(direct_vm, parents + [child])
    for earlier in parents[3:6]:  # attribute three more through tier 2 => six parents
        mock_challenge(direct_vm, child, challenge_verdict("builds_on"), earlier=earlier)
        cid = challenge(contract, direct_vm, actors[10], child, earlier)
        resolve(contract, direct_vm, actors[10], cid)
        assert contract.get_challenge(cid)["status"] == "upheld_attribution"
    assert work_of(contract, child)["parents"] == [1, 2, 3, 4, 5, 6]
    mock_challenge(direct_vm, child, challenge_verdict("builds_on"), earlier=parents[6])
    cid = challenge(contract, direct_vm, actors[10], child, parents[6])
    resolve(contract, direct_vm, actors[10], cid)
    assert contract.get_challenge(cid)["status"] == "void"
    assert contract.get_challenge(cid)["reason"] == "attribution_not_applicable"
    assert work_of(contract, child)["parents"] == [1, 2, 3, 4, 5, 6]
    # six verified parents share the 30% royalty equally
    before = [credit(contract, parent.who) for parent in parents[:6]]
    tip(contract, direct_vm, actors[11], child, 6 * 10**15)
    for parent, held in zip(parents[:6], before):
        assert credit(contract, parent.who) - held == 3 * 10**14  # 30% of 6e15, split six ways


def test_a_posting_list_holds_at_most_24_works_so_late_lookalikes_are_not_retrievable_through_it(
    direct_vm, direct_deploy, actors
):
    contract = deploy(direct_vm, direct_deploy)
    for index in range(30):
        who = actors[1 + index % 8]
        spec = Spec(f"w{index}", who, title=TEXTS["alice"][0], abstract=TEXTS["alice"][1],
                    salt=f"identical-works-salt-number-{index:04d}")
        spec.stake = MIN_STAKE
        publish(contract, direct_vm, spec)
        if index % 8 == 7:
            for earlier in range(max(1, index - 7), index + 1):
                pass  # keep open seals below the per-address cap by revealing immediately (done in publish)
    last = contract.get_similar(30)["candidates"]
    assert len(last) == 3 and all(c["work_id"] <= 24 for c in last)
    # a work beyond the cap is indexed under no shared entry, so nothing finds it
    later = contract.get_similar(25)["candidates"]
    assert all(c["work_id"] <= 24 for c in later)


def test_the_children_index_lists_at_most_64_but_counts_them_all(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parent = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    for index in range(66):
        who = actors[2 + index % 20]
        child = Spec(f"kid{index}", who, declared=(1,), stake=MIN_STAKE)
        publish(contract, direct_vm, child)
        mock_screen(direct_vm, child, verdict_for(contract, child, {1: "builds_on"}))
        screen(contract, direct_vm, child)
    view = contract.get_children(1)
    assert view["child_count"] == 66 and len(view["children"]) == 64
    assert view["children"] == list(range(2, 66))
    assert work_of(contract, parent)["child_count"] == 66
