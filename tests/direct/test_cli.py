"""The author CLI must produce exactly what the contract verifies at reveal."""

import json

from scripts import stemma_cli
from tests.direct.support import STAKE, TEXTS, Spec, addr, deploy, deposit, work_of


def test_the_cli_seal_is_accepted_by_the_contract(direct_vm, direct_deploy, actors, tmp_path, capsys):
    contract = deploy(direct_vm, direct_deploy)
    who = actors[1]
    (tmp_path / "abstract.txt").write_text("  " + TEXTS["alice"][1].replace(" ", "  ") + "\n", encoding="utf-8")
    (tmp_path / "work.md").write_bytes(b"# full text\n\nbody\n")
    out = tmp_path / "seal.json"
    code = stemma_cli.main(["seal", "--author", addr(who), "--title", TEXTS["alice"][0],
                            "--abstract-file", str(tmp_path / "abstract.txt"),
                            "--content-file", str(tmp_path / "work.md"),
                            "--url", "https://works.example.org/alice.md", "--out", str(out)])
    assert code == 0 and "commitment: 0x" in capsys.readouterr().out
    seal = json.loads(out.read_text())
    deposit(contract, direct_vm, who, STAKE)
    direct_vm.sender = who
    work_id = contract.seal_work(seal["commitment"], STAKE)
    assert stemma_cli.main(["reveal", str(out), "--work-id", str(work_id)]) == 0
    arguments = json.loads(capsys.readouterr().out)
    contract.reveal_work(*arguments)
    work = contract.get_work(work_id)
    assert work["status"] == "pending" and work["abstract"] == TEXTS["alice"][1]
    assert work["content_hash"] == stemma_cli.sha256_hex(b"# full text\n\nbody\n")


def test_declared_parents_are_canonicalized_and_bad_abstracts_are_refused(tmp_path, capsys):
    (tmp_path / "a.txt").write_text("too short", encoding="utf-8")
    (tmp_path / "c.md").write_bytes(b"x")
    base = ["seal", "--author", "0x" + "11" * 20, "--title", "t", "--abstract-file", str(tmp_path / "a.txt"),
            "--content-file", str(tmp_path / "c.md"), "--url", "https://a.example.org/c.md"]
    assert stemma_cli.main(base) == 1
    assert "80-1200" in capsys.readouterr().err
    (tmp_path / "a.txt").write_text("word " * 30, encoding="utf-8")
    assert stemma_cli.main(base) == 1
    assert "too few distinct terms" in capsys.readouterr().err
    seal = stemma_cli.build_seal("0x" + "11" * 20, "t", TEXTS["alice"][1], "https://a.example.org/c.md", b"x", "7, 3,7")
    assert seal["declared"] == "3,7"


def test_hash_command_matches_sha256(tmp_path, capsys):
    (tmp_path / "f").write_bytes(b"abc")
    assert stemma_cli.main(["hash", str(tmp_path / "f")]) == 0
    assert capsys.readouterr().out.strip() == "0xba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
