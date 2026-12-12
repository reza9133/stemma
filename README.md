# Stemma

**An on-chain genealogy of written works, where GenLayer validators decide who copied whom and royalties follow the family tree.**

A *stemma* is the family tree textual scholars draw to show which manuscript was copied from which. Stemma (this project) keeps that tree on GenLayer for any short written work: a research note, a design brief, a poem, a protocol spec. It is an Intelligent Contract for **GenLayer Studionet** (Studio v0.123, Consensus v0.6, GenVM v0.4).

The one thing a deterministic contract cannot do is read two texts and say whether one is *independent of*, *built on* or *a copy of* the other. GenLayer can: the validators run an LLM, and the contract turns their agreed finding into money moving. Everything else (priority, retrieval, splitting tips, forfeiting stakes) is plain deterministic code, so the AI is used exactly where it is irreplaceable and nowhere else.

```
 seal ──► reveal ──► screen (tier 1) ──► cleared / attributed ──► tips split 70 / 30 along the tree
 (priority)         validators read          │
                    abstracts                ├─► challenge (tier 2): validators FETCH both full texts
                                             │   over HTTPS, verify SHA-256, compare, and slash or attribute
                                             └─► copy ⇒ stake forfeited to the original's author
```

## Why this is not the usual "AI judge"

| Idea | What Stemma does |
| --- | --- |
| *Who was first?* | **Sealed priority.** An author publishes only a commitment and gets an id. Ids strictly increase, so an earlier seal always outranks a later one, and nobody can read the text before it is sealed. A copier who sees your reveal can only seal *behind* you. |
| *Find the candidates cheaply* | **Deterministic retrieval.** Each abstract is reduced to a 24-entry bottom-k sketch and indexed on chain. A new work is compared only with the earlier works that share vocabulary (plus its declared parents). The LLM never sees the whole registry, and the candidate list is a public view (`get_candidates`). |
| *Judge the relationship* | **Tier 1: validators read abstracts.** Each candidate is classified `independent / related / builds_on / copy`, and prompt-injection attempts in the new work *or in any candidate* are reported separately. |
| *Catch what lexical retrieval misses* | **Tier 2: full-text challenges.** A challenger posts a bond; validators fetch **both full documents over HTTPS**, verify their committed SHA-256, and compare them. Paraphrase with synonyms is caught here. |
| *Turn opinions into state* | **Deterministic decision tables.** Model prose never decides anything. Validators must reproduce only the *state-changing* findings (which candidates are copies, which declared parents are `builds_on`, who tampered), never the wording and never the exact confidence. Below confidence 80 nothing is decisive. |
| *Follow the money* | **Lineage royalties.** A tip to a work is split on chain: the author keeps 70%, verified living parents share 30%. A copy forfeits its stake to the original's author. |

## How GenLayer's AI is used

| Mechanism | Where |
| --- | --- |
| `gl.nondet.exec_prompt(..., response_format="json")` | tier-1 screening of abstracts; tier-2 comparison of full texts |
| `gl.nondet.web.get` | tier-2 fetch of both documents; byte-exact SHA-256 check; every non-2xx status or network error is *retryable*, only the author's own committed bytes can be at fault |
| `gl.vm.run_nondet(leader_fn, validator_fn)` | custom Equivalence Principle: validators re-run the observation and must agree on the state-changing findings (see `_screen_equivalent`, `_challenge_equivalent`) |
| Untrusted-data fencing | every quoted document sits between `BEGIN_UNTRUSTED_*#tag` / `END_UNTRUSTED_*#tag` lines. The tag is a hash of every quoted document's SHA-256, so no document can print a valid delimiter; invisible and bidi-control characters are stripped before quoting |

## Lifecycle and economics

| Step | Who | What happens |
| --- | --- | --- |
| `deposit_credit` | anyone | native GEN becomes withdrawable credit (pull-payment ledger) |
| `seal_work(commitment, stake)` | author | locks `stake` (min 0.0001 GEN), hands out the priority id; at most 8 open seals per address |
| `reveal_work(...)` | author, within 14 days | publishes title, abstract (stored on chain), URL + SHA-256 of the full text, declared parents; commitment is recomputed |
| `screen_work(id)` | author, or **anyone** after a 30 minute grace period | tier 1. No candidates ⇒ cleared with zero validator work. Otherwise validators classify; result is `cleared`, `attributed`, `copy` (whole stake to the original's author) or `rejected` (reviewer tampering). 4 calls max, doubling cooldown |
| `challenge_work(id, earlier)` | any non-author, posts a 0.0001 GEN bond | tier 2 on a cleared work |
| `resolve_challenge(id)` | anyone | `copy` or reviewer tampering ⇒ work revoked, stake forfeited 70% to the original's author and 30% to the challenger, bond returned. `builds_on` ⇒ parent added (25% of the stake slashed to the earlier author if the derivation was *not declared*). `related/independent` ⇒ dismissed, bond goes to the challenged author. Evidence faults only ever hurt the author whose bytes are bad |
| `tip_work(id)` | anyone, payable | author 70%, living verified parents split 30% (dust to the author) |
| `release_stake(id)` | author | rejected/revoked works at once; cleared works 30 days after clearing and only with no open challenge |
| `withdraw_credit()` | anyone with credit | credit is cleared first, then native GEN is sent |

Nothing in settlement emits a transfer except `withdraw_credit`, so there is no partial-failure state, and `get_accounting()` exposes the identity *credits + locked stakes + locked bonds = liabilities ≤ balance*.

## Quick start

Requirements: Python 3.12, the pinned tooling in `requirements.txt` (`genlayer-py==0.19.0`, `genlayer-test==0.30.0`, `genvm-linter==0.11.0`).

```bash
python -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
export GENVM_VERSION=v0.6.0-rc16

python scripts/preflight.py --write-schema    # lint + ABI schema + every Direct Mode test (about 2 minutes)
```

`preflight` is the release gate: `genvm-lint`, ABI generation against the exact runner Studionet executes (`v0.6.0-rc16`), and 250+ Direct Mode tests with zero skips, including a seeded stateful fuzzer, the full decision tables, validator-equivalence matrices, and an offline rehearsal of the entire live scenario.

### Deploy and run the live end-to-end test (GitHub Codespaces)

1. Push this repository to **GitHub** (public, so validators can fetch the fixtures) and open a Codespace on it.
2. Run one command:

   ```bash
   bash scripts/run_live_e2e.sh --deploy
   ```

   It installs the pinned tooling, runs the offline gate, checks that `HEAD` is pushed, deploys a fresh contract to Studionet, drives the whole story with real validators and a real LLM, writes `reports/live-e2e-*.md|json`, and commits the report. Expect roughly an hour of real network time.

   Already deployed? `bash scripts/run_live_e2e.sh --address 0xYourEmptyStemma`. Use an **empty** contract: the scenario registers works about a fixed topic, so a contract that already holds an earlier run would (correctly) flag this run's works as copies.

What the live run proves (about 120 checks, all read back from the contract):

1. Sealing hides the text; reveal matches the commitment; a wrong salt is rejected; priority follows the seal order.
2. Deterministic retrieval picks the expected candidates; a paraphrase evades it (the documented tier-2 blind spot).
3. Validators confirm a declared derivative, reject a prompt-injection attempt, and convict a near-verbatim copy.
4. A full-text challenge (validators fetch and hash both documents) upholds the paraphrase as a copy and forfeits the stake 70/30; a frivolous challenge is dismissed and its bond goes to the victim.
5. The injured party can force the screening of an unscreened copy once the grace period ends.
6. Tips are routed 70/30 along the verified lineage; stakes, books and solvency hold; every account withdraws exactly `credit − net_fee`.

### Author workflow (offline helper)

```bash
python scripts/stemma_cli.py seal --author 0xYou --title "My work" \
  --abstract-file abstract.txt --content-file work.md \
  --url https://raw.githubusercontent.com/you/repo/<commit>/work.md --declared 3,7
# -> prints the commitment and writes a private .stemma-seal-*.json (it holds your salt)
```

Then `seal_work(commitment, stake)`, wait for finality, `python scripts/stemma_cli.py reveal <seal file> --work-id <id>` and call `reveal_work` with those arguments. Compute commitments only locally: sending the text to any remote service before the reveal would defeat the seal.

### Calling the contract with genlayer-py (Studio v0.123 needs `fees`)

```python
from genlayer_py import create_account, create_client
from genlayer_py.chains import studionet

account = create_account()
client = create_client(chain=studionet, account=account)

fees = client.estimate_transaction_fees()
client.write_contract(address=STEMMA, function_name="deposit_credit", args=[],
                      value=3 * 10**14, account=account, fees=fees)
client.write_contract(address=STEMMA, function_name="seal_work", args=[commitment, 3 * 10**14],
                      account=account, fees=fees)

# withdraw_credit emits a native transfer, so its fees must include message allocations
fees = client.estimate_transaction_fees_for_write(
    address=STEMMA, function_name="withdraw_credit", account=account, args=[], value=0)
client.write_contract(address=STEMMA, function_name="withdraw_credit", args=[],
                      account=account, fees=fees)
```

## Read API

`get_info`, `get_work`, `get_work_count`, `list_works(offset, limit)` (newest first, 20 per page), `get_candidates` (exactly whom validators will compare a work with, in prompt order), `get_similar` (the deterministic retrieval step with shared-entry counts), `get_children`, `get_lineage` (verified ancestors, depth 4), `get_challenge`, `get_challenge_count`, `get_standing(address)` (append-only behaviour counters), `get_available_credit`, `get_accounting`. The generated ABI is `artifacts/stemma.abi.json`.

## Studio v0.123 / GenVM v0.4 notes

* Runner header `# { "Depends": "py-genlayer:kzybg95x1gn21dw72m7hyg0maaap04n4nx55j9yt6fkdqxtz6bz0" }`; the contract uses `gl.vm.run_nondet` (no `run_nondet_unsafe`) and has no `__receive__`, no salted child deployments and no decorators on dunder methods.
* Every `deploy` and `write` carries estimated `fees`; test accounts keep a 1 GEN native fee buffer, including accounts that make expected-revert calls and `withdraw_credit` callers. A settled withdrawal is checked as `gained == credit − net_fee` with `0 ≤ net_fee ≤ 0.01 GEN`.
* `genvm-lint lint` works on v0.4 contracts, but `validate`/`schema` cannot unpack the v0.4 `.zip` runners, so the gate generates the ABI through `gltest.direct.sdk_loader` and `genlayer._internal.get_schema` against `v0.6.0-rc16` (see `scripts/abi_schema.py`).
* Direct Mode pins `sdk_version = "v0.6.0-rc16"`, and extra test accounts are funded with `direct_vm.deal` because `genlayer-test` 0.30.0 deducts simulated fees. `tests/direct/conftest.py` also makes mocked LLM answers arrive as JSON text, exactly as on the network.
* RPC pacing (`MIN_RPC_GAP_SECONDS >= 1.5`), transient-error backoff and strict nonce discipline live in `scripts/live_e2e.py`.

## Repository layout

```
contracts/stemma.py          the Intelligent Contract (VERSION 0.4.0, header # v0.4.0)
artifacts/stemma.abi.json    ABI generated against runner v0.6.0-rc16 (checked by the gate)
scripts/preflight.py         release gate: lint, schema, all tests, zero skips
scripts/live_e2e.py          live Studionet scenario with a Markdown + JSON report
scripts/run_live_e2e.sh      one command for a Codespace
scripts/stemma_cli.py        offline seal / reveal helper for authors
scripts/stemma_tools.py      client-side commitment, sketch and fence helpers (byte-for-byte mirrors)
fixtures/live/*.md           the six full texts the validators fetch during the live run
tests/direct/                Direct Mode suite (real GenVM runner, mocked LLM and web)
docs/DESIGN.md               protocol specification and decision tables
docs/THREAT_MODEL.md         what is defended, what is not, and why
docs/DEPLOYMENT.md           step by step Studionet deployment
```

## Limits worth knowing before you rely on it

Stemma certifies nothing about truth, legal ownership or identity: it records what a bounded validator assessment found about registered texts. Retrieval is a lexical *recall aid* (posting lists hold at most 24 works, so late look-alikes of a very popular vocabulary can be missed); paraphrase evades it by design and is the job of tier 2. A challenged author who serves inconsistent bytes can stall, but not win, a challenge. Tips already paid to a work later found to be a copy are not clawed back. See `docs/THREAT_MODEL.md` for the full list.

## Web frontend

React + Vite app in `frontend/`, connected to the Studionet contract
[`0x92061ceAc0D9FC0c55E66Eec0BcDa9f909E01150`](https://explorer-studio.genlayer.com/address/0x92061ceAc0D9FC0c55E66Eec0BcDa9f909E01150).

```bash
cd frontend
npm install
npm run dev
```

Cloudflare Pages: root directory `frontend`, build command `npm run build`, output directory `dist`.
