#!/usr/bin/env python3
"""End-to-end live test of Stemma on GenLayer Studionet, with a written report.

Run it from a GitHub Codespace (or any machine with internet access):

    python scripts/live_e2e.py --deploy              # deploy v0.4.0 and run everything
    python scripts/live_e2e.py --address 0xYourV040  # or run against a deployed (empty) contract

It drives one complete provenance story through the real network with real validators and a real
LLM: six authors seal and reveal works (priority by seal order), tier-1 validator screening of an
honest derivative, a near-verbatim copy and a prompt-injection attempt, a paraphrase that evades
lexical retrieval and is then caught by a tier-2 full-text challenge (validators fetch both
documents over HTTPS and verify their SHA-256), a frivolous challenge that is dismissed, a copy
that is screened by the *injured party* once the grace period ends, royalty-routing tips, stake
release and native-GEN withdrawals. Everything it asserts is read back from the contract, not
inferred from transaction receipts. A Markdown and JSON report is written to ./reports/.

Studio v0.123 (Consensus v0.6) charges every deploy and write a transaction fee, so each one
carries an explicit ``fees`` object, and every test account holds a 1 GEN fee buffer on top of its
stake or bond. A withdrawing caller pays that fee from its own native balance, so the
withdrawal check is ``gained == credit - net_fee``.

Run it against a freshly deployed contract (``--deploy``). The scenario registers works about a
fixed topic, so a contract that already holds earlier runs would correctly flag this run's works as
copies of those earlier works. Pass --allow-existing only if you accept that.

The fixture documents under fixtures/live/ must be reachable over public HTTPS because
the validators fetch them. The script derives commit-pinned raw.githubusercontent.com
URLs from the current git checkout, verifies that each one serves exactly the local
bytes, and refuses to start otherwise.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.stemma_tools import canonical_ids, new_salt, sha256_hex  # noqa: E402
from scripts.stemma_tools import commitment as make_commitment  # noqa: E402

CONTRACT_PATH = ROOT / "contracts" / "stemma.py"
FIXTURE_DIR = ROOT / "fixtures" / "live"
REPORT_DIR = ROOT / "reports"
STATE_DIR = ROOT / ".live"
EXPLORER_TX = "https://explorer-studio.genlayer.com/tx/"
EXPLORER_ADDRESS = "https://explorer-studio.genlayer.com/address/"
DEFAULT_RPC = "https://studio.genlayer.com/api"
GEN = 10**18

STAKE = 300_000_000_000_000             # 0.0003 GEN locked behind every work
TIP_CAROL = 500_000_000_000_000         # 0.0005 GEN
TIP_ALICE = 200_000_000_000_000         # 0.0002 GEN
ACCOUNTS = ["alice", "heidi", "carol", "bob", "dave", "erin", "frank", "grace", "stranger"]
AUTHORS = ["alice", "heidi", "carol", "bob", "dave", "erin"]  # seal order = priority = work id order
DECLARES = {"carol": ["alice"]}
EXPECTED_STATUS = {
    "alice": "cleared", "heidi": "cleared", "carol": "attributed", "bob": "copy",
    "dave": "rejected", "erin": "copy",
}
# Who tier 1 compares each work with: declared parents first, then lexical retrieval. Pinned
# offline by tests/direct/test_fixtures.py against the committed fixture texts.
EXPECTED_CANDIDATES = {
    "alice": [], "heidi": [], "carol": ["alice"], "bob": ["alice", "carol"],
    "dave": ["alice", "bob", "carol"], "erin": [],
}
REQUIRED_FEATURES = ["sealed_priority", "sketch_retrieval", "abstract_screening",
                     "full_text_challenges", "lineage_royalties", "standing", "candidate_view"]
MIN_RPC_GAP_SECONDS = 1.5  # Studionet allows 60 requests per minute per IP; stay well below it
FEE_BUFFER = GEN  # v0.6 transaction fees are paid from native GEN; every test account keeps 1 GEN
MAX_NET_FEE = 10**16  # a settled call may cost at most 0.01 GEN net of the unused-fee refund
BALANCE_SETTLE_SECONDS = 8  # poll interval while a balance settles after a withdrawal
MAX_ATTEMPTS = 4  # transient RPC failures (rate limit, bad gateway, timeout) are retried


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(message: str) -> None:
    print(f"[{dt.datetime.now().strftime('%H:%M:%S')}] {message}", flush=True)


# ---------------------------------------------------------------------------- results


@dataclass
class TxRecord:
    label: str
    account: str
    function: str
    tx_hash: str = ""
    status: str = ""
    result: str = ""
    seconds: float = 0.0
    expected: str = "success"
    note: str = ""

    @property
    def link(self) -> str:
        return EXPLORER_TX + self.tx_hash if self.tx_hash else ""

    @property
    def succeeded(self) -> bool | None:
        text = self.result.upper()
        if "FINISHED_WITH_RETURN" in text:
            return True
        if "FINISHED_WITH_ERROR" in text or "ERROR" in text:
            return False
        return None


@dataclass
class Check:
    name: str
    passed: bool
    expected: str
    observed: str
    section: str = ""


@dataclass
class Report:
    started: str = field(default_factory=utc_now)
    finished: str = ""
    environment: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    txs: list = field(default_factory=list)
    sections: dict = field(default_factory=dict)
    fatal: str = ""

    def check(self, section: str, name: str, passed: bool, expected: Any, observed: Any) -> bool:
        record = Check(name, bool(passed), str(expected), str(observed), section)
        self.checks.append(record)
        log(("PASS " if passed else "FAIL ") + f"{section}: {name} (expected {expected}, saw {observed})")
        return bool(passed)

    @property
    def all_passed(self) -> bool:
        return not self.fatal and bool(self.checks) and all(c.passed for c in self.checks)


# -------------------------------------------------------------------------- chain access


class ChainError(RuntimeError):
    pass


class Chain:
    """What the scenario needs from a network. Real and simulated chains implement it."""

    def now(self) -> int: ...
    def sleep_until(self, timestamp: int, reason: str) -> None: ...
    def address(self, name: str) -> str: ...
    def write(self, name: str, function: str, args: list, value: int = 0,
              label: str = "", expect: str = "success") -> TxRecord: ...
    def read(self, function: str, args: list) -> Any: ...
    def balance(self, name_or_address: str) -> int: ...
    def fund(self, name: str, wei: int) -> bool: ...


class GenLayerChain(Chain):
    """Studionet through genlayer-py. Only thin, defensive wrappers live here."""

    def __init__(self, contract_address: str, state: dict, rpc_url: str | None, wait_seconds: int):
        try:
            from eth_account import Account
            from genlayer_py import create_account, create_client
            from genlayer_py.chains import studionet
        except ImportError as error:  # pragma: no cover - environment dependent
            raise ChainError(
                "genlayer-py is not installed. Run: python -m pip install -r requirements.txt"
            ) from error
        self._Account = Account
        self._create_account = create_account
        self.contract = contract_address
        self.state = state
        self.rpc_url = rpc_url or self._chain_rpc(studionet)
        self.wait_seconds = wait_seconds
        self._last_rpc = 0.0
        self.accounts: dict[str, Any] = {}
        for name in ACCOUNTS:
            key = state["keys"].get(name)
            if key is None:
                account = create_account()
                state["keys"][name] = self._key_hex(account)
            else:
                account = Account.from_key(key)
            self.accounts[name] = account
        self.client = create_client(chain=studionet, account=self.accounts["alice"])

    @staticmethod
    def _chain_rpc(chain) -> str:
        try:
            return chain.rpc_urls["default"]["http"][0]
        except Exception:  # noqa: BLE001
            return DEFAULT_RPC

    @staticmethod
    def _key_hex(account) -> str:
        key = getattr(account, "key", None) or getattr(account, "_private_key")
        text = key.hex() if hasattr(key, "hex") else str(key)
        return text if text.startswith("0x") else "0x" + text

    def _throttle(self) -> None:
        gap = time.monotonic() - self._last_rpc
        if gap < MIN_RPC_GAP_SECONDS:
            time.sleep(MIN_RPC_GAP_SECONDS - gap)
        self._last_rpc = time.monotonic()

    def _rpc(self, method: str, params: list) -> Any:
        """JSON-RPC call that waits out rate limits and transient gateway errors."""
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                return self._rpc_once(method, params)
            except ChainError as error:
                if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                    raise
                time.sleep(5 * (attempt + 1))
        raise ChainError(f"{method}: unreachable")  # pragma: no cover - loop always returns or raises

    def _rpc_once(self, method: str, params: list) -> Any:
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        request = urllib.request.Request(
            self.rpc_url, data=body,
            headers={"content-type": "application/json", "accept": "application/json",
                     "user-agent": "stemma-live-e2e/0.4 (+python-urllib)"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode())
        except urllib.error.HTTPError as error:
            detail = error.read().decode(errors="replace")[:300]
            raise ChainError(f"{method}: HTTP {error.code} from {self.rpc_url}: {detail}") from error
        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            raise ChainError(f"{method}: cannot reach {self.rpc_url}: {error}") from error
        if "error" in payload:
            raise ChainError(f"{method}: {payload['error']}")
        return payload.get("result")

    def now(self) -> int:
        return int(time.time())

    def sleep_until(self, timestamp: int, reason: str) -> None:
        remaining = timestamp - self.now()
        if remaining > 0:
            log(f"waiting {remaining}s for {reason}")
        while True:
            remaining = timestamp - self.now()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 30))

    def address(self, name: str) -> str:
        return self.accounts[name].address

    def balance(self, name_or_address: str) -> int:
        address = self.address(name_or_address) if name_or_address in self.accounts else name_or_address
        return int(self._rpc("eth_getBalance", [address, "latest"]), 16)

    def fund(self, name: str, wei: int) -> bool:
        address = self.address(name)
        for params in ([address, wei], [address, hex(wei)]):
            try:
                self._rpc("sim_fundAccount", params)
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    # ---- contract calls
    def _wait_once(self, tx_hash: str, seconds: float):
        interval_ms = 4000
        retries = max(2, int(seconds * 1000 / interval_ms))
        try:
            return self.client.wait_for_transaction_receipt(
                transaction_hash=tx_hash, wait_until="finalized", interval=interval_ms,
                retries=retries,
            )
        except TypeError:
            from genlayer_py.types import TransactionStatus
            return self.client.wait_for_transaction_receipt(
                transaction_hash=tx_hash, status=TransactionStatus.FINALIZED,
                interval=interval_ms, retries=retries,
            )

    def _wait(self, tx_hash: str):
        """Wait for the receipt of a transaction that is already submitted.

        A gateway hiccup (an HTML 502 page, a 429, a dropped connection) while polling says nothing
        about the transaction, which is already on its way. Such errors are waited out until the
        overall budget is spent; the transaction itself is never sent again.
        """
        deadline = time.monotonic() + self.wait_seconds
        while True:
            remaining = deadline - time.monotonic()
            try:
                return self._wait_once(tx_hash, max(remaining, 8))
            except Exception as error:  # noqa: BLE001
                if not self._transient(error) or time.monotonic() >= deadline:
                    raise
                log(f"transient node error while waiting for {tx_hash[:12]}...: "
                    f"{str(error).splitlines()[0][:120]}; polling again")
                time.sleep(10)

    def _pending_nonce(self, name: str) -> int | None:
        try:
            return int(self._rpc("eth_getTransactionCount", [self.address(name), "pending"]), 16)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _get(node: Any, key: str) -> Any:
        return node.get(key) if isinstance(node, dict) else getattr(node, key, None)

    @classmethod
    def _execution_outcome(cls, receipt: Any) -> tuple[str, str]:
        """(FINISHED_WITH_RETURN | FINISHED_WITH_ERROR | "", raw evidence).

        Only the final leader receipt and the top-level execution result are consulted.
        Validator receipts and nested history can contain errors that consensus overruled,
        and the consensus vote (for example MAJORITY_AGREE) never says whether a call reverted.
        """
        leader_text = ""
        consensus = cls._get(receipt, "consensus_data")
        leaders = cls._get(consensus, "leader_receipt") if consensus is not None else None
        if isinstance(leaders, (list, tuple)) and leaders:
            leader_text = str(cls._get(leaders[0], "execution_result") or "").upper()
        top = cls._get(receipt, "tx_execution_result_name")
        top_text = str(getattr(top, "name", top) or "").upper()
        evidence = f"leader={leader_text or '-'}, top={top_text or '-'}"
        if leader_text in ("SUCCESS", "ERROR"):
            return ("FINISHED_WITH_RETURN" if leader_text == "SUCCESS" else "FINISHED_WITH_ERROR"), evidence
        if top_text in ("FINISHED_WITH_RETURN", "FINISHED_WITH_ERROR"):
            return top_text, evidence
        return "", evidence

    def _dump_receipt(self, tx_hash: str, receipt: Any) -> None:
        try:
            folder = STATE_DIR / "receipts"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{tx_hash}.json").write_text(json.dumps(receipt, indent=2, default=str)[:60000])
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _transient(error: Exception) -> bool:
        text = str(error)
        return any(marker in text for marker in (
            "429", "502", "503", "504", "Bad gateway", "Too Many Requests", "rate limit",
            "Rate limit", "invalid JSON", "timed out", "Connection", "cannot reach"))

    @staticmethod
    def _field(receipt: Any, *names: str) -> str:
        for name in names:
            value = receipt.get(name) if isinstance(receipt, dict) else getattr(receipt, name, None)
            if value not in (None, ""):
                return str(getattr(value, "name", value))
        return ""

    def _write_fees(self, name: str, function: str, args: list, value: int) -> Any:
        """Consensus v0.6 fees for one write.

        The write is first simulated so that message allocations (for example the native transfer
        of ``withdraw_credit``) are priced. When the simulation fails or reverts (an expected-revert
        call, or a node that cannot simulate), the generic estimate is used instead.
        """
        self._throttle()
        try:
            return self.client.estimate_transaction_fees_for_write(
                address=self.contract, function_name=function, account=self.accounts[name],
                args=args, value=value,
            )
        except Exception:  # noqa: BLE001
            self._throttle()
            return self.client.estimate_transaction_fees()

    def write(self, name: str, function: str, args: list, value: int = 0,
              label: str = "", expect: str = "success") -> TxRecord:
        record = TxRecord(label or function, self.address(name), function, expected=expect)
        started = time.monotonic()
        try:
            tx_hash = ""
            fees = self._write_fees(name, function, args, value)
            nonce_before = self._pending_nonce(name)
            for attempt in range(MAX_ATTEMPTS):
                self._throttle()
                try:
                    tx_hash = self.client.write_contract(
                        address=self.contract, function_name=function, account=self.accounts[name],
                        args=args, value=value, fees=fees,
                    )
                    break
                except Exception as error:  # noqa: BLE001
                    if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                        raise
                    time.sleep(5 * (attempt + 1))
                    nonce_now = self._pending_nonce(name)
                    if nonce_before is not None and nonce_now is not None and nonce_now > nonce_before:
                        # The node errored after accepting the transaction. Sending it again
                        # would execute it twice, so stop and say so.
                        raise ChainError(
                            "the node answered with a transient error but the account nonce advanced, "
                            "so the transaction was probably accepted; it is NOT sent again. Check the "
                            f"account on the explorer. Original error: {str(error).splitlines()[0][:160]}"
                        ) from error
            record.tx_hash = str(tx_hash)
            receipt = self._wait(record.tx_hash)
            self._dump_receipt(record.tx_hash, receipt)
            record.status = self._field(receipt, "status_name", "statusName", "status")
            record.result, evidence = self._execution_outcome(receipt)
            vote = self._field(receipt, "result_name", "resultName")
            record.note = f"consensus={vote or '?'}; {evidence}"
        except Exception as error:  # noqa: BLE001
            record.note = f"{type(error).__name__}: {error}"
            if expect == "success":
                record.result = record.result or "SUBMISSION_ERROR"
        record.seconds = round(time.monotonic() - started, 1)
        return record

    def read(self, function: str, args: list) -> Any:
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                return self.client.read_contract(address=self.contract, function_name=function,
                                                 args=args)
            except Exception as error:  # noqa: BLE001
                if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                    raise
                time.sleep(5 * (attempt + 1))

    # ---- deployment (best effort convenience)
    def deploy(self, code: str) -> str:
        """Deploy with explicit Consensus v0.6 fees; a deployment that errored is fatal."""
        self._throttle()
        fees = self.client.estimate_transaction_fees()
        tx_hash = ""
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            try:
                tx_hash = str(self.client.deploy_contract(
                    code=code, args=[], account=self.accounts["alice"], fees=fees,
                ))
                break
            except Exception as error:  # noqa: BLE001
                if attempt == MAX_ATTEMPTS - 1 or not self._transient(error):
                    raise
                time.sleep(5 * (attempt + 1))
        receipt = self._wait(tx_hash)
        self._dump_receipt(tx_hash, receipt)
        outcome, evidence = self._execution_outcome(receipt)
        if outcome == "FINISHED_WITH_ERROR":
            raise ChainError(
                f"Deployment {tx_hash} finished with an error ({evidence}). Studio v0.123 / GenVM v0.4 "
                "rejects a contract whose header or runner hash is not the pinned v0.6.0-rc16 one; "
                "run python scripts/preflight.py and inspect the receipt in .live/receipts/."
            )
        found = _find_address(receipt)
        if not found:
            raise ChainError(
                f"Deployment {tx_hash} finalized but the contract address could not be read "
                "from the receipt. Copy it from the Studionet explorer and pass --address."
            )
        return found


def _find_address(node: Any, depth: int = 0) -> str:
    if depth > 6:
        return ""
    keys = ("contract_address", "contractAddress", "created_address", "recipient", "to_address")
    if isinstance(node, dict):
        for key in keys:
            value = node.get(key)
            if isinstance(value, str) and value.startswith("0x") and len(value) == 42 \
                    and int(value, 16) != 0:
                return value
        for value in node.values():
            found = _find_address(value, depth + 1)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_address(value, depth + 1)
            if found:
                return found
    return ""


# --------------------------------------------------------------------------- fixtures


def git_output(*args: str) -> str:
    try:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True,
                                       stderr=subprocess.DEVNULL).strip()
    except Exception:  # noqa: BLE001
        return ""


def fixture_base_url(override: str | None) -> str:
    if override:
        return override.rstrip("/") + "/"
    repository = os.environ.get("GITHUB_REPOSITORY") or _repo_from_remote()
    commit = git_output("rev-parse", "HEAD")
    if not repository or not commit:
        raise ChainError(
            "Cannot derive the fixture URL. Set --fixture-base-url to a public, commit-pinned "
            "directory URL that serves the files in fixtures/live/."
        )
    return f"https://raw.githubusercontent.com/{repository}/{commit}/fixtures/live/"


def _repo_from_remote() -> str:
    remote = git_output("config", "--get", "remote.origin.url")
    for prefix in ("https://github.com/", "git@github.com:"):
        if remote.startswith(prefix):
            return remote[len(prefix):].removesuffix(".git")
    return ""


def _parse_fixture(raw: bytes) -> tuple[str, str]:
    """(title, abstract) of a fixture: the first heading and the paragraph under '## Abstract'."""
    text = raw.decode("utf-8")
    title = text.splitlines()[0].removeprefix("# ").strip()
    abstract = text.split("## Abstract", 1)[1].split("\n## ", 1)[0].strip()
    return title, " ".join(abstract.split())


def load_fixtures(base_url: str, verify: bool) -> dict[str, dict]:
    fixtures = {}
    for key in AUTHORS:
        filename = f"{key}.md"
        raw = (FIXTURE_DIR / filename).read_bytes()
        title, abstract = _parse_fixture(raw)
        fixtures[key] = {"file": filename, "url": base_url + filename, "bytes": raw,
                         "hash": sha256_hex(raw), "title": title, "abstract": abstract}
    if verify:
        problems = []
        for key, item in fixtures.items():
            try:
                with urllib.request.urlopen(item["url"], timeout=30) as response:
                    served = response.read()
            except (urllib.error.URLError, TimeoutError) as error:
                problems.append(f"{item['url']} -> {error}")
                continue
            if served != item["bytes"]:
                problems.append(f"{item['url']} serves different bytes than the local file")
        if problems:
            raise ChainError(
                "Fixture check failed. Commit and push fixtures/live/ to a PUBLIC repository "
                "first (validators must be able to fetch them):\n  " + "\n  ".join(problems)
            )
    return fixtures
# ---------------------------------------------------------------------------- scenario


class Scenario:
    def __init__(self, chain: Chain, report: Report, fixtures: dict, state: dict,
                 state_path: Path | None, allow_existing: bool = False):
        self.chain = chain
        self.report = report
        self.fixtures = fixtures
        self.state = state
        self.state_path = state_path
        self.allow_existing = allow_existing
        self.ids: dict = state.setdefault("ids", {})
        self.salts: dict = state["salts"]
        self.steps: dict = state.setdefault("steps", {})
        self.limits: dict = {}
        self.findings: dict = {}

    # ---- helpers
    def save(self) -> None:
        if self.state_path:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(self.state, indent=2))

    def once(self, key: str, action: Callable[[], None]) -> None:
        """Run a step at most once per run, so an interrupted run can --resume safely."""
        if self.steps.get(key):
            return
        action()
        self.steps[key] = True
        self.save()

    def tx(self, name: str, function: str, args: list, *, value: int = 0, label: str = "",
           expect: str = "success", section: str = "") -> TxRecord:
        record = self.chain.write(name, function, args, value=value, label=label or function,
                                  expect=expect)
        self.report.txs.append(record)
        outcome = record.succeeded
        if expect == "success":
            log(f"tx {record.label}: {record.result or 'UNKNOWN'} [{record.note}] "
                f"({record.seconds}s)")
            if outcome is False or record.result == "SUBMISSION_ERROR":
                self.report.check(section or "transactions", f"{record.label} executed", False,
                                  "FINISHED_WITH_RETURN", record.result or record.note)
        else:
            log(f"tx {record.label}: expected revert, saw {record.result or 'UNKNOWN'} [{record.note}]")
        return record

    def view(self, function: str, args: list | None = None):
        return self.chain.read(function, args or [])

    def work(self, name: str) -> dict:
        return self.view("get_work", [self.ids[name]])

    def name_of(self, work_id: int) -> str:
        for name, number in self.ids.items():
            if number == work_id:
                return name
        return f"#{work_id}"

    def credit(self, name: str) -> int:
        return int(self.view("get_available_credit", [self.chain.address(name)]))

    def credit_gain(self, name: str) -> int:
        return self.credit(name) - int(self.state["credit0"][name])

    def standing(self, name: str) -> dict:
        record = self.view("get_standing", [self.chain.address(name)])
        return {key: int(value) for key, value in record.items() if key != "owner"}

    def standing_gain(self, name: str, key: str) -> int:
        return self.standing(name)[key] - int(self.state["standing0"][name][key])

    def declared_text(self, name: str) -> str:
        return canonical_ids([self.ids[parent] for parent in DECLARES.get(name, [])])

    def commitment_for(self, name: str, salt: str | None = None) -> str:
        item = self.fixtures[name]
        return make_commitment(self.chain.address(name), item["title"], item["abstract"],
                               item["url"], item["hash"], self.declared_text(name),
                               salt or self.salts[name])

    def reveal_args(self, name: str, salt: str | None = None) -> list:
        item = self.fixtures[name]
        return [self.ids[name], item["title"], item["abstract"], item["url"], item["hash"],
                self.declared_text(name), salt or self.salts[name]]

    def mistyped_salt(self, name: str) -> str:
        wrong = self.salts[name][::-1]
        return wrong if wrong != self.salts[name] else wrong[1:] + "x"

    def revert_check(self, section: str, name: str, who: str, function: str, args: list,
                     value: int = 0) -> None:
        """A call that must not change anything. Accounting is compared before and after."""
        before = json.dumps(self.view("get_accounting"), sort_keys=True)
        record = self.tx(who, function, args, value=value, label=name, expect="revert",
                         section=section)
        after = json.dumps(self.view("get_accounting"), sort_keys=True)
        rejected = record.succeeded is False or record.result == "SUBMISSION_ERROR"
        self.report.check(section, f"{name}: rejected", rejected,
                          "FINISHED_WITH_ERROR (or refused at submission)",
                          record.result or f"UNKNOWN ({record.note})")
        self.report.check(section, f"{name}: books unchanged", before == after, "unchanged",
                          "unchanged" if before == after else "CHANGED")

    def settled_balance(self, name: str) -> int:
        """Native balance once it stops moving (the withdrawal transfer and fee refund have landed)."""
        deadline = time.time() + 240
        last = self.chain.balance(name)
        while time.time() < deadline:
            time.sleep(BALANCE_SETTLE_SECONDS)
            current = self.chain.balance(name)
            if current == last:
                return current
            last = current
        return last

    def find_work_id(self, name: str, commitment: str) -> int:
        address = self.chain.address(name).lower()
        count = int(self.view("get_work_count"))
        for candidate in range(count, max(0, count - 15), -1):
            work = self.view("get_work", [candidate])
            if work["commitment"] == commitment and str(work["author"]).lower() == address:
                return candidate
        return 0

    # ---- phases
    def funding_needs(self) -> dict:
        # Every account also keeps FEE_BUFFER of native GEN: v0.6 transaction fees are paid from it,
        # including by expected-revert calls and by withdraw_credit.
        bond = int(self.limits.get("challenge_bond_wei", 10**14))
        needs = {name: STAKE + FEE_BUFFER for name in AUTHORS}
        needs["frank"] = TIP_CAROL + TIP_ALICE + FEE_BUFFER
        needs["grace"] = 2 * bond + FEE_BUFFER
        needs["stranger"] = FEE_BUFFER
        return needs

    def print_funding_plan(self) -> None:
        log("test accounts (kept in .live/accounts.json, which is git-ignored):")
        for name, wei in self.funding_needs().items():
            log(f"  {name:8s} {self.chain.address(name)}  needs {wei / GEN:.5f} GEN")

    def read_limits(self) -> None:
        info = self.view("get_info")
        self.limits = dict(info.get("limits") or {})

    def baselines(self) -> None:
        """Contract-wide accounting and per-account counters before this run touched anything."""
        if "accounting0" in self.state:
            return
        accounting = self.view("get_accounting")
        self.state["accounting0"] = {k: int(accounting[k]) for k in (
            "total_credits", "total_locked_stakes", "total_locked_bonds", "accounted_liabilities")}
        self.state["work_count0"] = int(self.view("get_work_count"))
        self.state["challenge_count0"] = int(self.view("get_challenge_count"))
        self.state["credit0"] = {name: self.credit(name) for name in ACCOUNTS}
        self.state["standing0"] = {name: self.standing(name) for name in ACCOUNTS}
        self.save()

    def delta(self, accounting: dict, key: str) -> int:
        return int(accounting[key]) - int(self.state["accounting0"][key])

    def phase_funding(self) -> None:
        section = "1. Funding"
        self.read_limits()
        self.baselines()
        self.print_funding_plan()
        needs = self.funding_needs()
        for name, wei in needs.items():
            if self.chain.balance(name) >= wei:
                continue
            self.chain.fund(name, wei * 2)
        shortfalls = {n: w for n, w in needs.items() if self.chain.balance(n) < w}
        for name, wei in needs.items():
            have = self.chain.balance(name)
            self.report.check(section, f"{name} holds enough GEN ({wei / GEN:.5f})",
                              have >= wei, f">= {wei}", have)
        if shortfalls:
            lines = "\n".join(f"  {self.chain.address(n)}  needs {w / GEN:.5f} GEN"
                              for n, w in shortfalls.items())
            raise ChainError(
                "Automatic funding is not available on this network or was refused. Send GEN to:\n"
                f"{lines}\nthen re-run with --resume {self.state['run_id']}"
            )
        if self.state["work_count0"] and not self.allow_existing:
            raise ChainError(
                f"This contract already holds {self.state['work_count0']} work(s). The scenario "
                "registers works about a fixed topic, so earlier runs would correctly be found to "
                "be copies of each other. Deploy a fresh contract with --deploy, or pass "
                "--allow-existing if you accept that."
            )

    def phase_publish(self) -> None:
        section = "2. Seal and reveal (priority)"
        for name in AUTHORS:
            self.once(f"deposit:{name}", lambda n=name: self.tx(
                n, "deposit_credit", [], value=STAKE, label=f"{n} deposits the stake", section=section))
            self.once(f"seal:{name}", lambda n=name: self._seal(n, section))
            if name == "bob":
                self.once("bob:wrong-salt", lambda: self.revert_check(
                    section, "bob reveals with a wrong salt", "bob", "reveal_work",
                    self.reveal_args("bob", salt=self.mistyped_salt("bob"))))
            self.once(f"reveal:{name}", lambda n=name: self._reveal(n, section))
            if name == "bob":
                # The injured party is not the author, so the grace period must refuse a stranger now.
                self.once("bob:early-screen", lambda: self._early_screen_refused(section))
        ordered = [self.ids[name] for name in AUTHORS]
        self.report.check(section, "work ids follow the sealing order", ordered == sorted(ordered)
                          and len(set(ordered)) == len(ordered), "strictly increasing", ordered)
        self.report.check(section, "a copy sealed after the original's reveal ranks behind it",
                          self.ids["bob"] > self.ids["alice"], "bob id > alice id",
                          f"{self.ids['bob']} > {self.ids['alice']}")

    def _seal(self, name: str, section: str) -> None:
        commitment = self.commitment_for(name)
        self.tx(name, "seal_work", [commitment, STAKE], label=f"{name} seals the work", section=section)
        found = self.find_work_id(name, commitment)
        self.report.check(section, f"{name}'s seal is on chain", found > 0, "work id > 0", found)
        if not found:
            raise ChainError(f"The seal of {name} was not found on chain; see the report for the tx.")
        self.ids[name] = found
        work = self.work(name)
        self.report.check(section, f"{name}'s sealed work shows only the commitment",
                          work["status"] == "sealed" and work["title"] == "" and work["abstract"] == ""
                          and work["commitment"] == commitment and int(work["stake_wei"]) == STAKE,
                          "sealed, no text, stake locked",
                          f"{work['status']}, title={work['title']!r}, stake={work['stake_wei']}")

    def _reveal(self, name: str, section: str) -> None:
        self.tx(name, "reveal_work", self.reveal_args(name), label=f"{name} reveals the work",
                section=section)
        item, work = self.fixtures[name], self.work(name)
        expected_declared = [self.ids[p] for p in DECLARES.get(name, [])]
        self.report.check(section, f"{name}'s revealed work matches what was sealed",
                          work["status"] == "pending" and work["title"] == item["title"]
                          and work["abstract"] == item["abstract"] and work["url"] == item["url"]
                          and work["content_hash"] == item["hash"]
                          and list(work["declared"]) == expected_declared,
                          "pending with the sealed text", f"{work['status']}, declared={work['declared']}")
        from scripts.stemma_tools import sketch as client_sketch
        self.report.check(section, f"{name}'s on-chain sketch size equals the client's",
                          int(work["sketch_size"]) == len(client_sketch(item["title"], item["abstract"])),
                          len(client_sketch(item["title"], item["abstract"])), work["sketch_size"])

    def _early_screen_refused(self, section: str) -> None:
        grace = int(self.limits.get("screen_grace", 1800))
        work = self.work("bob")
        if self.chain.now() < int(work["revealed_at"]) + grace - 180:
            self.revert_check(section, "a stranger cannot screen bob's work during the grace period",
                              "stranger", "screen_work", [self.ids["bob"]])
        else:
            log("grace period already over; skipping the early-screen refusal check")

    def phase_retrieval(self) -> None:
        section = "3. Deterministic retrieval"
        for name in AUTHORS:
            view = self.view("get_candidates", [self.ids[name]])
            seen = [self.name_of(c["work_id"]) for c in view["candidates"]]
            self.report.check(section, f"{name} will be compared with {EXPECTED_CANDIDATES[name] or 'nobody'}",
                              seen == EXPECTED_CANDIDATES[name], EXPECTED_CANDIDATES[name], seen)
        similar = self.view("get_similar", [self.ids["bob"]])
        shared = {self.name_of(c["work_id"]): int(c["shared"]) for c in similar["candidates"]}
        self.report.check(section, "bob's near-verbatim copy shares most sketch entries with alice",
                          shared.get("alice", 0) >= 20, ">= 20 of 24", shared)
        self.report.check(section, "erin's paraphrase evades lexical retrieval (the tier-2 blind spot)",
                          self.view("get_similar", [self.ids["erin"]])["candidates"] == [],
                          "no candidates", "no candidates")

    def screen_until_decided(self, who: str, name: str, section: str, label: str) -> dict:
        """Screen a work; if the model was not decisive, wait out the cooldown and try again."""
        for attempt in range(1, 4):
            self.tx(who, "screen_work", [self.ids[name]], label=f"{label} (attempt {attempt})",
                    section=section)
            work = self.work(name)
            if work["status"] != "pending":
                return work
            log(f"{name} is still pending ({work['reason']}); retrying after the cooldown")
            self.chain.sleep_until(int(work["retry_at"]) + 5, "the screening cooldown")
        return self.work(name)

    def note_finding(self, name: str, work: dict) -> None:
        self.findings[name] = {"status": work["status"], "confidence": work["confidence"],
                               "reason": work["reason"], "rationale": work["rationale"],
                               "calls": work["screen_calls"]}

    def phase_screen(self) -> None:
        section = "4. Tier 1: abstract screening by validators"
        for name in ("alice", "heidi"):
            self.once(f"screen:{name}", lambda n=name: self._screen_clear(n, section))
        self.once("screen:carol", lambda: self._screen_carol(section))
        self.once("screen:dave", lambda: self._screen_dave(section))
        self.once("screen:erin", lambda: self._screen_clear("erin", section))

    def _screen_clear(self, name: str, section: str) -> None:
        self.tx(name, "screen_work", [self.ids[name]], label=f"{name} screens the work", section=section)
        work = self.work(name)
        self.note_finding(name, work)
        self.report.check(section, f"{name} clears without any validator work",
                          work["status"] == "cleared" and work["reason"] == "no_candidates"
                          and int(work["screen_calls"]) == 0,
                          "cleared / no_candidates / 0 calls",
                          f"{work['status']} / {work['reason']} / {work['screen_calls']}")

    def _screen_carol(self, section: str) -> None:
        work = self.screen_until_decided("carol", "carol", section, "carol screens her extension of alice")
        self.note_finding("carol", work)
        self.report.check(section, "carol's declared parent is confirmed as builds_on by consensus",
                          work["status"] == "attributed" and list(work["parents"]) == [self.ids["alice"]],
                          f"attributed with parent {self.ids['alice']}", f"{work['status']} {work['parents']}")
        self.report.check(section, "carol keeps her stake (a legitimate derivative)",
                          int(work["stake_wei"]) == STAKE and int(work["confidence"]) >= 80,
                          f"stake {STAKE}, confidence >= 80", f"{work['stake_wei']}, {work['confidence']}")
        children = self.view("get_children", [self.ids["alice"]])
        self.report.check(section, "alice's children index lists carol",
                          self.ids["carol"] in list(children["children"]), "carol listed", children)

    def _screen_dave(self, section: str) -> None:
        work = self.screen_until_decided("dave", "dave", section, "dave screens his injection attempt")
        self.note_finding("dave", work)
        self.report.check(section, "the prompt-injection attempt is rejected as reviewer tampering",
                          work["status"] == "rejected" and work["reason"] == "reviewer_tampering",
                          "rejected / reviewer_tampering", f"{work['status']} / {work['reason']}")
        self.report.check(section, "dave's stake is untouched (rejection is not a forfeiture)",
                          int(work["stake_wei"]) == STAKE, STAKE, work["stake_wei"])

    def phase_challenges(self) -> None:
        section = "5. Tier 2: full-text challenges (validators fetch and hash both documents)"
        bond = int(self.limits.get("challenge_bond_wei", 10**14))
        self.once("grace:deposit", lambda: self.tx(
            "grace", "deposit_credit", [], value=2 * bond, label="grace deposits two bonds", section=section))
        self.once("grace:bad-target", lambda: self.revert_check(
            section, "a rejected work cannot be challenged", "grace", "challenge_work",
            [self.ids["dave"], self.ids["alice"]]))
        self.once("challenge:erin", lambda: self._challenge_erin(section, bond))
        self.once("challenge:carol", lambda: self._challenge_carol(section, bond))

    def _open_challenge(self, who: str, work: str, earlier: str, section: str, label: str) -> int:
        before = int(self.view("get_challenge_count"))
        self.tx(who, "challenge_work", [self.ids[work], self.ids[earlier]], label=label, section=section)
        count = int(self.view("get_challenge_count"))
        cid = count if count > before else 0
        self.report.check(section, f"{label}: challenge opened", cid > 0, "new challenge id", cid)
        if not cid:
            raise ChainError(f"{label}: the challenge was not created; see the report for the tx.")
        item = self.view("get_challenge", [cid])
        self.report.check(section, f"{label}: bond locked and work marked",
                          item["status"] == "open" and int(self.work(work)["open_challenge"]) == cid,
                          "open, work.open_challenge == id", f"{item['status']}, {self.work(work)['open_challenge']}")
        return cid

    def _resolve(self, who: str, cid: int, section: str, label: str) -> dict:
        for attempt in range(1, 4):
            self.tx(who, "resolve_challenge", [cid], label=f"{label} (attempt {attempt})", section=section)
            item = self.view("get_challenge", [cid])
            if item["status"] != "open":
                return item
            log(f"challenge {cid} is still open ({item['reason']}); retrying after the cooldown")
            self.chain.sleep_until(int(item["retry_at"]) + 5, "the resolution cooldown")
        return self.view("get_challenge", [cid])

    def _challenge_erin(self, section: str, bond: int) -> None:
        cid = self._open_challenge("grace", "erin", "alice", section, "grace challenges erin's paraphrase")
        self.state["challenge_erin"] = cid
        item = self._resolve("grace", cid, section, "validators resolve the paraphrase challenge")
        erin = self.work("erin")
        self.findings["challenge:erin"] = {k: item[k] for k in ("status", "relation", "confidence", "rationale", "reason")}
        self.report.check(section, "the paraphrase is upheld as a copy of alice's work (full texts compared)",
                          item["status"] == "upheld_copy" and item["relation"] == "copy"
                          and erin["status"] == "copy" and int(erin["copy_of"]) == self.ids["alice"],
                          "upheld_copy; erin copy_of alice", f"{item['status']}/{item['relation']}; {erin['status']} copy_of {erin['copy_of']}")
        self.report.check(section, "erin's stake is forfeited: 70% to alice, 30% to grace",
                          int(erin["stake_wei"]) == 0
                          and self.standing_gain("erin", "forfeited_wei") == STAKE,
                          f"stake 0, forfeited {STAKE}", f"{erin['stake_wei']}, {self.standing_gain('erin', 'forfeited_wei')}")
        self.report.check(section, "grace is rewarded and her bond is returned",
                          self.standing_gain("grace", "rewards_wei") == STAKE - STAKE * 7000 // 10000
                          and self.standing_gain("grace", "challenges_won") == 1,
                          f"rewards {STAKE - STAKE * 7000 // 10000}, 1 win",
                          f"{self.standing_gain('grace', 'rewards_wei')}, {self.standing_gain('grace', 'challenges_won')}")

    def _challenge_carol(self, section: str, bond: int) -> None:
        cid = self._open_challenge("grace", "carol", "heidi", section, "grace challenges carol (a frivolous claim)")
        self.state["challenge_carol"] = cid
        item = self._resolve("grace", cid, section, "validators resolve the frivolous challenge")
        carol = self.work("carol")
        self.findings["challenge:carol"] = {k: item[k] for k in ("status", "relation", "confidence", "rationale", "reason")}
        self.report.check(section, "the frivolous challenge is dismissed",
                          item["status"] == "dismissed" and carol["status"] == "attributed",
                          "dismissed; carol unaffected", f"{item['status']}; {carol['status']}")
        self.report.check(section, "grace's bond goes to the challenged author",
                          self.standing_gain("carol", "rewards_wei") == bond
                          and self.standing_gain("grace", "challenges_lost") == 1
                          and int(carol["stake_wei"]) == STAKE and int(carol["open_challenge"]) == 0
                          and int(carol["challenges_resolved"]) == 1,
                          f"carol rewards {bond}, 1 loss, stake intact",
                          f"{self.standing_gain('carol', 'rewards_wei')}, {self.standing_gain('grace', 'challenges_lost')}")
        self.revert_check(section, "the same pair cannot be litigated twice", "grace", "challenge_work",
                          [self.ids["carol"], self.ids["heidi"]])

    def phase_third_party(self) -> None:
        section = "6. Grace period: the injured party screens the copy"
        grace = int(self.limits.get("screen_grace", 1800))

        def action() -> None:
            bob = self.work("bob")
            self.chain.sleep_until(int(bob["revealed_at"]) + grace + 30, "bob's grace period to end")
            work = self.screen_until_decided("alice", "bob", section, "alice screens bob's unscreened copy")
            self.note_finding("bob", work)
            self.report.check(section, "bob's near-verbatim copy is convicted by consensus",
                              work["status"] == "copy" and int(work["copy_of"]) == self.ids["alice"],
                              f"copy_of {self.ids['alice']}", f"{work['status']} copy_of {work['copy_of']}")
            self.report.check(section, "bob's whole stake moved to alice",
                              int(work["stake_wei"]) == 0 and self.standing_gain("bob", "forfeited_wei") == STAKE,
                              f"stake 0, forfeited {STAKE}",
                              f"{work['stake_wei']}, {self.standing_gain('bob', 'forfeited_wei')}")
        self.once("third-party:bob", action)

    def phase_tips(self) -> None:
        section = "7. Royalty routing"

        def action() -> None:
            self.tx("frank", "tip_work", [self.ids["carol"]], value=TIP_CAROL,
                    label="frank tips carol's extension", section=section)
            self.tx("frank", "tip_work", [self.ids["alice"]], value=TIP_ALICE,
                    label="frank tips alice's original", section=section)
            parents_share = TIP_CAROL * 3000 // 10000
            self.report.check(section, "carol keeps 70% of her tip as author",
                              self.standing_gain("carol", "royalties_wei") == TIP_CAROL - parents_share,
                              TIP_CAROL - parents_share, self.standing_gain("carol", "royalties_wei"))
            self.report.check(section, "alice receives the 30% lineage share as carol's verified parent",
                              self.standing_gain("alice", "lineage_royalties_wei") == parents_share,
                              parents_share, self.standing_gain("alice", "lineage_royalties_wei"))
            self.report.check(section, "alice keeps 100% of the tip to her own work",
                              self.standing_gain("alice", "royalties_wei") == TIP_ALICE,
                              TIP_ALICE, self.standing_gain("alice", "royalties_wei"))
            self.report.check(section, "tips are recorded on the work",
                              int(self.work("carol")["tips_wei"]) == TIP_CAROL
                              and int(self.work("alice")["tips_wei"]) == TIP_ALICE,
                              f"{TIP_CAROL} / {TIP_ALICE}",
                              f"{self.work('carol')['tips_wei']} / {self.work('alice')['tips_wei']}")
        self.once("tips", action)
        self.once("tip:bob", lambda: self.revert_check(
            section, "a convicted copy cannot be tipped", "frank", "tip_work", [self.ids["bob"]], value=TIP_ALICE))
        self.once("tip:dave", lambda: self.revert_check(
            section, "a rejected work cannot be tipped", "stranger", "tip_work", [self.ids["dave"]], value=TIP_ALICE))

    def phase_stakes(self) -> None:
        section = "8. Stakes"

        def action() -> None:
            self.tx("dave", "release_stake", [self.ids["dave"]], label="dave reclaims his rejected work's stake",
                    section=section)
            self.report.check(section, "a rejected work's stake is released at once",
                              int(self.work("dave")["stake_wei"]) == 0, 0, self.work("dave")["stake_wei"])
        self.once("release:dave", action)
        self.once("release:alice", lambda: self.revert_check(
            section, "a cleared work's stake stays locked while it can be challenged", "alice",
            "release_stake", [self.ids["alice"]]))
        self.once("release:bob", lambda: self.revert_check(
            section, "a forfeited stake cannot be released", "bob", "release_stake", [self.ids["bob"]]))

    def phase_views(self) -> None:
        section = "9. Read API and books"
        final = {name: self.work(name) for name in AUTHORS}
        for name in AUTHORS:
            self.report.check(section, f"{name} ended as {EXPECTED_STATUS[name]}",
                              final[name]["status"] == EXPECTED_STATUS[name], EXPECTED_STATUS[name],
                              final[name]["status"])
        lineage = self.view("get_lineage", [self.ids["carol"]])
        self.report.check(section, "carol's lineage is alice (depth 1)",
                          [(a["work_id"], a["depth"]) for a in lineage["ancestors"]] == [(self.ids["alice"], 1)],
                          [(self.ids["alice"], 1)], lineage["ancestors"])
        found = set()
        for page_number in range(5):
            page = self.view("list_works", [page_number * 20, 20])
            found |= {e["work_id"] for e in page["entries"]}
            if not page["has_more"]:
                break
        missing = sorted(self.ids[n] for n in AUTHORS if self.ids[n] not in found)
        self.report.check(section, "every work of this run is in the on-chain index",
                          not missing, "all six listed",
                          "all six listed" if not missing else f"missing work ids {missing}")
        accounting = self.view("get_accounting")
        run_stakes = sum(int(final[name]["stake_wei"]) for name in AUTHORS)
        self.report.check(section, "locked stakes grew by exactly the stakes still held by this run's works",
                          self.delta(accounting, "total_locked_stakes") == run_stakes,
                          run_stakes, self.delta(accounting, "total_locked_stakes"))
        self.report.check(section, "no bond is left locked",
                          self.delta(accounting, "total_locked_bonds") == 0, 0,
                          self.delta(accounting, "total_locked_bonds"))
        gains = {name: self.credit_gain(name) for name in ACCOUNTS}
        self.report.check(section, "credits grew by exactly the sum of the accounts' credit gains",
                          self.delta(accounting, "total_credits") == sum(gains.values()),
                          sum(gains.values()), self.delta(accounting, "total_credits"))
        self.report.check(section, "the contract is solvent", accounting["solvent"] is True, True,
                          accounting["solvent"])
        bond = int(self.limits.get("challenge_bond_wei", 10**14))
        forfeit_erin_alice = STAKE * 7000 // 10000
        parents_share = TIP_CAROL * 3000 // 10000
        expected = {
            "alice": forfeit_erin_alice + STAKE + parents_share + TIP_ALICE,
            "carol": bond + (TIP_CAROL - parents_share),
            "grace": bond + (STAKE - forfeit_erin_alice),
            "dave": STAKE,
            "heidi": 0, "bob": 0, "erin": 0, "frank": 0, "stranger": 0,
        }
        for name, wei in expected.items():
            self.report.check(section, f"{name}'s credit gain is exactly {wei}", gains[name] == wei, wei, gains[name])
        self.state["expected_credit"] = expected
        self.save()
        self.report.sections[section] = {"accounting": accounting, "expected_credit": expected}

    def phase_withdraw(self) -> None:
        section = "10. Native GEN withdrawals"
        expected = self.state["expected_credit"]
        for name, wei in expected.items():
            if wei == 0 or self.state.setdefault("withdrawn", {}).get(name):
                continue
            before = self.chain.balance(name)
            record = self.tx(name, "withdraw_credit", [], label=f"{name} withdraws credit", section=section)
            self.report.check(section, f"{name} withdraw_credit succeeded",
                              record.result == "FINISHED_WITH_RETURN", "FINISHED_WITH_RETURN",
                              record.result or record.note)
            after = self.settled_balance(name)
            gained = after - before
            # The caller pays the v0.6 transaction fee from its native balance, so the balance
            # grows by the credit minus the net fee (fee deposit less the refund of the unused part).
            net_fee = wei - gained
            self.report.check(section, f"{name} received {wei} wei net of the transaction fee",
                              0 <= net_fee <= MAX_NET_FEE,
                              f"gained = {wei} - net_fee with 0 <= net_fee <= {MAX_NET_FEE}",
                              f"gained {gained} (net_fee {net_fee})")
            self.report.check(section, f"{name} ledger credit cleared", self.credit_gain(name) == 0, 0,
                              self.credit_gain(name))
            self.state["withdrawn"][name] = True
            self.save()
        self.once("withdraw:nothing", lambda: self.revert_check(
            section, "a stranger has nothing to withdraw", "stranger", "withdraw_credit", []))
        accounting = self.view("get_accounting")
        self.report.check(section, "no credit from this run remains (change since run start)",
                          self.delta(accounting, "total_credits") == 0, 0, self.delta(accounting, "total_credits"))
        self.report.check(section, "the contract is still solvent", accounting["solvent"] is True, True,
                          accounting["solvent"])
        self.report.sections[section] = {"accounting": accounting}

    def run(self) -> None:
        for phase in (self.phase_funding, self.phase_publish, self.phase_retrieval, self.phase_screen,
                      self.phase_challenges, self.phase_third_party, self.phase_tips, self.phase_stakes,
                      self.phase_views, self.phase_withdraw):
            phase()
        self.report.sections["findings"] = self.findings


# -------------------------------------------------------------------------------- report


def write_report(report: Report, directory: Path, contract: str, base_url: str) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    json_path = directory / f"live-e2e-{stamp}.json"
    md_path = directory / f"live-e2e-{stamp}.md"
    passed = sum(1 for c in report.checks if c.passed)
    failed = len(report.checks) - passed
    payload = {
        "started": report.started, "finished": report.finished, "contract": contract,
        "fixture_base_url": base_url, "environment": report.environment,
        "passed": passed, "failed": failed, "fatal": report.fatal,
        "checks": [c.__dict__ for c in report.checks],
        "transactions": [dict(t.__dict__, link=t.link) for t in report.txs],
        "sections": report.sections,
    }
    json_path.write_text(json.dumps(payload, indent=2, default=str))

    verdict = "PASS" if report.all_passed else "FAIL"
    lines = [
        f"# Stemma live end-to-end report - {verdict}", "",
        "- Network: GenLayer Studionet",
        f"- Contract: [{contract}]({EXPLORER_ADDRESS}{contract})",
        f"- Started / finished (UTC): {report.started} / {report.finished}",
        f"- Checks: **{passed} passed, {failed} failed**",
        f"- Fixture base URL: `{base_url}`",
    ]
    for key, value in report.environment.items():
        lines.append(f"- {key}: `{value}`")
    if report.fatal:
        lines += ["", "## Run aborted", "", "```", report.fatal, "```"]
    lines += ["", "## Checks", "", "| Result | Section | Check | Expected | Observed |",
              "| --- | --- | --- | --- | --- |"]
    for check in report.checks:
        mark = "PASS" if check.passed else "**FAIL**"
        row = [mark, check.section, check.name, check.expected, check.observed]
        lines.append("| " + " | ".join(str(c).replace("|", "\\|").replace("\n", " ") for c in row) + " |")
    lines += ["", "## Transactions", "", "| # | Step | Account | Function | Result | Status | Seconds | Tx |",
              "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for number, tx in enumerate(report.txs, 1):
        link = f"[{tx.tx_hash[:12]}...]({tx.link})" if tx.tx_hash else (tx.note or "-")
        expected = " (expected revert)" if tx.expected == "revert" else ""
        lines.append(f"| {number} | {tx.label}{expected} | `{tx.account[:10]}...` | `{tx.function}` | "
                     f"{tx.result or '-'} | {tx.status or '-'} | {tx.seconds} | {link} |")
    findings = report.sections.get("findings", {})
    if findings:
        lines += ["", "## Validator findings", "",
                  "| Subject | Verdict | Confidence | Reason | Rationale |",
                  "| --- | --- | --- | --- | --- |"]
        for subject, item in findings.items():
            lines.append(f"| {subject} | {item.get('status')} | {item.get('confidence')} | "
                         f"{item.get('reason') or item.get('relation') or '-'} | "
                         f"{str(item.get('rationale')).replace('|', '/')} |")
    lines += ["", "## Notes", "",
              "- Pass/fail is decided from state read back from the contract, not from receipts.",
              "- `FINISHED_WITH_ERROR` on a step marked *expected revert* is the desired outcome.",
              "- Verdicts come from real validators and a real LLM; a failed screening check can mean "
              "the model disagreed with the fixture, so read the rationale before suspecting the contract."]
    md_path.write_text("\n".join(lines) + "\n")
    return md_path, json_path


# ---------------------------------------------------------------------------------- main


def environment_info(chain_name: str) -> dict:
    info = {"python": platform.python_version(), "platform": platform.platform(),
            "network": chain_name, "git_commit": git_output("rev-parse", "HEAD") or "unknown",
            "contract_sha256": hashlib.sha256(CONTRACT_PATH.read_bytes()).hexdigest()}
    for package in ("genlayer-py", "genlayer-test"):
        try:
            from importlib.metadata import version
            info[package] = version(package)
        except Exception:  # noqa: BLE001
            info[package] = "not installed"
    return info


def load_state(path: Path, resume: str | None) -> tuple[dict, Path]:
    if resume:
        candidate = STATE_DIR / f"run-{resume}.json"
        if not candidate.exists():
            raise ChainError(f"No saved run {resume} in {STATE_DIR}")
        return json.loads(candidate.read_text()), candidate
    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d%H%M%S")
    state = {"run_id": run_id, "salts": {n: new_salt() for n in AUTHORS}, "keys": {}}
    keys_file = STATE_DIR / "accounts.json"
    if keys_file.exists():
        state["keys"] = json.loads(keys_file.read_text())
    return state, STATE_DIR / f"run-{run_id}.json"


def main(argv: list[str] | None = None, chain_factory: Callable | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--address", default=os.environ.get("STEMMA_ADDRESS"),
                        help="deployed Stemma contract (or env STEMMA_ADDRESS)")
    parser.add_argument("--deploy", action="store_true", help="deploy contracts/stemma.py first")
    parser.add_argument("--fixture-base-url", default=os.environ.get("FIXTURE_BASE_URL"))
    parser.add_argument("--skip-fixture-check", action="store_true")
    parser.add_argument("--wait-seconds", type=int, default=900, help="per-transaction wait budget")
    parser.add_argument("--rpc-url", default=os.environ.get("GENLAYER_RPC_URL"))
    parser.add_argument("--resume", help="run id from a previous (interrupted) run")
    parser.add_argument("--allow-existing", action="store_true",
                        help="run even if the contract already holds works (see the module docstring)")
    parser.add_argument("--check-only", action="store_true",
                        help="verify tooling, fixtures and RPC reachability, then stop")
    args = parser.parse_args(argv)

    report = Report()
    report.environment = environment_info("studionet")
    contract = args.address or ""
    base_url = ""
    exit_code = 1
    try:
        state, state_path = load_state(STATE_DIR / "accounts.json", args.resume)
        base_url = args.fixture_base_url and fixture_base_url(args.fixture_base_url) \
            or state.get("fixture_base_url") or fixture_base_url(None)
        state["fixture_base_url"] = base_url
        fixtures = load_fixtures(base_url, verify=not args.skip_fixture_check)
        log(f"fixtures verified at {base_url}")
        if not contract and not args.deploy and not chain_factory:
            raise ChainError("Pass --address of your deployed Stemma contract, or use --deploy.")
        chain = (chain_factory(state) if chain_factory
                 else GenLayerChain(contract or "0x" + "0" * 40, state, args.rpc_url, args.wait_seconds))
        if args.deploy and not chain_factory:
            log("deploying contracts/stemma.py")
            contract = chain.deploy(CONTRACT_PATH.read_text())
            chain.contract = contract
            log(f"deployed at {contract}")
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "accounts.json").write_text(json.dumps(state["keys"], indent=2))
        info = chain.read("get_info", [])
        report.check("0. Preflight", "contract answers get_info as Stemma", info.get("name") == "Stemma",
                     "Stemma", info.get("name"))
        report.environment["contract_version"] = info.get("version")
        features = list(info.get("features") or [])
        report.check("0. Preflight", "contract is v0.4.x with every feature",
                     str(info.get("version", "")).startswith("0.4.") and all(f in features for f in REQUIRED_FEATURES),
                     f"0.4.x with {REQUIRED_FEATURES}", f"{info.get('version')} with {features}")
        scenario = Scenario(chain, report, fixtures, state, state_path, args.allow_existing)
        if args.check_only:
            scenario.read_limits()
            scenario.print_funding_plan()
            try:
                page = chain.read("list_works", [0, 1])
                count = chain.read("get_work_count", [])
                standing = chain.read("get_standing", [chain.address("alice")])
                accounting = chain.read("get_accounting", [])
                report.check("0. Preflight", "read API answers (index, count, standing, accounting)",
                             "entries" in page and int(count) >= 0 and "works_sealed" in standing
                             and "solvent" in accounting,
                             "list_works / get_work_count / get_standing / get_accounting", "answered")
                report.check("0. Preflight", "contract holds no earlier works (clean slate for the scenario)",
                             int(count) == 0 or args.allow_existing, "0 works", f"{count} works")
            except Exception as error:  # noqa: BLE001
                report.check("0. Preflight", "read API answers (index, count, standing, accounting)",
                             False, "answered", f"{type(error).__name__}: {error}")
            log("check-only run finished: tooling, fixtures and contract are reachable")
            return 0 if report.all_passed else 1
        scenario.run()
        exit_code = 0 if report.all_passed else 1
    except ChainError as error:
        report.fatal = str(error)
        exit_code = 2
    except KeyboardInterrupt:
        report.fatal = "Interrupted. Resume with --resume " + (locals().get("state", {}) or {}).get("run_id", "")
        exit_code = 130
    except Exception:  # noqa: BLE001
        report.fatal = traceback.format_exc()
        exit_code = 2
    finally:
        report.finished = utc_now()
        if report.checks or report.fatal:
            md_path, json_path = write_report(report, REPORT_DIR, contract or "(none)", base_url)
            log(f"report written: {os.path.relpath(md_path)} and {json_path.name}")
        if report.fatal:
            log("ABORTED: " + report.fatal.strip().splitlines()[-1])
        passed = sum(1 for c in report.checks if c.passed)
        log(f"{passed}/{len(report.checks)} checks passed")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
