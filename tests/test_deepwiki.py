import logging
import time

import httpx
import pytest

from wisdom.deepwiki import MAX_LOOKUPS, MAX_REPLY, TOOL, DeepWiki, DeepWikiError

from .fake_wiki import ANSWER, SCHEMA, FakeWiki

QUESTION = {"repoName": "boxed/mutmut", "question": "What is its exit status when tests fail?"}


def soon():
    return time.monotonic() + 10


@pytest.fixture
def wiki(monkeypatch):
    """Starts a fake DeepWiki and points the client at it."""
    servers = []

    def start(**kw):
        server = FakeWiki(**kw).__enter__()
        servers.append(server)
        monkeypatch.setattr("wisdom.deepwiki.URL", server.url)
        return server

    yield start
    for server in servers:
        server.__exit__()


@pytest.mark.parametrize("events", [False, True])
def test_a_question_is_answered(wiki, events):
    server = wiki(events=events)
    client = DeepWiki()
    offered = client.tool(soon())
    assert offered
    tool = offered["function"]
    assert (tool["name"], tool["parameters"]) == (TOOL, SCHEMA)
    assert client.ask(QUESTION, soon()) == ANSWER
    assert server.questions == [QUESTION]
    headers, _ = server.requests[-1]
    assert headers["Mcp-Session-Id"] == "s1"
    assert headers["MCP-Protocol-Version"] == "2025-06-18"
    assert not any("authorization" in h.lower() for h in headers)


@pytest.mark.parametrize(
    "listed",
    [
        503,
        {},
        {"tools": []},
        {"tools": [{"name": TOOL}]},
        {"tools": [{"name": TOOL, "inputSchema": {"properties": "none"}}]},
        {"tools": [{"name": TOOL, "inputSchema": {"properties": {"a": {"title": "x" * 5000}}}}]},
    ],
)
def test_an_unusable_tool_is_not_offered(wiki, caplog, listed):
    wiki(tools_list=listed)
    assert DeepWiki().tool(soon()) is None
    assert "DeepWiki can't be used" in caplog.text


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (500, "HTTP 500"),
        ({"content": [{"type": "text", "text": "no such repository"}], "isError": True}, "no such"),
        ({"content": None}, "expected form"),
        ([], "no usable answer"),
        ({"content": [{"type": "text", "text": "x" * MAX_REPLY}]}, "too long"),
    ],
)
def test_a_failed_lookup_says_why(wiki, answer, message):
    wiki(tools_call=answer)
    with pytest.raises(DeepWikiError, match=message):
        DeepWiki().ask(QUESTION, soon())


def test_a_slow_answer_is_cut_off():
    def trickle():
        while True:
            time.sleep(0.01)
            yield b" "

    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=trickle()))
    started = time.monotonic()
    with pytest.raises(DeepWikiError, match="too slow"):
        DeepWiki(httpx.Client(transport=transport)).ask(QUESTION, started + 0.1)
    assert time.monotonic() - started < 2


def test_an_unreachable_service_is_an_error_the_model_can_read():
    def refuse(_):
        raise httpx.ConnectError("secret detail")

    client = DeepWiki(httpx.Client(transport=httpx.MockTransport(refuse)))
    with pytest.raises(DeepWikiError, match=r"can't be reached \(ConnectError\)$"):
        client.ask(QUESTION, soon())


def test_questions_are_short_few_and_never_logged(wiki, caplog):
    caplog.set_level(logging.DEBUG, "wisdom")
    server = wiki()
    client = DeepWiki()
    with pytest.raises(DeepWikiError, match="too long"):
        client.ask(QUESTION | {"question": "x" * 1000}, soon())
    for _ in range(MAX_LOOKUPS):
        client.ask(QUESTION, soon())
    with pytest.raises(DeepWikiError, match="no lookups left"):
        client.ask(QUESTION, soon())
    assert len(server.questions) == MAX_LOOKUPS
    assert "exit status" not in caplog.text
    assert "Mutmut" not in caplog.text
