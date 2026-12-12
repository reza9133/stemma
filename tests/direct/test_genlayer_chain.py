"""The real-network wrapper: transient node errors must never fail or duplicate a transaction."""

from types import SimpleNamespace

import pytest

from scripts import live_e2e

GATEWAY = ("GenLayerError: eth_getTransactionByHash returned invalid JSON: Expecting value: line 1 "
           "column 1 (char 0). Response content: <!DOCTYPE html> ... 502: Bad gateway")


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr(live_e2e.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(live_e2e.time, "sleep", fake.sleep)
    return fake


RECEIPT = {"status_name": "FINALIZED", "result_name": "MAJORITY_AGREE",
           "consensus_data": {"leader_receipt": [{"execution_result": "SUCCESS"}]}}


def _chain(monkeypatch, tmp_path, wait_seconds=600):
    monkeypatch.setattr(live_e2e, "STATE_DIR", tmp_path)
    chain = live_e2e.GenLayerChain("0x" + "11" * 20, {"keys": {}}, "http://rpc.invalid", wait_seconds)
    chain._throttle = lambda: None
    return chain


def _client(chain, *, waits, writes=None, nonces=None):
    """Scripted genlayer-py client. Every entry is either a value to return or an exception."""
    calls = {"write": 0, "wait": 0}

    def step(script, key):
        item = script[min(calls[key], len(script) - 1)]
        calls[key] += 1
        if isinstance(item, Exception):
            raise item
        return item

    chain.client = SimpleNamespace(
        estimate_transaction_fees_for_write=lambda **kw: {"fees": 1},
        estimate_transaction_fees=lambda: {"fees": 1},
        write_contract=lambda **kw: step(writes or ["0x" + "ab" * 32], "write"),
        wait_for_transaction_receipt=lambda **kw: step(waits, "wait"),
    )
    sequence = iter(nonces or [])
    chain._pending_nonce = (lambda name: next(sequence)) if nonces else (lambda name: None)
    return calls


def test_a_gateway_error_while_polling_is_waited_out_and_the_tx_is_sent_only_once(monkeypatch, tmp_path, clock):
    chain = _chain(monkeypatch, tmp_path)
    calls = _client(chain, waits=[Exception(GATEWAY), Exception("429 Too Many Requests"), RECEIPT])
    record = chain.write("alice", "challenge_work", [2, 1], label="open")
    assert record.result == "FINISHED_WITH_RETURN" and record.status == "FINALIZED"
    assert calls == {"write": 1, "wait": 3}
    assert clock.slept.count(10) == 2  # it paused between polls instead of failing


def test_a_non_transient_error_while_waiting_is_still_reported(monkeypatch, tmp_path, clock):
    chain = _chain(monkeypatch, tmp_path)
    calls = _client(chain, waits=[Exception("execution reverted: malformed")])
    record = chain.write("alice", "challenge_work", [2, 1], label="open")
    assert record.result == "SUBMISSION_ERROR" and "malformed" in record.note
    assert calls["wait"] == 1


def test_waiting_gives_up_when_the_budget_is_spent(monkeypatch, tmp_path, clock):
    chain = _chain(monkeypatch, tmp_path, wait_seconds=60)
    calls = _client(chain, waits=[Exception(GATEWAY)])
    record = chain.write("alice", "challenge_work", [2, 1], label="open")
    assert record.result == "SUBMISSION_ERROR" and "502" in record.note
    assert 2 <= calls["wait"] <= 8  # bounded by the budget, not endless


def test_a_transient_submit_error_is_retried_when_nothing_was_accepted(monkeypatch, tmp_path, clock):
    chain = _chain(monkeypatch, tmp_path)
    calls = _client(chain, waits=[RECEIPT], writes=[Exception("503 Service Unavailable"), "0x" + "cd" * 32],
                    nonces=[7, 7])  # the nonce did not move: the first attempt never reached the chain
    record = chain.write("alice", "deposit_credit", [], value=5)
    assert record.result == "FINISHED_WITH_RETURN" and calls["write"] == 2


def test_a_transient_submit_error_after_the_node_accepted_the_tx_is_never_resent(monkeypatch, tmp_path, clock):
    chain = _chain(monkeypatch, tmp_path)
    calls = _client(chain, waits=[RECEIPT], writes=[Exception(GATEWAY), "0x" + "cd" * 32],
                    nonces=[7, 8])  # the nonce advanced: the first attempt was accepted
    record = chain.write("alice", "deposit_credit", [], value=5)
    assert calls["write"] == 1
    assert record.result == "SUBMISSION_ERROR" and "NOT sent again" in record.note


def test_an_expected_revert_is_recorded_as_such_after_a_hiccup(monkeypatch, tmp_path, clock):
    chain = _chain(monkeypatch, tmp_path)
    failure = {"status_name": "FINALIZED", "consensus_data": {"leader_receipt": [{"execution_result": "ERROR"}]}}
    _client(chain, waits=[Exception(GATEWAY), failure])
    record = chain.write("alice", "release_stake", [1], expect="revert")
    assert record.result == "FINISHED_WITH_ERROR" and record.succeeded is False
