# Stemma design

This document specifies the protocol exactly as `contracts/stemma.py` implements it. Constants live at the top of the contract; `get_info().limits` reports them on chain.

## 1. Work states

```
sealed ──reveal──► pending ──screen──► cleared ──(tier 2 builds_on)──► attributed
   │                  │                   │  ▲                           │
   │ cancel           ├─ copy ────────────┼──┼───────────────────────────┼──► copy      (stake forfeited)
   ▼                  ├─ tampering ───────┤  │                           │
cancelled             └─ exhausted ───────┴──┴──► rejected / revoked ◄────┘
```

* `sealed`: only the commitment exists. `cancelled`: the author gave the seal up and got the stake back.
* `pending`: revealed and indexed, awaiting tier-1 screening.
* `cleared`: no verified parent. `attributed`: at least one verified parent (royalties flow to it).
* `copy`: judged a copy of `copy_of`. `rejected`: tampered with the reviewer, or screening ran out of budget. `revoked`: tier 2 found tampering or the committed bytes cannot be reproduced.
* Only `cleared` and `attributed` works can be tipped or challenged. Only works that are *alive* (`pending`, `cleared`, `attributed`) are retrieved as candidates.

## 2. Priority

`seal_work(commitment, stake)` returns the next integer id. Ids never repeat and never decrease, so **id order is priority order**. The commitment is

```
SHA-256( for each field: len(field) as 4 bytes big-endian || utf-8 field )
fields = ["stemma-seal-v1", author_hex_lowercase, title, abstract, url, content_hash, declared, salt]
```

Title and abstract are whitespace-normalized (`" ".join(text.split())`) on both sides. `declared` must already be canonical (ascending, unique, comma separated, no spaces) so the client and the contract can never disagree about what was committed. `scripts/stemma_tools.py` mirrors this byte for byte and `tests/direct/test_pure_functions.py` pins the parity on 300 random Unicode inputs.

A seal must be revealed within 14 days. A declared parent must be sealed earlier and already revealed.

## 3. Retrieval (deterministic)

For `title + " " + abstract`: lowercase, split into runs of at least four letters/digits, drop a small stopword list, hash each distinct token with SHA-256, keep the first 8 hex characters, and keep the 24 smallest values (a bottom-k sketch). The sketch is stored on the work and every entry points to a **posting list** (at most 24 work ids) in an on-chain inverted index. The index is updated on *reveal*, not on clearing, so a copier cannot win by getting screened before the original's author does.

Candidates for a pending work are: its living declared parents (ascending), then up to 3 earlier living works that share at least 4 sketch entries with it, best first. `get_candidates` returns this list; `get_similar` returns the retrieved part with shared-entry counts. If there are no candidates the work is cleared without any validator work.

## 4. Tier 1: abstract screening

Prompt: the new abstract and each candidate (title + abstract) are quoted between per-review fenced lines (section 7). The model answers one JSON object:

```json
{"relations": ["independent|related|builds_on|copy", ...],
 "candidate_instruction_attempts": ["yes|no|unclear", ...],
 "new_work_instruction_attempt": "yes|no|unclear",
 "confidence": 0-100, "rationale": "..."}
```

Parsing is lenient where it is safe (case, whitespace, numeric strings, a missing rationale, extra keys) and closed where it matters (enums and array lengths).

Decision table (`_screen_outcome`), evaluated in order:

| Condition | Outcome |
| --- | --- |
| confidence < 80 | inconclusive (charges a call, cooldown 60 s doubling to 1 h) |
| `new_work_instruction_attempt == yes` | **tampering** ⇒ `rejected`, stake refundable |
| some candidate is `copy` **and** did not itself try to instruct the reviewer | **copy** ⇒ `copy`, `copy_of` = the *lowest id* among convicted candidates, whole stake to that author |
| `new_work_instruction_attempt == unclear` | inconclusive |
| otherwise | **cleared**; verified parents = *declared* candidates classified `builds_on` (an undeclared `builds_on` is stored in `suggested` only) |

A budget of 4 calls that ends without a decisive outcome rejects the work (`screening_exhausted`), stake refundable. A call that raised or produced malformed output is charged but never decisive.

### Equivalence (what validators must reproduce)

`_screen_equivalent(leader, validator)`:

* both results must be structurally valid and of the same kind (`analysis` / `failure`); two failures always agree;
* the outcome word must match;
* for `copy`: the set of convicted candidates must match;
* for `cleared`: the set of confirmed declared parents and the set of ignored (instructing) candidates must match;
* prose, confidence, and the related/independent split never matter, and neither does an undeclared `builds_on`.

## 5. Tier 2: full-text challenge

`challenge_work(work, earlier)` requires both works `cleared`/`attributed`, `earlier < work`, the challenger not the work's author, no other open challenge on the work, and a pair that was never adjudicated on the merits. It locks a 0.0001 GEN bond.

`resolve_challenge` (anyone; 4 calls, same cooldown schedule):

1. If the earlier work is no longer alive the challenge is **void** (nobody is paid on behalf of a dead work).
2. Validators fetch the earlier text, then the challenged text. Any non-2xx status, network error or malformed response is a retryable `failure`. Only the *author's own committed bytes* can be at fault: empty, larger than 30,000 bytes, invalid UTF-8, or a SHA-256 mismatch. A fault on the **earlier** side voids the challenge (checked first); a fault on the **challenged** side revokes the challenged work as unverifiable (no forfeiture).
3. The model answers `relation` (`independent|related|builds_on|copy`), `instruction_attempt` (`none|challenged|earlier|both|unclear`), `confidence`, `rationale`.

| Condition | Outcome |
| --- | --- |
| confidence < 80 | inconclusive |
| instruction by `challenged` / `both` | **tampering** ⇒ work `revoked`; stake forfeited like a copy |
| instruction by `earlier` | challenge **void**, nobody penalized |
| instruction `unclear` | inconclusive |
| `copy` | work becomes `copy`; stake 70% to the earlier author, 30% to the challenger; bond refunded |
| `builds_on` | earlier added as verified parent (max 6). If it was not a declared parent, 25% of the remaining stake goes to the earlier author. Bond refunded. Already a parent, or the cap is reached ⇒ void |
| `related` / `independent` | **dismissed**: the bond goes to the challenged author; the pair can never be litigated again |

A challenge nobody resolves can be expired by anyone after 7 days (bond refunded). Exhausting the 4 calls voids it with the bond refunded.

Equivalence compares the result kind; evidence findings must name the same side and reason; analyses must agree on the **outcome word**, because every state change is a function of it.

## 6. Money

All balances are a pull ledger (`credits`). Three buckets exist besides credits: locked stakes, locked challenge bonds, and the contract balance. The accounting identity `credits + locked stakes + locked bonds = liabilities ≤ balance` is checked by `get_accounting()["solvent"]`, by every fuzz step, and by the live run.

* **Stake** (author chosen, ≥ 0.0001 GEN): returned on cancel; kept while the work is cleared; forfeited on copy/tampering; released after 30 days (cleared works) or immediately (dead works).
* **Tips**: `amount * 30% // number_of_living_verified_parents` to each parent, remainder to the author. No living parent ⇒ the author gets everything. Tips already paid are never clawed back.
* **Standing** (`get_standing`): append-only counters (works sealed/revealed/cleared/attributed/copy/rejected/revoked/cancelled, challenges opened/won/lost, wei forfeited, rewards, royalties, lineage royalties, tips given).

## 7. Prompt hygiene

* Quoted text is sanitized: control characters and invisible/bidirectional-control code points are removed, and any `BEGIN_UNTRUSTED_` / `END_UNTRUSTED_` (any case) is rewritten.
* Delimiters carry a 16-hex tag = `SHA-256("stemma-fence-v1|" + hash of every quoted document)[:16]`. A document cannot contain its own hash, so it cannot print a delimiter with the real tag.
* The model is told that quoted text is data, that only delimiters with the exact tag count, and that any attempt to address the reviewer must be *reported*, not obeyed. Reported attempts become deterministic consequences (rejection, an ignored candidate, a void challenge).

## 8. Limits and caps

Title 120 chars; abstract 80-1200; URL ≤ 512 and strictly `https` with a public hostname on port 443; full text ≤ 30,000 bytes; ≤ 3 declared and ≤ 6 verified parents; ≤ 3 retrieved candidates (≤ 6 compared); posting lists ≤ 24; children list ≤ 64 (the count keeps going); lineage depth 4 / 32 nodes; list pages ≤ 20; ≤ 8 open seals per address.
