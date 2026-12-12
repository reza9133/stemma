"""Royalty routing: 70% to the author, 30% shared by living verified parents."""

import pytest

from tests.direct.support import (
    NOW_TS, STAKE, TIP, Spec, addr, at, check_books, clear_pair, credit, deploy, publish, mock_screen,
    screen, tip, verdict_for, work_of,
)


def _cleared(contract, direct_vm, spec):
    publish(contract, direct_vm, spec)
    screen(contract, direct_vm, spec)
    return spec


def test_a_work_without_parents_pays_the_author_everything(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    tip(contract, direct_vm, actors[5], alice, TIP)
    assert credit(contract, alice.who) == TIP
    assert work_of(contract, alice)["tips_wei"] == TIP
    standing = contract.get_standing(addr(alice.who))
    assert standing["royalties_wei"] == TIP and standing["lineage_royalties_wei"] == 0
    assert contract.get_standing(addr(actors[5]))["tips_given_wei"] == TIP
    check_books(contract, actors, [alice])


def test_a_single_verified_parent_receives_thirty_percent(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    carol = clear_pair(contract, direct_vm, alice, Spec("carol", actors[2], declared=(1,)))
    assert work_of(contract, carol)["status"] == "attributed"
    tip(contract, direct_vm, actors[5], carol, 10**15)
    assert credit(contract, alice.who) == 3 * 10**14
    assert credit(contract, carol.who) == 7 * 10**14
    assert work_of(contract, carol)["tips_wei"] == 10**15 and work_of(contract, alice)["tips_wei"] == 0
    assert contract.get_standing(addr(alice.who))["lineage_royalties_wei"] == 3 * 10**14
    assert contract.get_standing(addr(carol.who))["royalties_wei"] == 7 * 10**14
    check_books(contract, actors, [alice, carol])


def test_several_parents_share_equally_and_the_dust_stays_with_the_author(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    parents = [_cleared(contract, direct_vm, Spec(f"p{i}", actors[i + 1])) for i in range(3)]
    child = Spec("child", actors[5], declared=(1, 2, 3))
    publish(contract, direct_vm, child)
    mock_screen(direct_vm, child, verdict_for(contract, child, {1: "builds_on", 2: "builds_on", 3: "builds_on"}))
    screen(contract, direct_vm, child)
    assert work_of(contract, child)["parents"] == [1, 2, 3]
    amount = 10**15 + 1  # 30% = 300000000000000 (+0), split in three, with remainder dust
    tip(contract, direct_vm, actors[9], child, amount)
    each = amount * 3000 // 10000 // 3
    assert [credit(contract, p.who) for p in parents] == [each, each, each]
    assert credit(contract, child.who) == amount - 3 * each
    assert sum(credit(contract, a) for a in actors) == amount
    check_books(contract, actors, parents + [child])


def test_a_dead_parent_is_skipped_and_its_share_goes_to_the_author(direct_vm, direct_deploy, actors):
    from tests.direct.support import challenge, challenge_verdict, mock_challenge, resolve, serve_texts
    contract = deploy(direct_vm, direct_deploy)
    origin = _cleared(contract, direct_vm, Spec("origin", actors[6]))     # id 1
    parent_a = _cleared(contract, direct_vm, Spec("p0", actors[1]))        # id 2
    parent_b = _cleared(contract, direct_vm, Spec("p1", actors[2]))        # id 3
    child = Spec("child", actors[5], declared=(2, 3))
    publish(contract, direct_vm, child)
    mock_screen(direct_vm, child, verdict_for(contract, child, {2: "builds_on", 3: "builds_on"}))
    screen(contract, direct_vm, child)
    assert work_of(contract, child)["parents"] == [2, 3]
    # parent_b is revoked through the real challenge flow
    serve_texts(direct_vm, [origin, parent_b])
    mock_challenge(direct_vm, parent_b, challenge_verdict("copy"), earlier=origin)
    cid = challenge(contract, direct_vm, actors[7], parent_b, origin)
    resolve(contract, direct_vm, actors[7], cid)
    assert work_of(contract, parent_b)["status"] == "copy"
    before_a, before_child = credit(contract, parent_a.who), credit(contract, child.who)
    before_b = credit(contract, parent_b.who)
    tip(contract, direct_vm, actors[9], child, 10**15)
    share = 10**15 * 3000 // 10000  # only one living parent now: it takes the whole 30%
    assert credit(contract, parent_a.who) - before_a == share
    assert credit(contract, parent_b.who) == before_b  # the dead parent earns nothing
    assert credit(contract, child.who) - before_child == 10**15 - share
    check_books(contract, actors, [origin, parent_a, parent_b, child], [cid])


@pytest.mark.parametrize("prepare", ["sealed", "pending", "copy", "rejected"])
def test_only_cleared_works_can_be_tipped(direct_vm, direct_deploy, actors, prepare):
    from tests.direct.support import seal
    contract = deploy(direct_vm, direct_deploy)
    alice = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    bob = Spec("bob", actors[2])
    if prepare == "sealed":
        seal(contract, direct_vm, bob)
    else:
        publish(contract, direct_vm, bob)
        if prepare == "copy":
            mock_screen(direct_vm, bob, verdict_for(contract, bob, {1: "copy"}))
            screen(contract, direct_vm, bob)
        elif prepare == "rejected":
            mock_screen(direct_vm, bob, verdict_for(contract, bob, new="yes"))
            screen(contract, direct_vm, bob)
    assert work_of(contract, bob)["status"] == prepare
    with direct_vm.expect_revert():
        tip(contract, direct_vm, actors[5], bob)
    assert credit(contract, bob.who) == 0


def test_tip_amount_rules(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    for amount in (0, 10**9 - 1):
        with direct_vm.expect_revert():
            tip(contract, direct_vm, actors[5], alice, amount)
    tip(contract, direct_vm, actors[5], alice, 10**9)
    assert credit(contract, alice.who) == 10**9
    with direct_vm.expect_revert():
        tip(contract, direct_vm, actors[5], 99, TIP)


def test_authors_can_tip_their_own_work_and_it_is_accounted_once(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = _cleared(contract, direct_vm, Spec("alice", actors[1]))
    tip(contract, direct_vm, alice.who, alice, TIP)
    assert credit(contract, alice.who) == TIP and contract.get_accounting()["total_credits"] == TIP
