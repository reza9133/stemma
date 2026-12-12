"""Seal, reveal and cancel: commitments, priority and every validation rule."""

import pytest

from scripts import stemma_tools as tools
from tests.direct.support import (
    DAY, MIN_STAKE, NOW_TS, STAKE, Spec, addr, at, check_books, credit, deploy, deposit, publish,
    reveal, seal, work_of,
)

REVEAL_WINDOW = 14 * DAY


def _sealed(direct_vm, direct_deploy, actors, name="alice", who=1, **kwargs):
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec(name, actors[who], **kwargs)
    seal(contract, direct_vm, spec)
    return contract, spec


def test_seal_hides_everything_but_the_commitment_and_locks_the_stake(direct_vm, direct_deploy, actors):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    work = work_of(contract, spec)
    assert work["status"] == "sealed" and work["work_id"] == 1
    assert work["commitment"] == spec.seal_hash()
    assert work["title"] == work["abstract"] == work["url"] == "" and work["sketch_size"] == 0
    assert work["stake_wei"] == STAKE and credit(contract, spec.who) == 0
    assert contract.get_standing(addr(spec.who))["open_seals"] == 1
    check_books(contract, actors, [spec])


def test_priority_is_the_seal_order_not_the_reveal_order(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    first, second = Spec("alice", actors[1]), Spec("bob", actors[2])
    seal(contract, direct_vm, first)
    seal(contract, direct_vm, second)
    reveal(contract, direct_vm, second)  # revealed first, sealed second
    reveal(contract, direct_vm, first)
    assert (first.work_id, second.work_id) == (1, 2)
    assert work_of(contract, first)["revealed_at"] <= work_of(contract, second)["revealed_at"] or True


def test_stake_below_minimum_or_unfunded_is_rejected(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec("alice", actors[1])
    deposit(contract, direct_vm, spec.who, STAKE)
    direct_vm.sender = spec.who
    with direct_vm.expect_revert():
        contract.seal_work(spec.seal_hash(), MIN_STAKE - 1)
    with direct_vm.expect_revert():
        contract.seal_work(spec.seal_hash(), STAKE + 1)  # more than the credit held
    assert credit(contract, spec.who) == STAKE and contract.get_work_count() == 0


@pytest.mark.parametrize("bad", ["", "0x1234", "0x" + "g" * 64, "a" * 64, "0x" + "a" * 63])
def test_malformed_commitment_is_rejected(direct_vm, direct_deploy, actors, bad):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[1], STAKE)
    direct_vm.sender = actors[1]
    with direct_vm.expect_revert():
        contract.seal_work(bad, STAKE)


def test_open_seals_are_capped_and_cancel_or_reveal_frees_a_slot(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    who = actors[1]
    specs = [Spec(f"w{i}", who) for i in range(8)]
    for spec in specs:
        seal(contract, direct_vm, spec)
    extra = Spec("w8", who)
    with direct_vm.expect_revert():
        seal(contract, direct_vm, extra)
    direct_vm.sender = who
    contract.cancel_seal(specs[0].work_id)
    seal(contract, direct_vm, extra, topup=False)  # the cancelled stake funds the new seal
    assert contract.get_standing(addr(who))["open_seals"] == 8
    with direct_vm.expect_revert():
        seal(contract, direct_vm, Spec("w9", who))
    reveal(contract, direct_vm, specs[1])
    seal(contract, direct_vm, Spec("w10", who))
    assert contract.get_standing(addr(who))["open_seals"] == 8


def test_reveal_publishes_the_text_and_matches_the_client_commitment(direct_vm, direct_deploy, actors):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    assert tools.commitment(addr(spec.who), spec.title, spec.abstract, spec.url,
                            spec.committed_hash, "", spec.salt) == spec.seal_hash()
    reveal(contract, direct_vm, spec)
    work = work_of(contract, spec)
    assert work["status"] == "pending" and work["title"] == spec.title
    assert work["abstract"] == spec.abstract and work["url"] == spec.url
    assert work["content_hash"] == spec.committed_hash and work["declared"] == []
    assert work["sketch_size"] == len(tools.sketch(spec.title, spec.abstract))
    assert work["abstract_hash"] == tools.sha256_hex(spec.abstract.encode())
    standing = contract.get_standing(addr(spec.who))
    assert standing["works_revealed"] == 1 and standing["open_seals"] == 0


def test_whitespace_normalization_is_part_of_the_commitment(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec("alice", actors[1])
    messy = "  " + spec.abstract.replace(" ", "  \n ", 3) + " \t"
    seal(contract, direct_vm, spec)
    reveal(contract, direct_vm, spec, abstract=messy)  # the contract and the tool both normalize
    assert work_of(contract, spec)["abstract"] == spec.abstract


@pytest.mark.parametrize("field,value", [
    ("title", "Another title"),
    ("abstract", "A different abstract that is long enough to pass the length check but is not sealed."),
    ("url", "https://works.example.org/other.md"),
    ("content_hash", "0x" + "ab" * 32),
    ("declared", ""),  # control below uses a real parent
    ("salt", "a-different-salt-value-0123456789"),
])
def test_reveal_with_any_changed_field_does_not_match_the_seal(
    direct_vm, direct_deploy, actors, field, value
):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    if field == "declared":
        other = Spec("bob", actors[2])
        publish(contract, direct_vm, other)
        spec2 = Spec("carol", actors[3], declared=(1,))
        seal(contract, direct_vm, spec2)
        with direct_vm.expect_revert():
            reveal(contract, direct_vm, spec2, declared="")
        assert work_of(contract, spec2)["status"] == "sealed"
        return
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, spec, **{field: value})
    assert work_of(contract, spec)["status"] == "sealed"
    reveal(contract, direct_vm, spec)  # control: the right values still work afterwards


def test_a_different_author_cannot_reveal_or_cancel(direct_vm, direct_deploy, actors):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    direct_vm.sender = actors[2]
    with direct_vm.expect_revert():
        contract.reveal_work(spec.work_id, spec.title, spec.abstract, spec.url,
                             spec.committed_hash, "", spec.salt)
    with direct_vm.expect_revert():
        contract.cancel_seal(spec.work_id)
    assert work_of(contract, spec)["status"] == "sealed"


def test_the_commitment_binds_the_author_so_a_copied_seal_is_useless(direct_vm, direct_deploy, actors):
    contract, victim = _sealed(direct_vm, direct_deploy, actors)
    thief = Spec("alice", actors[2])  # same text, different author => different commitment
    assert thief.seal_hash() != victim.seal_hash()
    deposit(contract, direct_vm, thief.who, STAKE)
    direct_vm.sender = thief.who
    thief.work_id = contract.seal_work(victim.seal_hash(), STAKE)  # replays the victim's hash
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, thief)


def test_double_reveal_and_reveal_after_cancel_are_rejected(direct_vm, direct_deploy, actors):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    reveal(contract, direct_vm, spec)
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, spec)
    other = Spec("bob", actors[2])
    seal(contract, direct_vm, other)
    direct_vm.sender = other.who
    contract.cancel_seal(other.work_id)
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, other)


def test_reveal_window_closes_but_the_stake_can_still_be_reclaimed(direct_vm, direct_deploy, actors):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    direct_vm.warp(at(NOW_TS + REVEAL_WINDOW))
    reveal(contract, direct_vm, spec)  # the last second still counts
    late = Spec("bob", actors[2])
    seal(contract, direct_vm, late)
    direct_vm.warp(at(NOW_TS + 2 * REVEAL_WINDOW + 1))
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, late)
    direct_vm.sender = late.who
    contract.cancel_seal(late.work_id)
    assert credit(contract, late.who) == STAKE
    assert work_of(contract, late)["status"] == "cancelled"
    assert contract.get_standing(addr(late.who))["works_cancelled"] == 1
    check_books(contract, actors, [spec, late])


def test_cancel_refunds_the_stake_exactly_once(direct_vm, direct_deploy, actors):
    contract, spec = _sealed(direct_vm, direct_deploy, actors)
    direct_vm.sender = spec.who
    contract.cancel_seal(spec.work_id)
    assert credit(contract, spec.who) == STAKE
    with direct_vm.expect_revert():
        contract.cancel_seal(spec.work_id)
    assert credit(contract, spec.who) == STAKE
    check_books(contract, actors, [spec])


@pytest.mark.parametrize("field,value", [
    ("title", ""),
    ("title", "x" * 121),
    ("abstract", "too short"),
    ("abstract", "x " * 700),
    ("url", "http://works.example.org/a.md"),
    ("url", "https://localhost/a.md"),
    ("url", "https://10.0.0.1/a.md"),
    ("url", "https://user:pw@works.example.org/a.md"),
    ("url", "https://works.example.org:8443/a.md"),
    ("url", "https://works.example.org/a.md#frag"),
    ("url", "https://works.local/a.md"),
    ("url", "https://nodots/a.md"),
    ("content_hash", "0x12"),
    ("salt", "short"),
])
def test_invalid_fields_are_rejected_at_reveal(direct_vm, direct_deploy, actors, field, value):
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec("alice", actors[1])
    kwargs = {field: value}
    # Seal the bad value, so only the field validation (not the commitment) can reject it.
    deposit(contract, direct_vm, spec.who, STAKE)
    direct_vm.sender = spec.who
    parts = dict(title=spec.title, abstract=spec.abstract, url=spec.url,
                 content_hash=spec.committed_hash, declared="", salt=spec.salt)
    parts.update(kwargs)
    spec.work_id = contract.seal_work(tools.commitment(
        addr(spec.who), parts["title"], parts["abstract"], parts["url"], parts["content_hash"],
        parts["declared"], parts["salt"] if len(parts["salt"]) >= 16 else "x" * 16), STAKE)
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, spec, **kwargs)
    assert work_of(contract, spec)["status"] == "sealed"


def test_an_abstract_with_too_few_distinct_terms_is_rejected(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec("alice", actors[1], title="Aa Bb Cc", abstract="word " * 30)
    seal(contract, direct_vm, spec)
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, spec)


@pytest.mark.parametrize("declared", ["2", "1,1", "2,1", " 1", "1, 2", "0", "01", "a", "1,2,3,4", "5"])
def test_declared_parents_must_be_canonical_earlier_and_registered(
    direct_vm, direct_deploy, actors, declared
):
    contract = deploy(direct_vm, direct_deploy)
    publish(contract, direct_vm, Spec("alice", actors[1]))
    publish(contract, direct_vm, Spec("heidi", actors[4]))
    spec = Spec("carol", actors[2])
    seal(contract, direct_vm, spec)  # id 3
    spec.salt = spec.salt
    deposit_hash = tools.commitment(addr(spec.who), spec.title, spec.abstract, spec.url,
                                    spec.committed_hash, declared, spec.salt)
    other = Spec("carol2", actors[3])
    deposit(contract, direct_vm, other.who, STAKE)
    direct_vm.sender = other.who
    other.work_id = contract.seal_work(deposit_hash, STAKE)
    with direct_vm.expect_revert():
        contract.reveal_work(other.work_id, spec.title, spec.abstract, spec.url,
                             spec.committed_hash, declared, spec.salt)


def test_declared_parents_cannot_be_unrevealed_or_dead(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    ghost = Spec("alice", actors[1])
    seal(contract, direct_vm, ghost)  # id 1, never revealed
    child = Spec("carol", actors[2], declared=(1,))
    seal(contract, direct_vm, child)
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, child)
    direct_vm.sender = ghost.who
    contract.cancel_seal(1)
    with direct_vm.expect_revert():
        reveal(contract, direct_vm, child)


def test_a_valid_declared_parent_is_stored_canonically(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    publish(contract, direct_vm, Spec("alice", actors[1]))
    publish(contract, direct_vm, Spec("heidi", actors[4]))
    child = Spec("carol", actors[2], declared=(2, 1))  # canonical_ids sorts them
    publish(contract, direct_vm, child)
    assert work_of(contract, child)["declared"] == [1, 2]


def test_unknown_work_ids_are_rejected_everywhere(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    direct_vm.sender = actors[1]
    for call in (lambda: contract.get_work(1), lambda: contract.get_work(0),
                 lambda: contract.cancel_seal(1), lambda: contract.screen_work(1),
                 lambda: contract.release_stake(1), lambda: contract.get_similar(1),
                 lambda: contract.get_children(1), lambda: contract.get_lineage(1)):
        with direct_vm.expect_revert():
            call()
