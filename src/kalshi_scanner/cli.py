from __future__ import annotations

import argparse
import json
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from kalshi_scanner.db import StateDB
from kalshi_scanner.evaluation import evaluate
from kalshi_scanner.ingest import KalshiAPIError, KalshiClient, market_rows
from kalshi_scanner.llm import NullProvider, review_with_retry
from kalshi_scanner.models import MarketContract, ScanResult
from kalshi_scanner.validators import validate_market


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="kalshi-scan", description="Read-only Kalshi contract-integrity scanner"
    )
    sub = p.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan", help="scan changed markets and write a human-review queue")
    scan.add_argument("--db", type=Path, default=Path("artifacts/kalshi.sqlite"))
    scan_input = scan.add_mutually_exclusive_group()
    scan_input.add_argument("--min-updated-ts", type=int, default=None)
    scan_input.add_argument("--fixture", type=Path)
    ev = sub.add_parser("evaluate", help="evaluate manually labeled JSON arrays")
    ev.add_argument("--labels", type=Path, required=True)
    sample = sub.add_parser(
        "evaluate-contracts", help="derive predictions by scanning labeled contracts"
    )
    sample.add_argument("--sample", type=Path, required=True)
    queue = sub.add_parser("queue", help="list local findings for human review")
    queue.add_argument("--db", type=Path, default=Path("artifacts/kalshi.sqlite"))
    queue.add_argument("--status", choices=("open", "reviewed", "resolved", "all"), default="open")
    queue.add_argument("--limit", type=int, default=100)
    review = sub.add_parser("review", help="record a local review decision")
    review.add_argument("--db", type=Path, default=Path("artifacts/kalshi.sqlite"))
    review.add_argument("--ticker", required=True)
    review.add_argument(
        "--outcome", choices=("candidate", "not_issue", "needs_review"), required=True
    )
    review.add_argument("--note", required=True)
    history = sub.add_parser("history", help="show local review decisions for a market")
    history.add_argument("--db", type=Path, default=Path("artifacts/kalshi.sqlite"))
    history.add_argument("--ticker", required=True)
    history.add_argument("--limit", type=int, default=100)
    return p


def scan(args: argparse.Namespace) -> int:
    markets: Iterable[MarketContract]
    if args.fixture:
        rows = market_rows(json.loads(args.fixture.read_text(encoding="utf-8-sig")))
        markets = (MarketContract.from_api(row) for row in rows)
    else:
        markets = KalshiClient().iter_markets(args.min_updated_ts)
    provider = NullProvider()
    flagged = 0
    changed_count = 0
    scanned_count = 0
    with closing(StateDB(args.db)) as db:
        for market in markets:
            if not market.ticker.strip():
                raise ValueError("Cannot save a market without a ticker")
            scanned_count += 1
            changed = db.changed(market)
            if not changed:
                db.mark_seen(market.ticker, datetime.now(timezone.utc).isoformat(), market)
                continue
            changed_count += 1
            issues = validate_market(market)
            llm = review_with_retry(provider, market)
            result = ScanResult(
                market.ticker,
                db.content_hash(market),
                issues,
                llm,
                changed,
                datetime.now(timezone.utc),
            )
            db.save(result, market)
            if any(not issue.passed for issue in issues):
                flagged += 1
            print(
                json.dumps(
                    {
                        "ticker": market.ticker,
                        "flagged": any(not issue.passed for issue in issues),
                        "issues": [issue.__dict__ for issue in issues],
                    },
                    default=str,
                )
            )
    print(
        json.dumps(
            {
                "contracts_scanned": scanned_count,
                "changed_scanned": changed_count,
                "deterministically_flagged": flagged,
            }
        )
    )
    return 0


def evaluate_labels(path: Path) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    result = evaluate(
        data["predicted"],
        data["actual"],
        data.get("reviewed_candidates"),
        data.get("baseline_candidates"),
    )
    print(json.dumps(result.__dict__, indent=2))
    return 0


def main() -> None:
    cli = parser()
    args = cli.parse_args()
    try:
        code = run_command(args)
    except (KalshiAPIError, ValueError, OSError, sqlite3.Error) as exc:
        cli.exit(1, f"{cli.prog}: {exc}\n")
    raise SystemExit(code)


def run_command(args: argparse.Namespace) -> int:
    if args.command == "scan":
        code = scan(args)
    elif args.command == "evaluate-contracts":
        code = evaluate_contracts(args.sample)
    elif args.command == "queue":
        with closing(StateDB(args.db)) as db:
            print(json.dumps({"items": db.list_queue(args.status.upper(), args.limit)}, indent=2))
        code = 0
    elif args.command == "review":
        with closing(StateDB(args.db)) as db:
            db.record_review(
                args.ticker, args.outcome, args.note, datetime.now(timezone.utc).isoformat()
            )
        print(json.dumps({"ticker": args.ticker, "outcome": args.outcome, "saved": True}))
        code = 0
    elif args.command == "history":
        with closing(StateDB(args.db)) as db:
            print(
                json.dumps(
                    {"ticker": args.ticker, "history": db.review_history(args.ticker, args.limit)},
                    indent=2,
                )
            )
        code = 0
    else:
        code = evaluate_labels(args.labels)
    return code


def evaluate_contracts(path: Path) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data["contracts"]
    predicted = [
        any(not item.passed for item in validate_market(MarketContract.from_api(row["contract"])))
        for row in rows
    ]
    actual = [row["has_issue"] for row in rows]
    result = evaluate(predicted, actual, sum(predicted), len(rows))
    print(
        json.dumps(
            {"sample_size": len(rows), "data_source": data["data_source"], **result.__dict__},
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    main()
