import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from jobhunt.telegram_reader import MonitorReader, SourceError, normalize, parse_monitor_source


def test_parse_monitor_source_and_shared_normalize():
    chat = parse_monitor_source(" @JoBs ")
    assert (chat.label, chat.handle, chat.post_id) == ("@jobs", "jobs", None)
    thread = parse_monitor_source("HTTPS://T.ME/JoBs/123")
    assert (thread.label, thread.handle, thread.post_id) == ("https://t.me/jobs/123", "jobs", 123)
    assert normalize(" Смены\tДНЁМ ") == "смены днем"
    for value in ("jobs", "-100123", "https://t.me/+invite", "https://t.me/c/12/3",
                  "https://t.me/jobs/123?comment=4", "https://t.me/jobs/2147483648"):
        with pytest.raises(ValueError):
            parse_monitor_source(value)


@pytest.fixture
def offline():
    pytest.importorskip("telethon")
    from telethon import TelegramClient, functions, types, utils

    def channel(id, username, *, group=True):
        return types.Channel(id=id, title=f"Chat {id}", date=None, photo=types.ChatPhotoEmpty(),
                             access_hash=1000 + id, username=username,
                             megagroup=group, broadcast=not group)

    channel_post = channel(11, "jobs", group=False)
    linked = channel(22, "talk")
    other_group = channel(33, "other")
    private_group = channel(44, None)
    root_id = 700
    post_id = 123
    date = datetime(2026, 12, 1, tzinfo=timezone.utc)

    def message(id, text, peer_id=linked.id):
        peer = types.PeerChannel(peer_id)
        if id == 707 and peer_id == linked.id:
            return types.MessageService(id, peer, date=date, action=types.MessageActionPinMessage())
        return types.Message(id, peer, date=date, message=text)

    class Client:
        # Exercise Telethon's real RequestIter and GetReplies offsets, but never
        # instantiate a TelegramClient or send network requests.
        iter_messages = TelegramClient.iter_messages
        _mb_entity_cache = {}
        _self_id = 1

        def __init__(self):
            self.root_peer = linked.id
            self.linked_id = linked.id
            self.calls = []
            self.entities = {"@jobs": channel_post, "@talk": linked, "@private": private_group}
            self.ids = [707, 713, 721, *range(730, 925, 2)]

        async def get_entity(self, handle):
            return self.entities[handle]

        async def get_input_entity(self, entity):
            return utils.get_input_peer(entity)

        async def __call__(self, request):
            if isinstance(request, functions.channels.GetFullChannelRequest):
                assert request.channel.id == channel_post.id
                return SimpleNamespace(full_chat=SimpleNamespace(linked_chat_id=self.linked_id),
                                       chats=[linked, other_group, private_group])
            if isinstance(request, functions.messages.GetDiscussionMessageRequest):
                assert request.peer.id == channel_post.id and request.msg_id == post_id
                return types.messages.DiscussionMessage(
                    messages=[] if self.root_peer is None else [message(707, ""),
                                                               message(root_id, "root", self.root_peer)],
                    unread_count=0, chats=[linked, other_group, private_group], users=[])
            if isinstance(request, functions.contacts.SearchRequest):
                assert request.q == "work" and request.limit == 6
                return types.contacts.Found(
                    my_results=[types.PeerChannel(other_group.id), types.PeerChannel(linked.id)],
                    results=[types.PeerUser(linked.id), types.PeerChannel(channel_post.id),
                             types.PeerChannel(private_group.id), types.PeerChannel(linked.id)],
                    chats=[channel_post, private_group, other_group, linked, channel(55, "unlisted")],
                    users=[])

            if isinstance(request, functions.messages.GetHistoryRequest):
                assert request.peer.channel_id == channel_post.id and request.offset_id == 0
                return types.messages.Messages(
                    chats=[channel_post], users=[],
                    messages=[message(50, "outside the requested peer", other_group.id),
                              message(49, "public post", channel_post.id)])

            assert isinstance(request, functions.messages.GetRepliesRequest)
            assert request.peer.channel_id == linked.id and request.msg_id == root_id
            assert request.min_id == request.max_id == 0  # Telethon emulates them locally.
            self.calls.append((request.offset_id, request.add_offset, request.limit))
            ids = self.ids[::-1]
            index = next((i for i, id in enumerate(ids) if id < request.offset_id), len(ids))
            start = max(index + request.add_offset, 0) if request.offset_id else 0
            return types.messages.ChannelMessages(
                pts=0, count=len(ids), topics=[], chats=[linked], users=[],
                messages=[message(id, "" if id == 713 else "reply")
                          for id in ids[start:start + request.limit]])

    return Client()


def test_thread_reads_continue_in_discussion_id_space(offline):
    async def run():
        reader = MonitorReader(offline)
        target = await reader.resolve(parse_monitor_source("https://t.me/jobs/123"))
        assert target.peer_id == 22
        latest = await reader.messages(target, limit=2)
        assert [entry.id for entry in latest] == offline.ids[-2:][::-1]
        entries = await reader.messages(target, after=0, limit=101)
        assert [entry.id for entry in entries] == offline.ids[:101]
        assert (entries[0].link, entries[0].text, entries[1].text) == (
            "https://t.me/jobs/123?comment=707", "", "")
        assert offline.calls == [(0, 0, 2), (701, -100, 100), (offline.ids[99] + 1, -1, 1)]
        entries = await reader.messages(target, after=708, limit=2)
        assert [entry.id for entry in entries] == [713, 721]
        assert await reader.messages(target, after=entries[-1].id + 1000, limit=2) == []

    asyncio.run(run())


def test_resolution_checks_publicity_and_exact_post_discussion(offline):
    async def run():
        reader = MonitorReader(offline)
        resolve = reader.resolve
        assert (await resolve(parse_monitor_source("@talk"))).peer_id == 22
        for value in ("@private", "https://t.me/talk/123"):
            with pytest.raises(SourceError):
                await resolve(parse_monitor_source(value))
        thread = parse_monitor_source("https://t.me/jobs/123")
        for root_peer in (None, 33):
            offline.root_peer = root_peer
            with pytest.raises(SourceError, match="does not have a thread"):
                await resolve(thread)
        offline.root_peer = offline.linked_id = 44
        with pytest.raises(SourceError, match="not a public supergroup"):
            await resolve(thread)

    asyncio.run(run())


def test_search_filters_to_public_supergroups(offline):
    reader = MonitorReader(offline)
    assert asyncio.run(reader.search(" work ", 6)) == [("Chat 22", "talk"), ("Chat 33", "other")]
    assert asyncio.run(reader.search(" ", 6)) == []
