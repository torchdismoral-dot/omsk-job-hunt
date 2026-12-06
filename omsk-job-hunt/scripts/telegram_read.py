#!/usr/bin/env python3
"""Read text from public Telegram channels and supergroups without posting."""

import argparse
import asyncio
import csv
import os
import re
import sys
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timezone
from pathlib import Path


HANDLE = r"[A-Za-z][A-Za-z0-9_]{0,31}"
CHAT_RE = re.compile(rf"@({HANDLE})")
POST_RE = re.compile(rf"https://t\.me/({HANDLE})/([1-9][0-9]{{0,9}})", re.IGNORECASE | re.ASCII)
PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIELDS = ("source", "link", "display_name", "time_utc", "mark", "text")


@dataclass(frozen=True)
class Source:
    handle: str
    post_id: int | None = None

    @property
    def label(self):
        if self.post_id is None:
            return f"@{self.handle}"
        return f"https://t.me/{self.handle}/{self.post_id}"


class SourceError(Exception):
    """The requested source cannot be read as public Telegram content."""


def chat_source(value):
    match = CHAT_RE.fullmatch(value)
    if not match:
        raise argparse.ArgumentTypeError("expected a public @handle")
    return Source(match[1].lower())


def comment_source(value):
    match = POST_RE.fullmatch(value)
    if not match or int(match[2]) > 2**31 - 1:
        raise argparse.ArgumentTypeError("expected a public post URL: https://t.me/handle/123")
    return Source(match[1].lower(), int(match[2]))


def normalize(text):
    return " ".join(text.casefold().replace("ё", "е").split())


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
    args = parser.parse_args(argv)
    if not args.sources:
        parser.error("provide at least one --chat or --comments source")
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


def public_handle(entity, types, *, group_only=False):
    if (not isinstance(entity, types.Channel) or entity.min
            or not (entity.megagroup or (entity.broadcast and not group_only))):
        return None
    usernames = [entity.username, *(u.username for u in entity.usernames or () if u.active)]
    return next((u.lower() for u in usernames if u and re.fullmatch(HANDLE, u)), None)


async def read_source(client, source, limit, phrases, types, get_full_channel):
    channel = await client.get_entity(f"@{source.handle}")
    handle = public_handle(channel, types)
    if handle is None:
        raise SourceError("not an accessible public channel or supergroup")

    expected_peer = channel.id
    options = {"limit": limit}
    if source.post_id is not None:
        if not channel.broadcast:
            raise SourceError("comments require a post in a public broadcast channel")
        full = await client(get_full_channel(channel))
        linked_id = full.full_chat.linked_chat_id
        if not any(chat.id == linked_id and public_handle(chat, types, group_only=True)
                   for chat in full.chats):
            raise SourceError("the post's linked discussion is not a public supergroup")
        expected_peer = linked_id
        options["reply_to"] = source.post_id

    async for message in client.iter_messages(channel, **options):
        text = message.message
        peer = message.peer_id
        if not text or not isinstance(peer, types.PeerChannel) or peer.channel_id != expected_peer:
            continue
        link = ""
        if message.id > 0:
            if source.post_id is None:
                link = f"https://t.me/{handle}/{message.id}"
            else:
                link = f"https://t.me/{handle}/{source.post_id}?comment={message.id}"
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


async def collect(args, path, api_id, api_hash, write_row):
    from telethon import TelegramClient, errors, functions, types

    client = TelegramClient(str(path), api_id, api_hash, flood_sleep_threshold=0, receive_updates=False)
    # Keep only auth/session state on disk, not Telethon's default entity cache (which can include phones).
    client.session.save_entities = False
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
