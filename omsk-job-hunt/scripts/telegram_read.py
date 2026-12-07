#!/usr/bin/env python3
"""Read text from public Telegram channels and supergroups without posting."""

import argparse
import asyncio
import csv
import json
import os
import re
import sys
import urllib.request
from contextlib import nullcontext
from datetime import timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Support both direct execution and python -m scripts.telegram_read from the checkout.
if str(PROJECT_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "src"))

from jobhunt.telegram_reader import (  # noqa: E402
    Source,
    SourceError,
    iter_source_messages,
    normalize,
    parse_chat_source,
    parse_comment_source,
)


FIELDS = ("source", "link", "display_name", "time_utc", "mark", "text")


def chat_source(value):
    try:
        return parse_chat_source(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def comment_source(value):
    try:
        return parse_comment_source(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def phrase_arg(value):
    if phrase := normalize(value):
        return phrase
    raise argparse.ArgumentTypeError("phrase cannot be blank")


def limit_arg(value):
    try:
        limit = int(value)
    except ValueError:
        limit = 0
    if not 1 <= limit <= 1000:
        raise argparse.ArgumentTypeError("limit must be an integer from 1 to 1000")
    return limit


def interval_arg(value):
    try:
        seconds = int(value)
    except ValueError:
        seconds = 0
    if not 20 <= seconds <= 3600:
        raise argparse.ArgumentTypeError("interval must be an integer from 20 to 3600 seconds")
    return seconds


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat", action="append", dest="sources", type=chat_source,
                        metavar="@HANDLE", help="read public history (repeatable)")
    parser.add_argument("--comments", action="append", dest="sources", type=comment_source,
                        metavar="POST_URL", help="read one public post's comment thread (repeatable)")
    parser.add_argument("--phrase", action="append", default=[], type=phrase_arg,
                        metavar="TEXT", help="mark matching messages HOT LEAD (repeatable)")
    parser.add_argument("--limit", type=limit_arg, default=100, metavar="N",
                        help="messages to scan per source (default: 100; max: 1000)")
    parser.add_argument("--csv", type=Path, metavar="PATH",
                        help="write to a new UTF-8 CSV file instead of the console")
    parser.add_argument("--watch", action="store_true",
                        help="keep polling the sources and send new HOT LEAD matches to the bot")
    parser.add_argument("--interval", type=interval_arg, default=60, metavar="SECONDS",
                        help="pause between polls in --watch mode (default: 60; min: 20)")
    args = parser.parse_args(argv)
    if not args.sources:
        parser.error("provide at least one --chat or --comments source")
    if args.watch:
        if not args.phrase:
            parser.error("--watch needs at least one --phrase")
        if args.csv:
            parser.error("--watch prints and sends matches; do not combine it with --csv")
    return args


def credentials():
    api_id = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not re.fullmatch(r"[0-9]{1,10}", api_id) or not 1 <= int(api_id) <= 2**31 - 1 or not api_hash:
        raise ValueError("Set TELEGRAM_API_ID to a positive API ID and set TELEGRAM_API_HASH.")
    return int(api_id), api_hash


def session_path():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_STATE_HOME")
    state_home = Path(base) if base else Path.home() / ".local" / "state"
    if not state_home.is_absolute():
        raise ValueError("LOCALAPPDATA or XDG_STATE_HOME must be an absolute path.")
    # Also handle projects kept inside a larger checkout.
    checkout = next((p for p in (PROJECT_ROOT, *PROJECT_ROOT.parents) if (p / ".git").exists()),
                    PROJECT_ROOT)
    path = state_home / "omwork" / "telegram-read" / "reader.session"
    if path.parent.resolve().is_relative_to(checkout) or path.resolve().is_relative_to(checkout):
        raise ValueError("The Telegram session directory must be outside the repository.")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    return path


async def read_source(client, source, limit, phrases, types, get_full_channel):
    async for message, link in iter_source_messages(client, source, limit, types, get_full_channel):
        text = getattr(message, "message", None)
        if not text:
            continue
        # Use the sender already attached to this public message; never fetch a profile.
        sender = message.sender
        name = (getattr(sender, "title", None) or " ".join(
            part for part in (getattr(sender, "first_name", None),
                              getattr(sender, "last_name", None)) if part
        ) or getattr(message, "post_author", None) or "")
        date = message.date
        if date is not None and date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        normalized = normalize(text)
        yield (source.label, link, name, date.astimezone(timezone.utc).isoformat() if date else "",
               "HOT LEAD" if any(phrase in normalized for phrase in phrases) else "", text)


def excel_safe(value):
    if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def console_safe(value, *, multiline=False):
    # Do not let untrusted messages inject escape sequences into a terminal.
    return "".join(c if c.isprintable() or (multiline and c in "\n\t") else ascii(c)[1:-1]
                   for c in value)


def print_row(row):
    source, link, name, time, mark, text = row
    print(f"{console_safe(link or source)}{'' if link else ' (no direct link)'}")
    print(" | ".join(console_safe(value) for value in (time or "unknown time", name, mark) if value))
    print(console_safe(text, multiline=True), end="\n\n")


ALERT_TEXT_LIMIT = 3500
SEEN_LIMIT = 5000


def new_client(path, api_id, api_hash):
    from telethon import TelegramClient

    client = TelegramClient(str(path), api_id, api_hash, flood_sleep_threshold=0, receive_updates=False)
    # Keep only auth/session state on disk, not Telethon's default entity cache (which can include phones).
    client.session.save_entities = False
    return client


def bot_notifier():
    token = os.environ.get("BOT_TOKEN", "").strip()
    chat_id = os.environ.get("ADMIN_ID", "").strip()
    if not token or not re.fullmatch(r"[0-9]{1,15}", chat_id):
        raise ValueError("Set BOT_TOKEN and ADMIN_ID to send matches to the bot.")

    def notify(row):
        body = json.dumps({"chat_id": int(chat_id), "text": alert_text(row),
                           "disable_web_page_preview": True}).encode("utf-8")
        request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=15) as response:
            if not json.load(response).get("ok"):
                raise OSError("Bot API rejected the message")

    return notify


def alert_text(row):
    source, link, name, time, _mark, text = row
    where = link or f"{source} (без прямой ссылки)"
    meta = " | ".join(value for value in (time, name) if value)
    return "\n".join(part for part in ("HOT LEAD", where, meta, text[:ALERT_TEXT_LIMIT]) if part)


def row_key(source, row):
    link, text = row[1], row[5]
    return link or f"{source}\n{text}"


async def watch(args, path, api_id, api_hash, notify, sleep=None):
    from telethon import errors, functions, types

    sleep = sleep or asyncio.sleep
    client = new_client(path, api_id, api_hash)
    seen = {}
    first_pass = True
    try:
        await client.start()
        while True:
            for source in args.sources:
                try:
                    async for row in read_source(client, source, args.limit, args.phrase, types,
                                                 functions.channels.GetFullChannelRequest):
                        key = row_key(source.label, row)
                        if key in seen:
                            continue
                        seen[key] = None
                        if row[4] and not first_pass:
                            try:
                                await asyncio.to_thread(notify, row)
                            except (OSError, ValueError) as exc:
                                print(f"Не удалось отправить совпадение боту ({type(exc).__name__}).",
                                      file=sys.stderr)
                except errors.FloodError:
                    raise
                except (SourceError, ValueError, errors.RPCError) as exc:
                    reason = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
                    print(f"{source.label}: cannot read source ({reason}).", file=sys.stderr)
            while len(seen) > SEEN_LIMIT:
                del seen[next(iter(seen))]
            first_pass = False
            await sleep(args.interval)
    except errors.FloodError as exc:
        seconds = getattr(exc, "seconds", None)
        retry = f"Wait {seconds} seconds before retrying." if seconds is not None else "Try again later."
        print(f"Telegram rate limit ({type(exc).__name__}): stopped. {retry}", file=sys.stderr)
        return 1
    except errors.RPCError as exc:
        print(f"Telegram request failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        await client.disconnect()


async def collect(args, path, api_id, api_hash, write_row):
    from telethon import errors, functions, types

    client = new_client(path, api_id, api_hash)
    failed = False
    try:
        await client.start()
        for source in args.sources:
            try:
                async for row in read_source(client, source, args.limit, args.phrase, types,
                                             functions.channels.GetFullChannelRequest):
                    write_row(row)
            except errors.FloodError:
                raise
            except (SourceError, ValueError, errors.RPCError) as exc:
                reason = str(exc) if isinstance(exc, SourceError) else type(exc).__name__
                print(f"{source.label}: cannot read source ({reason}).", file=sys.stderr)
                failed = True
    except errors.FloodError as exc:
        seconds = getattr(exc, "seconds", None)
        retry = f"Wait {seconds} seconds before retrying." if seconds is not None else "Try again later."
        print(f"Telegram rate limit ({type(exc).__name__}): stopped. {retry}", file=sys.stderr)
        return 1
    except errors.RPCError as exc:
        print(f"Telegram request failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    finally:
        await client.disconnect()
    return int(failed)


def main(argv=None):
    args = parse_args(argv)
    try:
        api_id, api_hash = credentials()
        try:
            import telethon  # noqa: F401  -- optional dependency, not needed for --help
        except ImportError:
            print("Install the Telegram CLI dependency: python -m pip install -r requirements-telegram.txt",
                  file=sys.stderr)
            return 1
        path = session_path()
        if args.watch:
            return asyncio.run(watch(args, path, api_id, api_hash, bot_notifier()))
        with (args.csv.open("x", encoding="utf-8-sig", newline="") if args.csv else nullcontext()) as file:
            if file is None:
                write_row = print_row
            else:
                writer = csv.writer(file)
                writer.writerow(FIELDS)

                def write_row(row):
                    writer.writerow(excel_safe(value) for value in row)

            return asyncio.run(collect(args, path, api_id, api_hash, write_row))
    except (OSError, ValueError) as exc:
        print(f"Telegram reader: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Telegram reader interrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
