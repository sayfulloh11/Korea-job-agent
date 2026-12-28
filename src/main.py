"""CLI entry point for Korea Job Agent.

Orchestrates: collect -> deduplicate (seen store) -> agent classify/summarize
-> rank/cap -> format & publish Telegram digest -> persist seen IDs.

Usage examples:
    python -m src.main --dry-run --provider rule --limit 5
    python -m src.main --dry-run --lang en
    python -m src.main                      # real run (needs env secrets)
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TextIO

from .agent import AgentStats, LLMClient, run_agent
from .collectors import BaseCollector, CollectorReport, build_collectors
from .config import (
    Config,
    VALID_CATEGORIES,
    VALID_LANGS,
    VALID_PROVIDERS,
    load_env_file,
    normalize_lang,
    normalize_provider,
)
from .models import JobPosting
from .storage import SeenStore
from .telegram_publisher import (
    DigestMessage,
    PublishError,
    PublishResult,
    TelegramPublisher,
    format_digest,
    telegram_length,
)

logger = logging.getLogger("korea_job_agent")

KST = timezone(timedelta(hours=9))


def today_kst() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d")


@dataclass
class RunResult:
    digest_date: str
    lang: str
    provider: str
    reports: list[CollectorReport] = field(default_factory=list)
    collected: int = 0
    seen_skipped: int = 0
    evaluated: int = 0
    agent_stats: AgentStats = field(default_factory=AgentStats)
    selected: dict[str, list[JobPosting]] = field(default_factory=dict)
    messages: list[DigestMessage] = field(default_factory=list)
    publish: PublishResult | None = None
    seen_persisted: bool = False
    preview_path: str = ""
    published: bool = False
    exit_code: int = 0
    note: str = ""


def _print_collector_summary(reports: list[CollectorReport], out: TextIO) -> None:
    print("\n📡 Collectors", file=out)
    if not reports:
        print("  (none enabled)", file=out)
        return
    for rep in reports:
        if rep.ok:
            status = "ok  "
            detail = f"{rep.count} postings"
            if rep.note:
                detail += f" — {rep.note}"
        else:
            status = "fail"
            detail = rep.error
        print(f"  {rep.name:<14} {status}  {detail}  ({rep.elapsed_ms} ms)", file=out)


def run_pipeline(
    config: Config,
    *,
    collectors: list[BaseCollector] | None = None,
    digest_date: str | None = None,
    store: SeenStore | None = None,
    llm_client: LLMClient | None = None,
    publisher: TelegramPublisher | None = None,
    ignore_seen: bool = False,
    persist_seen: bool | None = None,
    out: TextIO | None = None,
) -> RunResult:
    """Run the full pipeline once and return a :class:`RunResult`."""
    out = out if out is not None else sys.stdout
    digest_date = digest_date or today_kst()
    lang = config.lang
    provider = config.resolved_provider

    result = RunResult(digest_date=digest_date, lang=lang, provider=provider)

    # ------------------------------------------------------------------ 1. Collect
    active_collectors = collectors if collectors is not None else build_collectors(config)
    all_jobs: list[JobPosting] = []
    for collector in active_collectors:
        jobs, report = collector.run(config.collect_limit, config)
        result.reports.append(report)
        all_jobs.extend(jobs)
        logger.info(
            "collector %-14s ok=%s count=%d%s",
            report.name,
            report.ok,
            report.count,
            f" error={report.error}" if report.error else "",
        )
    result.collected = len(all_jobs)

    if not all_jobs and active_collectors and all(not r.ok for r in result.reports):
        result.exit_code = 1
        result.note = "All collectors failed — nothing to publish."
        logger.error(result.note)
        return result

    # ------------------------------------------------------- 2. Seen-store dedupe
    own_store = store is None
    if store is None:
        store = SeenStore(
            seen_ids_path=config.seen_ids_path,
            db_path=config.db_path,
            limit=config.seen_limit,
        )
    try:
        if ignore_seen:
            fresh_jobs = list(all_jobs)
            seen_skipped = 0
        else:
            fresh_jobs, seen_skipped = store.filter_new(all_jobs)
        result.seen_skipped = seen_skipped
        result.evaluated = len(fresh_jobs)
        logger.info(
            "collected=%d  already_seen=%d  to_evaluate=%d", len(all_jobs), seen_skipped, len(fresh_jobs)
        )

        # ------------------------------------------- 3. Agent classify / enrich / rank
        selected, agent_stats = run_agent(fresh_jobs, config, llm_client=llm_client)
        result.agent_stats = agent_stats
        result.selected = selected
        logger.info(
            "agent provider=%s kept=%d skipped=%d duplicates=%d per_category=%s",
            agent_stats.llm_provider,
            agent_stats.kept,
            agent_stats.skipped,
            agent_stats.duplicates,
            agent_stats.per_category,
        )

        has_jobs = any(selected.values())
        messages = format_digest(selected, lang, digest_date, max_len=config.max_message_len)
        result.messages = messages

        # --------------------------------------------------------- 4. Publish
        pub = publisher if publisher is not None else TelegramPublisher(config)
        pub_result: PublishResult | None = None
        if config.dry_run:
            pub_result = pub.publish(messages, digest_date)
            result.publish = pub_result
            result.preview_path = pub_result.preview_path
            result.published = False
        elif not has_jobs:
            result.note = "No new matching postings to publish today."
            logger.info(result.note)
        else:
            try:
                pub_result = pub.publish(messages, digest_date)
            except PublishError as exc:
                result.exit_code = 1
                result.note = f"Publish failed: {exc}"
                logger.error(result.note)
                return result
            result.publish = pub_result
            result.published = pub_result.sent > 0 and pub_result.failed == 0
            if pub_result.failed:
                result.exit_code = 1
                result.note = f"{pub_result.failed}/{pub_result.total} Telegram message(s) failed."

        # ------------------------------------------------- 5. Persist seen IDs
        persist = (not config.dry_run) if persist_seen is None else bool(persist_seen)
        if persist:
            if config.dry_run:
                delivered_categories = set(selected.keys())
            elif pub_result is not None:
                delivered_categories = pub_result.sent_categories - pub_result.failed_categories
            else:
                delivered_categories = set()
            published_jobs = [
                job
                for cat in delivered_categories
                for job in selected.get(cat, [])
            ]
            # Rejected postings (Skip / below threshold) are also marked seen so
            # we do not re-evaluate them every day.  Valid jobs dropped only
            # because of daily caps are intentionally NOT marked (they get a
            # chance tomorrow).
            rejected_jobs = [
                p
                for p in fresh_jobs
                if not (p.category in VALID_CATEGORIES and p.score >= config.min_score)
            ]
            # Cross-source duplicates of published jobs are marked seen too, so the
            # same posting from another board does not come back tomorrow.
            published_uid = {p.uid() for p in published_jobs}
            published_content = {p.content_key() for p in published_jobs}
            published_urls = {p.url_key() for p in published_jobs if p.url_key()}
            duplicate_jobs = [
                p
                for p in fresh_jobs
                if p.uid() not in published_uid
                and (
                    p.content_key() in published_content
                    or (p.url_key() and p.url_key() in published_urls)
                )
            ]
            to_mark = published_jobs + rejected_jobs + duplicate_jobs
            added = store.add_many(to_mark)
            store.record_jobs(published_jobs)
            store.save_ids()
            result.seen_persisted = True
            logger.info(
                "seen store updated: +%d ids (total %d) at %s",
                added,
                store.count,
                config.seen_ids_path,
            )
        else:
            logger.info("dry-run: seen IDs NOT persisted (use --mark-seen to persist)")
    finally:
        if own_store:
            store.close()

    return result


def _print_dry_run_output(result: RunResult, out: TextIO) -> None:
    print("\n🧪 DRY RUN — sample Telegram digest (HTML, parse_mode=HTML)\n", file=out)
    _print_collector_summary(result.reports, out)
    print(
        f"\n🧠 Agent: provider={result.provider} "
        f"kept={result.agent_stats.kept} skipped={result.agent_stats.skipped} "
        f"dupes={result.agent_stats.duplicates} per_category={result.agent_stats.per_category}",
        file=out,
    )
    for i, message in enumerate(result.messages, start=1):
        print(
            f"\n========== TELEGRAM MESSAGE {i}/{len(result.messages)} "
            f"· category={message.category} · {telegram_length(message.text)} chars ==========",
            file=out,
        )
        print(message.text, file=out)
    if result.preview_path:
        print(f"\n📝 Preview saved to: {result.preview_path}", file=out)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.main",
        description="Korea-wide daily Business / IT / English Teaching job research agent",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print messages + save preview, do not call Telegram")
    parser.add_argument("--limit", type=int, default=None, help="Max postings to publish this run (overrides MAX_POSTS_PER_DAY)")
    parser.add_argument("--lang", choices=VALID_LANGS, default=None, help="Post language: uz_mix (default), uz, en, ko")
    parser.add_argument("--provider", choices=VALID_PROVIDERS, default=None, help="LLM provider: auto (default), gemini, groq, rule")
    parser.add_argument("--collect-limit", type=int, default=None, help="Per-collector fetch cap (default COLLECT_LIMIT=30)")
    parser.add_argument("--max-per-category", type=int, default=None, help="Max postings per category (default MAX_PER_CATEGORY=6)")
    parser.add_argument("--collectors", default=None, help=f"Comma-separated subset of collectors to run")
    parser.add_argument("--date", default=None, help="Digest date YYYY-MM-DD (default: today in KST)")
    parser.add_argument("--ignore-seen", action="store_true", help="Ignore data/seen_ids.json (re-evaluate everything)")
    parser.add_argument("--mark-seen", action="store_true", help="Persist seen IDs even in --dry-run mode")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # Slightly quieter logs for HTTP libraries.
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    load_env_file(".env")

    overrides: dict = {}
    if args.dry_run:
        overrides["dry_run"] = True
    if args.limit is not None:
        overrides["max_posts_per_day"] = max(0, args.limit)
    if args.lang is not None:
        overrides["post_lang"] = normalize_lang(args.lang)
    if args.provider is not None:
        overrides["llm_provider"] = normalize_provider(args.provider)
    if args.collect_limit is not None:
        overrides["collect_limit"] = max(1, args.collect_limit)
    if args.max_per_category is not None:
        overrides["max_per_category"] = max(0, args.max_per_category)

    config = Config.from_env().with_overrides(**overrides)
    collectors = None
    if args.collectors:
        names = [n.strip().lower() for n in args.collectors.split(",") if n.strip()]
        collectors = build_collectors(config, only=names)

    persist_seen = True if args.mark_seen else None
    result = run_pipeline(
        config,
        collectors=collectors,
        digest_date=args.date,
        ignore_seen=args.ignore_seen,
        persist_seen=persist_seen,
    )

    if config.dry_run:
        _print_dry_run_output(result, sys.stdout)
        if result.note:
            print(f"\nℹ️ {result.note}", file=sys.stdout)
    else:
        if result.publish is not None:
            print(
                f"✅ Published {result.publish.sent}/{result.publish.total} message(s); "
                f"seen persisted={result.seen_persisted}"
            )
        elif result.note:
            print(f"ℹ️ {result.note}")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
