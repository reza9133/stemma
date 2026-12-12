"""Credit ledger: deposits, withdrawals and the accounting identity."""

from tests.direct.support import STAKE, Spec, addr, check_books, credit, deploy, deposit, seal


def test_info_describes_the_contract(direct_vm, direct_deploy):
    contract = deploy(direct_vm, direct_deploy)
    info = contract.get_info()
    assert info["name"] == "Stemma" and info["version"] == "0.4.0"
    assert {"sealed_priority", "sketch_retrieval", "abstract_screening", "full_text_challenges",
            "lineage_royalties", "standing"} <= set(info["features"])
    assert info["limits"]["min_confidence"] == 80


def test_deposit_credits_only_the_sender(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, actors[0], 5 * 10**14)
    assert credit(contract, actors[0]) == 5 * 10**14
    assert credit(contract, actors[1]) == 0
    check_books(contract, actors)


def test_zero_deposit_is_rejected(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    direct_vm.sender = actors[0]
    direct_vm.value = 0
    with direct_vm.expect_revert():
        contract.deposit_credit()


def test_withdraw_is_owner_only_and_clears_credit_first(direct_vm, direct_deploy, actors):
    owner, other = actors[0], actors[1]
    contract = deploy(direct_vm, direct_deploy)
    deposit(contract, direct_vm, owner, 5 * 10**14)
    direct_vm.sender = other
    with direct_vm.expect_revert():
        contract.withdraw_credit()
    direct_vm.sender = owner
    contract.withdraw_credit()
    assert credit(contract, owner) == 0
    assert contract.get_accounting()["total_credits"] == 0
    with direct_vm.expect_revert():
        contract.withdraw_credit()


def test_credit_locked_as_stake_cannot_also_be_withdrawn(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec("alice", actors[1])
    seal(contract, direct_vm, spec)
    assert credit(contract, spec.who) == 0
    direct_vm.sender = spec.who
    with direct_vm.expect_revert():
        contract.withdraw_credit()
    assert contract.get_accounting()["total_locked_stakes"] == STAKE


def test_invalid_credit_owner_text_is_rejected(direct_vm, direct_deploy):
    contract = deploy(direct_vm, direct_deploy)
    for bad in ("", "not-an-address", "0x" + "0" * 40):
        with direct_vm.expect_revert():
            contract.get_available_credit(bad)
    assert contract.get_available_credit(addr(b"\x01" * 20)) == 0
