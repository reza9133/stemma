"""The live fixtures are the single source of truth for the scenario: pin what the runner assumes."""

import hashlib
from pathlib import Path

from scripts import live_e2e
from scripts import stemma_tools as tools
from tests.direct.support import TEXTS

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "live"


def _fixture(name):
    return (FIXTURES / f"{name}.md").read_bytes()


def test_every_author_has_a_fixture_whose_title_and_abstract_match_the_test_texts():
    assert set(live_e2e.AUTHORS) == set(TEXTS)
    for name in live_e2e.AUTHORS:
        title, abstract = live_e2e._parse_fixture(_fixture(name))
        assert (title, abstract) == (tools.clean(TEXTS[name][0]), tools.clean(TEXTS[name][1])), name


def test_fixtures_are_valid_utf8_non_empty_and_within_the_contract_limit():
    for name in live_e2e.AUTHORS:
        raw = _fixture(name)
        raw.decode("utf-8")
        assert 500 < len(raw) < 30_000
        assert b"\r" not in raw, "fixtures are hash-bound; they must keep LF line endings"
        assert raw.endswith(b"\n")


def test_the_pinned_candidate_lists_match_a_simulation_of_retrieval():
    sketches = {}
    ids = {name: index + 1 for index, name in enumerate(live_e2e.AUTHORS)}
    for name in live_e2e.AUTHORS:
        title, abstract = live_e2e._parse_fixture(_fixture(name))
        sketches[name] = tools.sketch(title, abstract)
    for name in live_e2e.AUTHORS:
        declared = list(live_e2e.DECLARES.get(name, []))
        scored = []
        for other in live_e2e.AUTHORS:
            if ids[other] < ids[name] and other not in declared:
                shared = tools.shared_entries(sketches[name], sketches[other])
                if shared >= tools.MIN_SHARED:
                    scored.append((-shared, ids[other], other))
        retrieved = [other for _, _, other in sorted(scored)[:3]]
        assert declared + retrieved == live_e2e.EXPECTED_CANDIDATES[name], name


def test_the_scenarios_plot_is_what_the_expected_statuses_describe():
    assert live_e2e.AUTHORS == ["alice", "heidi", "carol", "bob", "dave", "erin"]
    assert live_e2e.EXPECTED_STATUS == {"alice": "cleared", "heidi": "cleared", "carol": "attributed",
                                        "bob": "copy", "dave": "rejected", "erin": "copy"}
    # the paraphrase must evade retrieval, otherwise tier 2 would have nothing to prove
    assert live_e2e.EXPECTED_CANDIDATES["erin"] == []


def test_each_full_text_hashes_to_what_the_runner_commits():
    fixtures = live_e2e.load_fixtures("https://fixtures.example.org/stemma/", verify=False)
    for name, item in fixtures.items():
        assert item["hash"] == "0x" + hashlib.sha256(_fixture(name)).hexdigest()
        assert item["url"] == f"https://fixtures.example.org/stemma/{name}.md"
