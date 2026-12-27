"""A stand-in Braintrust logger that records spans and span updates in memory."""


class FakeSpan:
    def __init__(self, name, metadata, children):
        self.name, self.metadata, self.children = name, dict(metadata or {}), children
        self.logs: list[dict] = []
        self.ended = False

    def start_span(self, name, metadata=None, **kw):
        span = FakeSpan(name, metadata, self.children)
        self.children.append(span)
        return span

    def log(self, **event):
        self.logs.append(event)
        self.metadata.update(event.get("metadata") or {})

    def end(self):
        self.ended = True


class FakeLogger:
    def __init__(self):
        self.spans: list[FakeSpan] = []
        self.updates: list[dict] = []

    def start_span(self, name, metadata=None, **kw):
        span = FakeSpan(name, metadata, self.spans)
        self.spans.append(span)
        return span

    def update_span(self, id, **event):
        self.updates.append({"id": id, **event})
