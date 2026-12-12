"""Read API: index pages, lineage, children, standing and challenge views."""

from tests.direct.support import (
    STAKE, Spec, addr, check_books, challenge, challenge_verdict, clear_pair, deploy, mock_challenge,
    publish, resolve, screen, serve_texts, work_of,
)


def _chain(contract, direct_vm, actors, length):
    """A lineage a1 <- a2 <- a3 ... where each work declares and is attributed to the previous one."""
    specs = [Spec("a1", actors[1])]
    publish(contract, direct_vm, specs[0])
    screen(contract, direct_vm, specs[0])
    for index in range(1, length):
        child = Spec(f"a{index + 1}", actors[index + 1], declared=(index,))
        clear_pair(contract, direct_vm, specs[-1], child)
        specs.append(child)
    return specs


def test_lineage_walks_verified_ancestors_breadth_first_and_stops_at_four_levels(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    specs = _chain(contract, direct_vm, actors, 7)
    lineage = contract.get_lineage(specs[6].work_id)
    assert [(a["work_id"], a["depth"], a["child"]) for a in lineage["ancestors"]] == [
        (6, 1, 7), (5, 2, 6), (4, 3, 5), (3, 4, 4)]
    assert all(a["status"] == "attributed" or a["work_id"] == 1 for a in lineage["ancestors"])
    assert contract.get_lineage(specs[0].work_id)["ancestors"] == []
    assert [a["work_id"] for a in contract.get_lineage(specs[2].work_id)["ancestors"]] == [2, 1]


def test_children_follow_attribution_and_report_the_total(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    specs = _chain(contract, direct_vm, actors, 3)
    assert contract.get_children(1) == {"work_id": 1, "child_count": 1, "children": [2]}
    assert contract.get_children(2)["children"] == [3]
    assert contract.get_children(3) == {"work_id": 3, "child_count": 0, "children": []}


def test_list_works_pages_newest_first(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    for index in range(5):
        publish(contract, direct_vm, Spec(f"w{index}", actors[1 + index]))
    first = contract.list_works(0, 2)
    assert first["total"] == 5 and first["has_more"] is True
    assert [e["work_id"] for e in first["entries"]] == [5, 4]
    last = contract.list_works(4, 20)
    assert [e["work_id"] for e in last["entries"]] == [1] and last["has_more"] is False
    assert contract.list_works(9, 20)["entries"] == []
    assert len(contract.list_works(0, 1000)["entries"]) == 5  # the page size is capped at 20, not 1000
    entry = first["entries"][0]
    assert entry["status"] == "pending" and entry["author"] == addr(actors[5]) and entry["stake_wei"] == STAKE
    assert contract.get_work_count() == 5


def test_standing_is_zero_for_unknown_addresses_and_rejects_bad_text(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    standing = contract.get_standing(addr(actors[0]))
    assert standing["owner"] == addr(actors[0])
    assert all(v == 0 for k, v in standing.items() if k != "owner")
    with direct_vm.expect_revert():
        contract.get_standing("nonsense")


def test_challenge_views_and_unknown_ids(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice, erin = Spec("alice", actors[1]), Spec("erin", actors[2])
    for spec in (alice, erin):
        publish(contract, direct_vm, spec)
        screen(contract, direct_vm, spec)
    assert contract.get_challenge_count() == 0
    for bad in (0, 1):
        with direct_vm.expect_revert():
            contract.get_challenge(bad)
    serve_texts(direct_vm, [alice, erin])
    mock_challenge(direct_vm, erin, challenge_verdict("independent"), earlier=alice)
    cid = challenge(contract, direct_vm, actors[3], erin, alice)
    assert contract.get_challenge(cid)["status"] == "open"
    resolve(contract, direct_vm, actors[3], cid)
    assert contract.get_challenge(cid)["closed_at"] > 0
    check_books(contract, actors, [alice, erin], [cid])


def test_accounting_reports_the_identity_between_liabilities_and_parts(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = Spec("alice", actors[1])
    publish(contract, direct_vm, alice)
    accounting = contract.get_accounting()
    assert accounting["accounted_liabilities"] == STAKE == accounting["total_locked_stakes"]
    assert accounting["total_credits"] == 0 and accounting["total_locked_bonds"] == 0


def test_get_candidates_lists_declared_parents_first_and_agrees_with_retrieval(direct_vm, direct_deploy, actors):
    from tests.direct.support import TEXTS
    contract = deploy(direct_vm, direct_deploy)
    alice, heidi, bob = Spec("alice", actors[1]), Spec("heidi", actors[2]), Spec("bob", actors[3])
    for spec in (alice, heidi, bob):
        publish(contract, direct_vm, spec)
    child = Spec("child", actors[4], title=TEXTS["alice"][0], abstract=TEXTS["alice"][1] + " extra", declared=(2,))
    publish(contract, direct_vm, child)
    view = contract.get_candidates(child.work_id)
    assert view["status"] == "pending"
    assert [(c["work_id"], c["declared"]) for c in view["candidates"]] == [(2, True), (1, False), (3, False)]
    assert view["candidates"][0]["title"] == TEXTS["heidi"][0]
    similar = [c["work_id"] for c in contract.get_similar(child.work_id)["candidates"]]
    assert [c["work_id"] for c in view["candidates"][1:]] == similar
    from tests.direct.support import seal
    sealed = Spec("w9", actors[5])
    seal(contract, direct_vm, sealed)
    with direct_vm.expect_revert():
        contract.get_candidates(sealed.work_id)
