# Threat model

Stemma moves money on the strength of an LLM's reading of text that an adversary wrote. This file lists what is defended, how, and what is deliberately not claimed.

## Defended

| Threat | Defence |
| --- | --- |
| **Priority theft.** Copy a work after seeing it | Sealed commitments: ids are assigned at seal time, content is hidden until reveal, and the commitment binds the author address. A replayed commitment cannot be revealed by anyone who lacks the preimage. A copier can only seal *behind* the original. |
| **Clearing a copy before the original is screened** | Works are indexed on reveal and `pending` works are valid candidates, so screening order cannot launder a copy. Anyone may screen a pending work after a 30 minute grace period, so the injured party can force the verdict (and collects the stake). |
| **Prompt injection in the new work** | Fenced, tagged, sanitized quoting; the model must *report* injection; a report becomes `rejected` (tier 1) or `revoked` with forfeiture (tier 2) by deterministic code. |
| **Prompt injection planted in an earlier work to frame later authors** | Candidates are checked too: a candidate flagged as instructing the reviewer cannot be used to convict anyone, and validators must agree on which candidates were ignored. |
| **Validators drifting on prose** | Equivalence compares only state-changing findings; confidence below 80 is never decisive; two failures always agree; a decisive answer never confirms a failure. |
| **Evidence games on the challenge path** | Byte-exact SHA-256 over what was committed at reveal. Transport errors, redirects, 4xx and 5xx are retryable and never penalize anyone. Only the author's own committed bytes can be at fault, the earlier side is checked first, and an earlier-side fault only voids the challenge. |
| **Collusion** (a plagiarist challenging their own copy) | The forfeited stake goes 70% to the original's author, so a Sybil pair loses at least 70% of the stake (`test_economics.py`). |
| **Stuck funds** | Every state has an exit: seals can be cancelled, pending works are decided within 4 calls (or rejected), challenges resolve, void or expire, stakes release, credit withdraws. |
| **Reentrancy / partial settlement** | Pull-payment ledger; credit is zeroed before the only outgoing transfer. |
| **Ledger drift** | Accounting identity asserted after every step of a seeded stateful fuzzer, and by the live run against real balances. |

## Not defended, by design

* **Truth and ownership.** Stemma records what a bounded validator assessment found about texts that were sealed in a given order. It does not prove authorship, legality or originality in the world.
* **Paraphrase against tier 1.** Retrieval is lexical. A deep paraphrase shares too few sketch entries and is never compared at tier 1; tier 2 (human nominated, full text) exists for exactly this. If nobody challenges, it stands.
* **Posting-list saturation.** A token's posting list holds the first 24 works that used it. An adversary who floods a vocabulary *before* a victim's work is indexed can make later look-alikes harder to retrieve. This costs one stake per flooding work and cannot create a false conviction.
* **A challenged author who cloaks their file** (serves different bytes to different validators) can make resolution fail, never win it: the challenge ends void after 4 calls with the bond returned and can be reopened. Host content on a content-addressed or commit-pinned URL (for example raw.githubusercontent.com at a commit) to avoid this.
* **A challenger who griefs** by holding an open challenge can delay a stake release for at most the 7 day TTL, and anyone (including the victim) can resolve the challenge at once. The attacker pays validator fees and loses the bond if the claim is dismissed.
* **Model error.** Two honest validators can both be wrong. The 80 confidence floor, unanimity on the state-changing findings, the dismissal of frivolous challenges and the 70/30 split exist to make errors expensive for whoever triggers them, not to make them impossible.
* **Clawback.** Tips and royalties already paid to a work later judged a copy are not recovered.
* **Large hostile registries.** Retrieval and views are bounded, but a registry with thousands of works sharing one vocabulary will saturate posting lists.

## Review checklist for changes

1. Does the change let *model prose* (rather than a normalized enum/number) reach state?
2. Does every new outcome word appear in `_screen_equivalent` / `_challenge_equivalent`?
3. Does every new path keep the accounting identity (add it to the fuzzer's action set)?
4. Can any party be penalized for an *infrastructure* fault (network, host, validator disagreement)? It must not.
5. Is there still a way out of every state?
