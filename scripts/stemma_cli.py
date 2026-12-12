#!/usr/bin/env python3
"""Offline helper for authors: hash a file, build a seal, and print the matching reveal call.

Nothing here talks to a network. The seal file it writes contains your salt and the text you are
about to protect, so keep it private until you have revealed (it is git-ignored by default).

    python scripts/stemma_cli.py seal --author 0xYou --title "My work" \
        --abstract-file abstract.txt --content-file work.md \
        --url https://raw.githubusercontent.com/you/repo/<commit>/work.md --declared 3,7

Then call ``seal_work(commitment, stake_wei)`` with the printed commitment, wait until the
transaction is final, and call ``reveal_work`` with the arguments stored in the seal file
(``python scripts/stemma_cli.py reveal .stemma-seal-<n>.json --work-id <id>``).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.stemma_tools import (  # noqa: E402
    canonical_ids, clean, commitment, new_salt, sha256_hex, sketch,
)


def build_seal(author: str, title: str, abstract: str, url: str, content: bytes, declared: str,
               salt: str | None = None) -> dict:
    declared_text = canonical_ids([int(part) for part in declared.split(",") if part.strip()])
    salt = salt or new_salt()
    content_hash = sha256_hex(content)
    return {
        "author": author.lower(),
        "title": clean(title),
        "abstract": clean(abstract),
        "url": url,
        "content_hash": content_hash,
        "declared": declared_text,
        "salt": salt,
        "commitment": commitment(author, title, abstract, url, content_hash, declared_text, salt),
        "sketch_entries": len(sketch(title, abstract)),
    }


def reveal_arguments(seal: dict, work_id: int) -> list:
    """The positional arguments of ``reveal_work`` in ABI order."""
    return [work_id, seal["title"], seal["abstract"], seal["url"], seal["content_hash"],
            seal["declared"], seal["salt"]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    hashing = commands.add_parser("hash", help="print the 0x-prefixed SHA-256 of a file")
    hashing.add_argument("file")

    sealing = commands.add_parser("seal", help="build a commitment and save the private seal file")
    sealing.add_argument("--author", required=True, help="the address that will call seal_work")
    sealing.add_argument("--title", required=True)
    sealing.add_argument("--abstract-file", required=True, help="UTF-8 text, 80-1200 characters")
    sealing.add_argument("--content-file", required=True, help="the full text the validators may fetch")
    sealing.add_argument("--url", required=True, help="public HTTPS URL that serves exactly that file")
    sealing.add_argument("--declared", default="", help="comma separated ids of works you build on")
    sealing.add_argument("--out", default=None, help="seal file path (default .stemma-seal-<hash>.json)")

    revealing = commands.add_parser("reveal", help="print the reveal_work arguments from a seal file")
    revealing.add_argument("seal_file")
    revealing.add_argument("--work-id", type=int, required=True)

    args = parser.parse_args(argv)
    if args.command == "hash":
        print(sha256_hex(Path(args.file).read_bytes()))
        return 0
    if args.command == "seal":
        abstract = Path(args.abstract_file).read_text(encoding="utf-8")
        seal = build_seal(args.author, args.title, abstract, args.url,
                          Path(args.content_file).read_bytes(), args.declared)
        if not 80 <= len(seal["abstract"]) <= 1200:
            print(f"abstract must be 80-1200 characters after whitespace normalization "
                  f"(got {len(seal['abstract'])})", file=sys.stderr)
            return 1
        if seal["sketch_entries"] < 6:
            print("abstract has too few distinct terms (the contract needs at least 6)", file=sys.stderr)
            return 1
        out = Path(args.out or f".stemma-seal-{seal['commitment'][2:10]}.json")
        out.write_text(json.dumps(seal, indent=2), encoding="utf-8")
        print(f"commitment: {seal['commitment']}")
        print(f"seal file : {out}  (contains your salt: keep it private until you reveal)")
        print(f"next      : seal_work('{seal['commitment']}', <stake_wei>)")
        return 0
    seal = json.loads(Path(args.seal_file).read_text(encoding="utf-8"))
    print(json.dumps(reveal_arguments(seal, args.work_id), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
