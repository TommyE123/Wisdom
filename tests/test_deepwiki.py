import logging
import time

import httpx
import pytest

from wisdom.deepwiki import MAX_ANSWER, MAX_FAILURES, MAX_REPLY, TOOL, DeepWiki, DeepWikiError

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
    offered = client.tool()
    assert offered
    tool = offered["function"]
    assert (tool["name"], tool["parameters"]) == (TOOL, SCHEMA)
    assert client.ask(QUESTION, soon()) == ANSWER
    assert server.questions == [QUESTION]
    headers, _ = server.requests[-1]
    assert headers.get("Mcp-Session-Id") == ("s1" if events else None)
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
    assert DeepWiki().tool() is None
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


def test_a_stalled_lookup_ends_long_before_the_reviewer_does(wiki, monkeypatch):
    wiki(tools_call="stall")
    monkeypatch.setattr("wisdom.deepwiki.TIMEOUT_S", 0.2)
    started = time.monotonic()
    with pytest.raises(DeepWikiError, match="ReadTimeout"):
        DeepWiki().ask(QUESTION, started + 1000)
    assert time.monotonic() - started < 5


def test_an_unreachable_service_is_an_error_the_model_can_read():
    def refuse(_):
        raise httpx.ConnectError("secret detail")

    client = DeepWiki(httpx.Client(transport=httpx.MockTransport(refuse)))
    with pytest.raises(DeepWikiError, match=r"can't be reached \(ConnectError\)$"):
        client.ask(QUESTION, soon())


def test_questions_are_short_and_never_logged(wiki, caplog):
    caplog.set_level(logging.DEBUG, "wisdom")
    server = wiki()
    client = DeepWiki()
    for question, message in (("x" * 1000, "too long"), ("\ud800", "can't be sent")):
        with pytest.raises(DeepWikiError, match=message):
            client.ask(QUESTION | {"question": question}, soon())
    client.ask(QUESTION, soon())
    assert len(server.questions) == 1
    assert "exit status" not in caplog.text
    assert "Mutmut" not in caplog.text


def test_a_long_answer_is_cut(wiki):
    wiki(tools_call={"content": [{"type": "text", "text": "x" * (MAX_ANSWER + 1)}]})
    answer = DeepWiki().ask(QUESTION, soon())
    assert answer == "x" * MAX_ANSWER + "\n[truncated: ask something narrower]"


def test_repeated_failures_end_the_lookups(wiki):
    server = wiki(tools_call=500)
    client = DeepWiki()
    for _ in range(MAX_FAILURES):
        with pytest.raises(DeepWikiError, match="HTTP 500"):
            client.ask(QUESTION, soon())
    with pytest.raises(DeepWikiError, match="isn't answering"):
        client.ask(QUESTION, soon())
    assert len(server.questions) == MAX_FAILURES


def test_whether_it_can_be_used_is_asked_once(wiki):
    server = wiki()
    client = DeepWiki()
    assert client.tool() is client.tool()
    assert [b["method"] for _, b in server.requests].count("tools/list") == 1
