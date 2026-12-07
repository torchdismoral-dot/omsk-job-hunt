"""Read public Telegram sources through a caller-supplied, authorized client."""

import re
from dataclasses import dataclass, field


HANDLE = r"[A-Za-z][A-Za-z0-9_]{0,31}"
CHAT_RE = re.compile(rf"@({HANDLE})")
POST_RE = re.compile(rf"https://t\.me/({HANDLE})/([1-9][0-9]{{0,9}})", re.IGNORECASE | re.ASCII)
MAX_MESSAGE_ID = 2**31 - 1


@dataclass(frozen=True)
class Source:
    handle: str
    post_id: int | None = None

    @property
    def label(self) -> str:
        if self.post_id is None:
            return f"@{self.handle}"
        return f"https://t.me/{self.handle}/{self.post_id}"


class SourceError(ValueError):
    """The requested source cannot be read as public Telegram content."""


def parse_chat_source(value: str) -> Source:
    match = CHAT_RE.fullmatch(value)
    if not match:
        raise ValueError("expected a public @handle")
    return Source(match[1].lower())


def parse_comment_source(value: str) -> Source:
    match = POST_RE.fullmatch(value)
    if not match or int(match[2]) > MAX_MESSAGE_ID:
        raise ValueError("expected a public post URL: https://t.me/handle/123")
    return Source(match[1].lower(), int(match[2]))


def parse_monitor_source(value: str) -> Source:
    """Parse a public @handle or a public post URL (for comments)."""
    if not isinstance(value, str):
        raise ValueError("expected a public @handle or post URL")
    value = value.strip()
    return parse_chat_source(value) if value.startswith("@") else parse_comment_source(value)


def normalize(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _public_handles(entity, types, *, group_only=False):
    if (not isinstance(entity, types.Channel) or entity.min
            or not (entity.megagroup or (entity.broadcast and not group_only))):
        return
    for username in (entity.username, *(u.username for u in entity.usernames or () if u.active)):
        if username and re.fullmatch(HANDLE, username):
            yield username.lower()


def public_handle(entity, types, *, group_only=False):
    return next(_public_handles(entity, types, group_only=group_only), None)


async def _resolve_channel(client, source, types, get_full_channel):
    channel = await client.get_entity(f"@{source.handle}")
    handles = list(_public_handles(channel, types))
    if source.handle not in handles:
        raise SourceError("not an accessible public channel or supergroup")
    handle = handles[0]
    linked = None
    if source.post_id is not None:
        if not channel.broadcast or channel.megagroup:
            raise SourceError("comments require a post in a public broadcast channel")
        full = await client(get_full_channel(channel))
        linked_id = full.full_chat.linked_chat_id
        linked = next((chat for chat in full.chats
                       if chat.id == linked_id and public_handle(chat, types, group_only=True)), None)
        if linked is None:
            raise SourceError("the post's linked discussion is not a public supergroup")
    return channel, handle, linked


def _from_peer(message, peer_id, types):
    peer = getattr(message, "peer_id", None)
    return isinstance(peer, types.PeerChannel) and peer.channel_id == peer_id


def _message_link(handle, post_id, message_id):
    if message_id <= 0:
        return ""
    if post_id is None:
        return f"https://t.me/{handle}/{message_id}"
    return f"https://t.me/{handle}/{post_id}?comment={message_id}"


async def iter_source_messages(client, source, limit, types, get_full_channel):
    """Stream the CLI's read-only history or broadcast-side replies."""
    channel, handle, linked = await _resolve_channel(client, source, types, get_full_channel)
    options = {"reply_to": source.post_id} if linked is not None else {}
    # Here Telegram resolves the post's thread as part of the GetReplies call.
    async for message in client.iter_messages(channel, limit=limit, **options):
        if _from_peer(message, (linked or channel).id, types):
            yield message, _message_link(handle, source.post_id, message.id)


@dataclass(frozen=True)
class _Target:
    peer_id: int
    source: Source
    _entity: object = field(repr=False)
    _thread_id: int | None = None


@dataclass(frozen=True)
class _Entry:
    id: int
    link: str
    text: str


class MonitorReader:
    """Read and discover public sources; the caller owns the client lifecycle."""

    def __init__(self, client):
        self._client = client

    async def resolve(self, source: Source) -> _Target:
        """Return a target with its raw channel ID (discussion group ID for comments)."""
        from telethon import functions, types

        # Revalidate even manually constructed Source instances before resolving them.
        source = parse_monitor_source(source.label)
        channel, _, linked = await _resolve_channel(
            self._client, source, types, functions.channels.GetFullChannelRequest)
        if linked is None:
            return _Target(channel.id, source, channel)

        discussion = await self._client(functions.messages.GetDiscussionMessageRequest(
            peer=channel, msg_id=source.post_id))
        # As in Telethon's _get_comment_data, the oldest returned message
        # is the automatic forward anchoring the thread.
        root = min(discussion.messages, key=lambda message: message.id, default=None)
        if (root is None or root.id <= 0 or isinstance(root, types.MessageEmpty)
                or not _from_peer(root, linked.id, types)):
            raise SourceError("the post does not have a thread in its public linked discussion")
        return _Target(linked.id, source, linked, root.id)

    async def messages(self, target: _Target, *, limit: int, after: int | None = None) -> list[_Entry]:
        """Read newest first, or oldest first and strictly after the cursor."""
        from telethon import types

        floor = max(after or 0, target._thread_id or 0)
        if limit <= 0 or floor >= MAX_MESSAGE_ID:
            return []
        options = {}
        if target._thread_id is not None:
            # GetReplies offsets are in the discussion's ID space, not the
            # broadcast channel's. Pin the request to the resolved group/root.
            options["reply_to"] = target._thread_id
        if after is not None:
            # Telethon 1.46 translates reverse/min_id to offset_id=min_id+1
            # and a negative add_offset (including for GetRepliesRequest).
            options.update(reverse=True, min_id=floor)
            limit = min(limit, MAX_MESSAGE_ID - floor)

        entries = []
        async for message in self._client.iter_messages(target._entity, limit=limit, **options):
            if _from_peer(message, target.peer_id, types) and message.id > floor:
                entries.append(_Entry(
                    message.id, _message_link(target.source.handle, target.source.post_id, message.id),
                    getattr(message, "message", None) or ""))
        return entries

    async def search(self, query: str, limit: int) -> list[tuple[str, str]]:
        """Return public supergroups as (title, username without @)."""
        from telethon import functions, types

        if limit <= 0 or not (query := query.strip()):
            return []
        found = await self._client(functions.contacts.SearchRequest(q=query, limit=limit))
        groups = {chat.id: (chat.title, handle) for chat in found.chats
                  if (handle := public_handle(chat, types, group_only=True))}
        results = []
        for peer in (*found.results, *found.my_results):
            if isinstance(peer, types.PeerChannel) and (result := groups.pop(peer.channel_id, None)):
                results.append(result)
                if len(results) == limit:
                    break
        return results
