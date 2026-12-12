# Deploying Stemma on Studionet

Targets Studio v0.123 (`https://studio.genlayer.com/api`, chain id `61999`, runner `v0.6.0-rc16`). v0.2 contracts stop working about two weeks after the Studio v0.123 upgrade, so redeploy rather than reuse an old address.

## 1. Check the toolchain locally

```bash
python -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt
export GENVM_VERSION=v0.6.0-rc16
python scripts/preflight.py --write-schema
```

Expect `preflight=PASS`, `tests_skipped=0` and `schema=matches tracked file`.

## 2. Push the repository (needed for the live test only)

The live scenario makes validators fetch `fixtures/live/*.md`. The runner derives commit-pinned `raw.githubusercontent.com` URLs from your checkout, verifies they serve exactly the local bytes and refuses to start otherwise, so the repository must be **public** and `HEAD` must be pushed.

```bash
git add -A && git commit -m "Stemma" && git push
```

## 3. Deploy and test in a Codespace

```bash
bash scripts/run_live_e2e.sh --deploy
```

Every account the run uses is a throwaway key stored in `.live/accounts.json` (git-ignored). The runner funds them through `sim_fundAccount`; if the faucet refuses, it prints the addresses and amounts and you re-run with `--resume <run id>`.

Useful switches (anything after the first argument is passed to `scripts/live_e2e.py`): `--wait-seconds 1500` for slow periods, `--address 0x...` to reuse an empty deployment, `--check-only` to verify tooling, fixtures and the read API without sending a transaction.

An interrupted run keeps its state in `.live/run-<id>.json`; resume with `python scripts/live_e2e.py --address 0x... --resume <id>`.

## 4. Deploy the production contract

Run the live test against a throw-away deployment, then deploy the contract you will keep. The easiest way is the same runner's deployment path (`python scripts/live_e2e.py --deploy --check-only` deploys and stops), or the `genlayer` CLI (>= 0.40.0, which supports `estimate-fees` and `--fee-profile` on `deploy` and `write`; run `genlayer deploy --help` for the exact flags of your version), pointed at Studionet and at `contracts/stemma.py`.

Deployment takes no constructor arguments. The first thing to call is `get_info()`: it must answer `name == "Stemma"`, `version == "0.4.0"` and list every feature.

## 5. Operating notes

* Every write needs `fees` (`client.estimate_transaction_fees()`; for `withdraw_credit` use `estimate_transaction_fees_for_write`). Writes without fees fail at submission.
* Studionet allows roughly 60 requests per minute per IP: keep a gap of at least 1.5 s between RPC calls and wait for each transaction before sending the next one from the same account.
* `screen_work` and `resolve_challenge` run consensus with an LLM; expect minutes, not seconds. A result with no decisive verdict does not revert: the call is charged against the work's (or challenge's) budget and the cooldown doubles from 60 seconds up to one hour.
* The runner tolerates node hiccups (HTML 502 pages, 429s, dropped connections): while waiting for a receipt it keeps polling the same transaction, and it never re-sends a transaction whose account nonce already advanced. A first live run on Studionet hit exactly such a 502 and is what motivated this behaviour.
