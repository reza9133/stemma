"""The deterministic retrieval step: sketches, the inverted index and what it can and cannot see."""

from scripts import stemma_tools as tools
from tests.direct.support import TEXTS, Spec, deploy, publish, screen, work_of


def _sk(name):
    return tools.sketch(*TEXTS[name])


def test_fixture_overlaps_are_what_the_scenarios_assume():
    assert tools.shared_entries(_sk("alice"), _sk("bob")) >= 20          # near-verbatim copy
    assert tools.shared_entries(_sk("alice"), _sk("carol")) >= tools.MIN_SHARED   # extension
    assert tools.shared_entries(_sk("alice"), _sk("heidi")) < tools.MIN_SHARED    # unrelated
    assert tools.shared_entries(_sk("alice"), _sk("erin")) < tools.MIN_SHARED     # paraphrase
    assert tools.shared_entries(_sk("bob"), _sk("erin")) < tools.MIN_SHARED
    assert tools.shared_entries(_sk("alice"), _sk("dave")) >= tools.MIN_SHARED
    assert tools.shared_entries(_sk("carol"), _sk("dave")) >= tools.MIN_SHARED


def test_the_sketch_ignores_case_punctuation_and_short_or_stop_words():
    assert tools.sketch("A B", "The quick brown FOX, the quick brown fox! With and from.") == \
        tools.sketch("a b", "quick brown fox quick brown fox")
    assert tools.sketch("", "abc xyz and") == []
    assert len(tools.sketch("t", " ".join(f"token{i}" for i in range(200)))) == tools.SKETCH_SIZE


def test_the_contract_and_the_client_agree_on_the_sketch_size(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    for index, name in enumerate(("alice", "bob", "erin", "heidi")):
        spec = Spec(name, actors[index + 1])
        publish(contract, direct_vm, spec)
        assert work_of(contract, spec)["sketch_size"] == len(_sk(name))


def test_get_similar_reports_the_deterministic_candidates(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    names = ("alice", "heidi", "carol", "bob", "erin")
    specs = {n: Spec(n, actors[i + 1]) for i, n in enumerate(names)}
    for name in names:
        publish(contract, direct_vm, specs[name])
    similar = lambda n: {c["work_id"]: c["shared"] for c in contract.get_similar(specs[n].work_id)["candidates"]}
    assert similar("alice") == {}                      # nothing earlier
    assert similar("heidi") == {}                      # unrelated to alice
    assert set(similar("carol")) == {specs["alice"].work_id}
    assert similar("bob")[specs["alice"].work_id] >= 20
    assert similar("erin") == {}                       # the paraphrase evades lexical retrieval


def test_retrieval_returns_at_most_three_best_candidates_best_first(direct_vm, direct_deploy, actors):
    contract = deploy(direct_vm, direct_deploy)
    alice = Spec("alice", actors[1])
    publish(contract, direct_vm, alice)
    # Four progressively more diluted rewordings of alice's abstract.
    words = TEXTS["alice"][1].split()
    variants = []
    for index in range(4):
        text = " ".join(words[: len(words) - 6 * index]) + " " + " ".join(f"filler{index}x{j}" for j in range(6 * index))
        variants.append(Spec(f"v{index}", actors[index + 2], title=TEXTS["alice"][0], abstract=text))
    for spec in variants:
        publish(contract, direct_vm, spec)
    final = Spec("final", actors[7], title=TEXTS["alice"][0], abstract=TEXTS["alice"][1])
    publish(contract, direct_vm, final)
    found = contract.get_similar(final.work_id)["candidates"]
    assert len(found) == 3
    shared = [c["shared"] for c in found]
    assert shared == sorted(shared, reverse=True)


def test_a_dead_work_is_no_longer_retrieved(direct_vm, direct_deploy, actors):
    from tests.direct.support import mock_screen, screen_verdict
    contract = deploy(direct_vm, direct_deploy)
    alice, bob, again = Spec("alice", actors[1]), Spec("bob", actors[2]), Spec("bob", actors[3])
    again.name = "bob2"
    publish(contract, direct_vm, alice)
    publish(contract, direct_vm, bob)
    mock_screen(direct_vm, bob, screen_verdict(["copy"]))
    screen(contract, direct_vm, bob)
    assert work_of(contract, bob)["status"] == "copy"
    again = Spec("bob", actors[3], salt="another-salt-for-the-third-copy-1")
    publish(contract, direct_vm, again)
    ids = {c["work_id"] for c in contract.get_similar(again.work_id)["candidates"]}
    assert alice.work_id in ids and bob.work_id not in ids


def test_a_sealed_or_cancelled_work_has_no_similarity_view(direct_vm, direct_deploy, actors):
    from tests.direct.support import seal
    contract = deploy(direct_vm, direct_deploy)
    spec = Spec("alice", actors[1])
    seal(contract, direct_vm, spec)
    with direct_vm.expect_revert():
        contract.get_similar(spec.work_id)
