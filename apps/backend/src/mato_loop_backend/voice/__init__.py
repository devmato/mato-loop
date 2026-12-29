"""Owner-bound Realtime conversations and independent agent work."""

import json
from uuid import UUID


class Reply(str):
    """A delivery with its receipts. Facts require model wording before playback."""

    options = ()  # Host-only preference bindings; never serialize them as tool facts.

    def __new__(cls, text: str, origin: str = 'conversation', message_id: UUID | None = None, *,
                summarize=False, progress=None, exact=False, sources=(), facts=None):
        reply = super().__new__(cls, text)
        reply.origin, reply.message_id = origin, message_id
        reply.summarize, reply.progress, reply.exact = summarize, progress, exact
        reply.sources, reply.facts = sources, facts
        return reply


def outcome(event, *, trusted=False, exact=False, **data):
    facts = {'event': event, **data}
    reply = Reply(json.dumps(facts, ensure_ascii=False), 'navigation', facts=facts, exact=exact)
    reply.trusted = trusted
    return reply
