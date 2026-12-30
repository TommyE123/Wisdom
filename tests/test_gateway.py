import json
import logging
import threading
import time

import httpx
import pytest

from tests.fake_wiki import ANSWER, SCHEMA, FakeWiki
from wisdom.config import Config, ConfigError, parse_config
from wisdom.deepwiki import MAX_LOOKUPS
from wisdom.gateway import REQUEST_TIMEOUT_S, Gateway, Price, parse_price

from .conftest import CONFIG, KEY

ENV = {"FAKE_API_KEY": KEY}
PROMPT = {
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 100,
    "model": "attacker/choice",
}


def reply(cost=None, tokens=(1000, 100)):
    usage = {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}
    return httpx.Response(
        200, json={"choices": [], "usage": usage | ({"cost": cost} if cost is not None else {})}
    )


def gateway(handler, extra="", env=ENV):
    config = parse_config(CONFIG.format(port=1) + extra)
    return Gateway(config, env, httpx.Client(transport=httpx.MockTransport(handler)))


def wiki_call(g, method, token=None, **params):
    message = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
    token = token or g.reviewers["Alpha"].token
    headers = {"Authorization": f"Bearer {token}"}
    return httpx.post(f"{g.url}/deepwiki", json=message, headers=headers)


def test_the_engine_asks_deepwiki_through_the_gateway(monkeypatch):
    question = {"repoName": "a/b", "question": "Why?"}
    with FakeWiki() as wiki, gateway(lambda _: reply(), "[review]\ndeepwiki = true") as g:
        monkeypatch.setattr("wisdom.deepwiki.URL", wiki.url)
        [tool] = wiki_call(g, "tools/list").json()["result"]["tools"]
        assert (tool["name"], tool["inputSchema"]) == ("ask_wiki_question", SCHEMA)
        for _ in range(MAX_LOOKUPS):
            result = wiki_call(g, "tools/call", arguments=question).json()["result"]
            assert result == {"content": [{"type": "text", "text": ANSWER}], "isError": False}
        refused = wiki_call(g, "tools/call", arguments=question).json()["result"]
        assert refused["isError"]
        assert "no lookups left" in refused["content"][0]["text"]
        assert wiki.questions == [question] * MAX_LOOKUPS
        assert (g.reviewers["Alpha"].lookups, g.adjudicator.lookups) == (MAX_LOOKUPS, 0)
        assert wiki_call(g, "tools/call", token="wrong").status_code == 401
        assert wiki_call(g, "resources/list").json()["error"]["code"] == -32601
        assert httpx.get(f"{g.url}/deepwiki").status_code == 405
        assert g.reviewers["Alpha"].usage.calls == 0


def test_deepwiki_is_not_contacted_unless_it_is_on(monkeypatch):
    with FakeWiki() as wiki, gateway(lambda _: reply()) as g:
        monkeypatch.setattr("wisdom.deepwiki.URL", wiki.url)
        assert g.adjudicator.lookup_tool() is None
        assert wiki_call(g, "tools/list").json()["result"] == {"tools": []}
        assert wiki.requests == []


def test_key_custody_and_model_pinning():
    seen = []

    def handler(request):
        seen.append(request)
        return reply(cost=0.01)

    with gateway(handler) as g:
        lane = g.reviewers["Alpha"]
        url = f"{g.url}/chat/completions"
        ok = httpx.post(
            url, json=PROMPT, headers={"Authorization": f"Bearer {lane.token}"}, trust_env=False
        )
        bad = httpx.post(
            url, json=PROMPT, headers={"Authorization": f"Bearer {KEY}"}, trust_env=False
        )
        other = httpx.post(f"{g.url}/models", json=PROMPT, trust_env=False)
    assert (ok.status_code, bad.status_code, other.status_code) == (200, 401, 404)
    assert len(seen) == 1
    assert seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert json.loads(seen[0].content)["model"] == "lab/alpha"
    assert KEY not in ok.text
    assert lane.token != KEY
    assert g.redact(f"x {KEY} y") == "x [redacted] y"


def test_provider_cost_wins_over_price_table():
    with gateway(lambda r: reply(cost=0.5)) as g:
        g.adjudicator.call(PROMPT)
        assert g.adjudicator.usage.cost_usd == 0.5
        assert not g.adjudicator.usage.cost_estimated


def test_price_table_when_no_cost_is_reported():
    with gateway(lambda r: reply()) as g:
        g.adjudicator.call(PROMPT)
        assert g.adjudicator.usage.cost_usd == pytest.approx(1000 * 4e-6 + 100 * 20e-6)
        assert (g.adjudicator.usage.input_tokens, g.adjudicator.usage.output_tokens) == (1000, 100)


def test_missing_usage_and_timeouts_are_charged_errors_are_not():
    def timeout(request):
        raise httpx.ReadTimeout("slow")

    for handler, charged in [
        (lambda r: httpx.Response(200, json={"choices": []}), True),
        (timeout, True),
        (lambda r: httpx.Response(500, json={}), False),
    ]:
        with gateway(handler) as g:
            g.adjudicator.call(PROMPT)
            usage = g.adjudicator.usage
            assert (usage.cost_usd > 0, usage.cost_estimated) == (charged, charged)
            assert g.total.reserved == 0


def test_call_is_refused_before_it_can_cross_the_cap():
    calls = []

    def handler(request):
        calls.append(1)
        return reply(cost=0.0)

    with gateway(handler) as g:
        g.panel_budget.limit = 0.0001
        response = g.reviewers["Alpha"].call(PROMPT)
        assert response.status == 402
        assert g.reviewers["Alpha"].over_budget
        assert not calls


def test_concurrent_calls_cannot_overshoot_together():
    def handler(request):
        time.sleep(0.01)
        return reply(cost=0.02)

    with gateway(handler) as g:
        g.panel_budget.limit = 0.1
        # Each call may cost up to about 0.02, so at most five fit, however many arrive at once.
        payload = PROMPT | {"max_tokens": 9_950}
        lanes = list(g.reviewers.values())
        threads = [threading.Thread(target=lanes[i % 3].call, args=(payload,)) for i in range(30)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
        assert 0 < g.panel_budget.spent <= 0.1 + 1e-9


def test_panel_cannot_spend_the_adjudication_reserve():
    with gateway(lambda r: reply(cost=0.0)) as g:
        assert g.total.limit == 5.0
        assert g.panel_budget.limit == pytest.approx(3.0)
        shares = [lane._budgets[0].limit for lane in g.reviewers.values()]
        assert shares == [pytest.approx(1.0)] * 3


def test_what_the_panel_spends_leaves_less_for_the_judge():
    with gateway(lambda _: reply(cost=0.6)) as g:
        g.reviewers["Alpha"].call(PROMPT)
        assert g.total.spent == pytest.approx(0.6)
        g.total.limit = 0.6
        assert g.adjudicator.call(PROMPT).status == 402


def test_the_local_server_logs_nothing(capfd, caplog):
    caplog.set_level(logging.DEBUG, logger="wisdom")
    with gateway(lambda _: reply(cost=0.0)) as g:
        httpx.post(f"{g.url}/chat/completions", json=PROMPT, trust_env=False)
    assert capfd.readouterr() == ("", "")
    assert caplog.messages == []


def test_call_limit_and_closed_lane():
    with gateway(lambda r: reply(cost=0.0)) as g:
        lane = g.reviewers["Beta"]
        lane._max_calls = 1
        assert [lane.call(PROMPT).status for _ in range(3)] == [200, 402, 402]
        assert (lane.usage.calls, lane.usage.refused_calls) == (1, 2)
        g.reviewers["Gamma"].close()
        assert g.reviewers["Gamma"].call(PROMPT).status == 403


def test_rate_limits_pass_through():
    with gateway(lambda r: httpx.Response(429, headers={"retry-after": "7"}, json={})) as g:
        response = g.adjudicator.call(PROMPT)
        assert (response.status, response.retry_after) == (429, "7")


def test_missing_key_is_named():
    with pytest.raises(ConfigError, match="FAKE_API_KEY is not set") as error:
        gateway(lambda r: reply(), env={})
    assert "In Azure DevOps, add FAKE_API_KEY to" in str(error.value)


def test_openrouter_catalogue():
    entry = {"prompt": "0.000002", "completion": "0.00001"}
    config = Config()
    known = {r.model for r in config.panel} | {config.adjudicator.model}

    def client(models):
        body = {"data": [{"id": m, "pricing": entry} for m in models]}
        return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))

    env = {"OPENROUTER_API_KEY": "k"}
    with Gateway(config, env, client(known)) as g:
        assert g.prices["openrouter", "openai/gpt-6.2-sol"].output == 0.00001


def offering(*models):
    """A provider that lists only these models."""
    entry = {"prompt": "0.000001", "completion": "0.000002"}
    catalogue = {"data": [{"id": m, "pricing": entry} for m in models]}
    return httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=catalogue))
    )


def test_a_withdrawn_model_costs_only_its_reviewer():
    config, env = Config(), {"OPENROUTER_API_KEY": "k"}
    judge, [gone, *others] = config.adjudicator.model, [r.model for r in config.panel]
    with Gateway(config, env, offering(judge, *others)) as g:
        assert list(g.reviewers) == [r.name for r in config.panel[1:]]
        assert g.unavailable == {
            config.panel[0].name: f"model '{gone}' is not offered by provider 'openrouter'"
        }
        # The others share the whole panel budget.
        assert [lane._budgets[0].limit for lane in g.reviewers.values()] == [1.5, 1.5]
    with pytest.raises(ConfigError, match=r"too few reviewers left \(2 required\): model"):
        Gateway(config, env, offering(judge, gone))
    with pytest.raises(ConfigError, match=f"'{judge}' is not offered"):
        Gateway(config, env, offering(gone, *others))


def test_long_prompt_surcharge_and_unusable_prices():
    tier = {"min_prompt_tokens": 200, "prompt": "2", "completion": "4"}
    price = parse_price("m", {"prompt": "1", "completion": "2", "overrides": [tier]})
    assert (price.cost(100, 1), price.cost(200, 1)) == (102, 404)
    for bad in (None, {}, {"prompt": "-1", "completion": "-1"}):
        with pytest.raises(ConfigError):
            parse_price("m", bad)


def test_calls_in_flight_are_recorded_at_their_reservation():
    recorded = []

    def handler(_request):
        recorded.append(g.adjudicator.recorded())
        return reply(cost=0.001)

    g = gateway(handler)
    with g:
        g.adjudicator.call({"messages": [], "max_tokens": 1000})
        during, after = recorded[0], g.adjudicator.recorded()
        g.adjudicator.call({"messages": [], "max_tokens": 1000})
    # The second call's reservation comes on top of what the first one cost.
    assert recorded[1].cost_usd == pytest.approx(0.001 + during.cost_usd)
    assert during.cost_usd > 0.001
    assert during.cost_estimated
    assert (after.cost_usd, after.cost_estimated) == (0.001, False)


def test_a_reply_that_arrives_in_pieces_is_put_together():
    whole = reply(cost=0.5).content
    pieces = iter([whole[:20], whole[20:]])
    with gateway(lambda _: httpx.Response(200, content=pieces)) as g:
        assert g.adjudicator.call(PROMPT).body == whole
        assert g.adjudicator.usage.cost_usd == 0.5


def test_a_trickled_reply_is_cut_off_and_charged():
    def trickle():
        while True:
            time.sleep(0.05)
            yield b" "

    with gateway(lambda _: httpx.Response(200, content=trickle())) as g:
        started = time.monotonic()
        answer = g.adjudicator.call({"messages": [], "max_tokens": 10}, started + 0.2)
        assert time.monotonic() - started < 2
        assert answer.status == 504
        assert g.adjudicator.recorded().cost_estimated


def refusal(response):
    return response.status, json.loads(response.body)["error"]["message"]


def test_spending_adds_up_across_calls():
    with gateway(lambda _: reply(cost=0.5)) as g:
        lane = g.adjudicator
        for _ in range(3):
            assert lane.call(PROMPT).status == 200
        assert (lane.usage.calls, lane.usage.cost_usd) == (3, 1.5)
        assert (lane.usage.input_tokens, lane.usage.output_tokens) == (3000, 300)
        assert (g.total.spent, g.total.reserved) == (1.5, 0)


def test_one_estimated_call_marks_the_whole_total_as_estimated():
    replies = [httpx.Response(200, json={}), reply(cost=0.1), httpx.Response(500)]
    with gateway(lambda _: replies.pop(0)) as g:
        for _ in range(3):
            g.adjudicator.call(PROMPT)
        assert g.adjudicator.usage.cost_estimated
        assert g.adjudicator.usage.failed_calls == 1


def test_money_already_spent_counts_towards_the_cap():
    with gateway(lambda _: reply(cost=0.6)) as g:
        lane = g.reviewers["Alpha"]  # its share is $1
        assert [lane.call(PROMPT).status for _ in range(4)] == [200, 200, 402, 402]
        assert refusal(lane.call(PROMPT)) == (402, "spending limit reached")
        assert (lane.usage.calls, lane.usage.refused_calls) == (2, 3)


def test_a_call_may_use_exactly_what_is_left():
    with gateway(lambda _: reply(cost=0.0)) as g:
        lane = g.adjudicator
        seen = []
        reserve = lane._reserve

        def noted(prompt_tokens, max_output, deadline):
            seen.append((prompt_tokens, max_output))
            return reserve(prompt_tokens, max_output, deadline)

        lane._reserve = noted
        lane.call(PROMPT)
        g.total.limit = lane._price.cost(*seen[0])
        assert lane.call(PROMPT).status == 200
        g.total.limit *= 0.999
        assert lane.call(PROMPT).status == 402


def test_the_estimate_covers_the_prompt_and_the_longest_answer():
    during = []

    def handler(request):
        during.append((len(request.content), g.total.reserved))
        return reply(cost=0.0)

    with gateway(handler) as g:
        g.adjudicator.call(PROMPT | {"max_tokens": 1000})
    [(size, reserved)] = during
    assert reserved == pytest.approx(size / 3 * 4e-6 + 1000 * 20e-6, abs=4e-6)


def test_each_participant_can_have_its_own_cap():
    config = parse_config(
        CONFIG.format(port=1)
        .replace('model = "lab/alpha"', 'model = "lab/alpha"\nmax_usd = 0.25')
        .replace('model = "lab/judge"', 'model = "lab/judge"\nmax_usd = 0.5')
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda _: reply(cost=0.3)))
    with Gateway(config, ENV, client) as g:
        assert [g.reviewers["Alpha"].call(PROMPT).status for _ in range(2)] == [200, 402]
        assert [g.reviewers["Beta"].call(PROMPT).status for _ in range(2)] == [200, 200]
        assert [g.adjudicator.call(PROMPT).status for _ in range(3)] == [200, 200, 402]


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ConnectTimeout])
def test_an_unreachable_provider_costs_nothing(error):
    def handler(_request):
        raise error("refused")

    with gateway(handler) as g:
        assert refusal(g.adjudicator.call(PROMPT)) == (502, "could not connect to the provider")
        usage = g.adjudicator.usage
        assert (usage.cost_usd, usage.cost_estimated, usage.failed_calls) == (0, False, 1)
        assert (g.total.spent, g.total.reserved) == (0, 0)


def test_an_interrupted_call_is_charged():
    def handler(_request):
        raise KeyboardInterrupt

    with gateway(handler) as g:
        with pytest.raises(KeyboardInterrupt):
            g.adjudicator.call(PROMPT)
        assert g.total.spent > 0
        assert g.total.reserved == 0


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"stream": True}, "streaming is not supported"),
        ({"max_tokens": 0}, "invalid max_tokens"),
        ({"max_tokens": "lots"}, "invalid max_tokens"),
        ({"max_completion_tokens": -1}, "invalid max_completion_tokens"),
    ],
)
def test_calls_whose_cost_cannot_be_bounded_are_refused(change, message):
    with gateway(lambda _: pytest.fail("the provider was called")) as g:
        assert refusal(g.adjudicator.call(PROMPT | change)) == (400, message)


def test_output_is_always_limited():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return reply(cost=0.0)

    with gateway(handler) as g:
        g.adjudicator.call({"messages": []})
        g.adjudicator.call({"messages": [], "max_completion_tokens": 1})
    assert sent[0]["max_tokens"] == 16384
    assert sent[1]["max_completion_tokens"] == 1
    assert "max_tokens" not in sent[1]


@pytest.mark.parametrize("cost", [-1, "free"])
def test_an_implausible_reported_cost_falls_back_to_the_price_table(cost):
    with gateway(lambda _: reply(cost=cost)) as g:
        g.adjudicator.call(PROMPT)
        assert g.adjudicator.usage.cost_usd == pytest.approx(1000 * 4e-6 + 100 * 20e-6)


def test_the_local_server_rejects_what_it_cannot_meter():
    with gateway(lambda _: httpx.Response(429, headers={"retry-after": "7"})) as g:
        token = {"Authorization": f"Bearer {g.reviewers['Alpha'].token}"}
        url = f"{g.url}/chat/completions"

        def post(content):
            return httpx.post(url, content=content, headers=token, trust_env=False)

        assert [post(c).status_code for c in (b"", b"{", b"[]")] == [413, 400, 400]
        limited = post(b"{}")
    assert (limited.status_code, limited.headers["retry-after"]) == (429, "7")


def test_prices_are_required_in_full():
    catalogue = {"data": [{"id": "m", "pricing": {"prompt": "0", "completion": "0"}}]}
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=catalogue))
    )
    text = (
        '[[reviewers]]\nname="A"\nmodel="m"\ninput_price=1.0\n[adjudicator]\nmodel="m"\n'
        "[limits]\nmin_reviewers=1"
    )
    with Gateway(parse_config(text), {"OPENROUTER_API_KEY": "k"}, client) as g:
        # Half a price is no price: the catalogue's is used, and free is a valid price.
        assert g.prices["openrouter", "m"][:2] == (0.0, 0.0)


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (httpx.Response(529, json={}), 529),
        (httpx.Response(200, content=b'{"usage": {"prompt_tokens": Infinity}}'), 200),
        (httpx.Response(200, content=b"[" * 200_000), 200),
        (reply(cost=10**400), 200),
    ],
)
def test_odd_replies_release_their_reservation(answer, status):
    with gateway(lambda _: answer) as g:
        assert g.adjudicator.call({"messages": [], "max_tokens": 10}).status == status
        assert g.total.reserved == 0


def test_overlapping_calls_leave_an_exact_cost():
    barrier = threading.Barrier(3)

    def handler(_request):
        barrier.wait(5)
        return reply(cost=0.001)

    with gateway(handler) as g:
        payloads = [{"messages": [], "max_tokens": n} for n in (11, 23, 37)]
        threads = [threading.Thread(target=g.adjudicator.call, args=(p,)) for p in payloads]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not g.adjudicator.recorded().cost_estimated


def test_a_request_without_a_token_is_refused():
    with gateway(lambda _: pytest.fail("the provider was called")) as g:
        answer = httpx.post(f"{g.url}/chat/completions", json=PROMPT, trust_env=False)
    assert answer.status_code == 401


def test_every_provider_request_has_a_time_limit():
    timeouts = []

    def handler(request):
        timeouts.append(request.extensions["timeout"]["read"])
        if request.method == "GET":
            entry = {"prompt": "0", "completion": "0"}
            models = {r.model for r in Config().panel} | {Config().adjudicator.model}
            return httpx.Response(200, json={"data": [{"id": m, "pricing": entry} for m in models]})
        return reply()

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=None)  # noqa: S113
    with Gateway(Config(), {"OPENROUTER_API_KEY": "k"}, client) as g:
        g.adjudicator.call(PROMPT)
        g.adjudicator.call(PROMPT, time.monotonic() + 5)
    assert timeouts[:2] == [30, REQUEST_TIMEOUT_S]
    assert 4 < timeouts[2] <= 5


@pytest.mark.parametrize(("failures", "works"), [(2, True), (3, False)])
def test_the_price_list_is_tried_three_times(failures, works):
    config = parse_config(
        '[[reviewers]]\nname="A"\nmodel="m"\n[adjudicator]\nmodel="m"\n[limits]\nmin_reviewers=1'
    )
    catalogue = {"data": [{"id": "m", "pricing": {"prompt": "0", "completion": "0"}}]}
    replies = [httpx.Response(503)] * failures + [httpx.Response(200, json=catalogue)]
    client = httpx.Client(transport=httpx.MockTransport(lambda _: replies.pop(0)))
    if works:
        Gateway(config, {"OPENROUTER_API_KEY": "k"}, client)
        assert not replies
    else:
        with pytest.raises(ConfigError, match="could not load model prices: HTTPStatusError"):
            Gateway(config, {"OPENROUTER_API_KEY": "k"}, client)
        assert len(replies) == 1


def test_failed_calls_are_counted():
    with gateway(lambda _: httpx.Response(500)) as g:
        for _ in range(2):
            g.adjudicator.call(PROMPT)
        assert g.adjudicator.usage.failed_calls == 2


def alpha(gateway, limit):
    """A reviewer charged $1 per million tokens in and $2 out, with this much to spend."""
    lane = gateway.reviewers["Alpha"]
    lane._budgets[0].limit = limit
    return lane


def test_a_tight_budget_shortens_the_answer_instead_of_refusing():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["max_tokens"])
        return reply(cost=0.0)

    with gateway(handler) as g:
        payload = PROMPT | {"max_tokens": 16384}
        assert alpha(g, 0.02).call(payload).status == 200
        assert 9_000 < sent[0] < 10_000
        assert g.reviewers["Alpha"].usage.refused_calls == 0
        # Too little for a useful answer.
        assert alpha(g, 0.008).call(payload).status == 402
        assert not g.reviewers["Alpha"].cut_short


def test_shortened_calls_never_overshoot_together():
    def handler(request):
        time.sleep(0.005)
        return reply(cost=json.loads(request.content)["max_tokens"] * 2e-6)

    with gateway(handler) as g:
        lane = alpha(g, 0.05)
        payload = PROMPT | {"max_tokens": 16384}
        threads = [threading.Thread(target=lane.call, args=(payload,)) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not any(t.is_alive() for t in threads)
        assert 0.04 < lane.usage.cost_usd <= 0.05
        assert g.total.reserved == pytest.approx(0)


@pytest.mark.parametrize(("limit", "cut"), [(0.02, True), (1.0, False)])
def test_an_answer_that_hits_a_lowered_limit_is_noted(limit, cut):
    body = {"choices": [{"finish_reason": "length", "message": {}}], "usage": {}}
    with gateway(lambda _: httpx.Response(200, json=body)) as g:
        lane = alpha(g, limit)
        lane.call(PROMPT | {"max_tokens": 16384})
        assert lane.cut_short is cut


def test_the_output_a_nearly_spent_budget_still_covers():
    with gateway(lambda r: reply()) as g:
        lane = g.adjudicator
        for budget in lane._budgets:
            budget.limit, budget.spent = 1.00001, 0.9
        # $0.10001 left, less $0.004 for the prompt, at $20 a million.
        assert lane._affordable(1000, 10_000) == 4799
        assert lane._affordable(1000, 200) == 200
        for budget in lane._budgets:
            budget.spent = 1.0
        assert lane._affordable(1000, 10_000) == 0


def test_a_long_prompt_is_allowed_less_output_when_it_costs_more():
    with gateway(lambda r: reply()) as g:
        lane = g.adjudicator
        lane._price = Price(4e-6, 20e-6, ((2000, 4e-6, 40e-6),))
        for budget in lane._budgets:
            budget.limit, budget.spent = 1.00001, 0.9
        assert lane._affordable(1999, 10_000) == 4599  # $0.092014 left, at $20 a million
        assert lane._affordable(2000, 10_000) == 2299  # $0.09201 left, at $40 a million


@pytest.mark.parametrize(
    ("part", "least"),
    [
        ({"usage": {"prompt_tokens": 9, "completion_tokens": 1, "cost": 0.5}}, 0.5),
        ({"choices": [{"text": "half"}]}, 100 * 20e-6),
    ],
)
def test_an_error_beside_an_answer_is_charged_like_an_answer(part, least):
    body = {"error": {"code": 502}} | part
    with gateway(lambda r: httpx.Response(200, json=body)) as g:
        assert g.adjudicator.call(PROMPT).status == 200
        assert g.adjudicator.usage.cost_usd >= least


def test_an_error_sent_as_a_success_costs_only_the_prompt():
    body = {"error": {"code": 502, "message": "provider down"}}
    with gateway(lambda _: httpx.Response(200, json=body)) as g:
        answer = g.adjudicator.call(PROMPT | {"max_tokens": 16384})
        assert refusal(answer) == (502, "the provider reported an error")
        usage = g.adjudicator.usage
        assert 0 < usage.cost_usd < 0.001
        assert (usage.failed_calls, usage.cost_estimated) == (1, True)
        assert g.total.reserved == 0


@pytest.mark.parametrize(
    ("usage", "cost"),
    [
        ({"cost": 0, "cost_details": {"upstream_inference_cost": 0.2}}, 0.2),
        ({"cost": 0.01, "cost_details": {"upstream_inference_cost": 0.2}}, 0.21),
        ({"cost": 0.2, "is_byok": True, "cost_details": {"upstream_inference_cost": 0.1}}, 0.3),
        ({"cost": 0.2, "cost_details": {"upstream_inference_cost": 0.2}}, 0.2),
        ({"cost": 0.2, "is_byok": False, "cost_details": {"upstream_inference_cost": 0.3}}, 0.2),
        ({"cost": 0.2, "cost_details": {"upstream_inference_cost": None}}, 0.2),
        ({"cost": 0.2, "cost_details": None}, 0.2),
    ],
)
def test_what_your_own_provider_key_pays_is_counted(usage, cost):
    tokens = {"prompt_tokens": 1, "completion_tokens": 1}
    with gateway(lambda _: httpx.Response(200, json={"usage": tokens | usage})) as g:
        g.adjudicator.call(PROMPT)
        assert g.adjudicator.usage.cost_usd == pytest.approx(cost)


def test_every_price_condition_is_covered_by_the_highest_price():
    price = parse_price(
        "m",
        {
            "prompt": "1",
            "completion": "2",
            "overrides": [
                {"min_prompt_tokens": 200, "prompt": "2", "completion": "4"},
                {"min_prompt_tokens": 100, "prompt": "1.5"},
                {"utc_start": "08:00", "utc_end": "16:00", "completion": "3"},
            ],
        },
    )
    assert [price.rates(n) for n in (99, 100, 200)] == [(1, 3), (1.5, 3), (2, 4)]


def test_only_one_output_limit_is_sent():
    sent = []

    def handler(request):
        sent.append(json.loads(request.content))
        return reply(cost=0.0)

    config = CONFIG.format(port=1).replace(
        'model = "lab/judge"',
        'model = "lab/judge"\nextra_body = { max_completion_tokens = 500 }',
    )
    client = httpx.Client(transport=httpx.MockTransport(handler))
    with Gateway(parse_config(config), ENV, client) as g:
        g.adjudicator.call(PROMPT)
    assert sent[0]["max_completion_tokens"] == 500
    assert "max_tokens" not in sent[0]


def test_dropped_reasoning_is_put_back_where_it_belongs():
    def turn(name, **extra):
        function = {"name": name, "arguments": "{}"}
        return {"role": "assistant", "tool_calls": [{"id": "1", "function": function}]} | extra

    sent = []
    answers = [turn("read", reasoning_details=[{"data": "a"}]), {"content": "x"}, {"content": "x"}]

    def handler(request):
        sent.append(json.loads(request.content)["messages"])
        return httpx.Response(200, json={"choices": [{"message": answers.pop(0)}]})

    with gateway(handler) as g:
        plain = {"role": "assistant", "content": "x"}
        kept = turn("read", reasoning_details=[{"data": "own"}])
        g.adjudicator.call({"messages": []})
        g.adjudicator.call({"messages": [turn("read"), turn("search"), plain, kept]})
        g.reviewers["Alpha"].call({"messages": [turn("read")]})
    assert sent[1] == [turn("read", reasoning_details=[{"data": "a"}]), turn("search"), plain, kept]
    assert sent[2] == [turn("read")]  # nothing crosses from one participant to another


def test_the_same_call_in_two_conversations_keeps_its_own_reasoning():
    def turn(**extra):
        function = {"name": "read", "arguments": "{}"}
        return {"role": "assistant", "tool_calls": [{"id": "1", "function": function}]} | extra

    sent = []

    def handler(request):
        messages = json.loads(request.content)["messages"]
        sent.append(messages)
        reasoning = [{"data": messages[0]["content"]}]
        body = {"choices": [{"message": turn(reasoning_details=reasoning)}]}
        return httpx.Response(200, json=body)

    with gateway(handler) as g:
        a, b, edited = ({"role": "user", "content": name} for name in ("a", "b", "edited"))
        for messages in ([a], [b], [a, turn()], [b, turn()], [edited, turn()]):
            g.adjudicator.call({"messages": messages})
    assert [m[1]["reasoning_details"][0]["data"] for m in sent[2:4]] == ["a", "b"]
    assert sent[4][1]["reasoning_details"]  # the history changed, so the same calls have to do


def test_waiting_for_the_budget_ends_at_the_deadline():
    sent = []

    def handler(request):
        sent.append(request)
        return reply(cost=0.0)

    with gateway(handler) as g:
        g.total.reserved = g.total.limit  # calls in flight hold everything
        started = time.monotonic()
        answer = g.adjudicator.call(PROMPT, started + 0.2)
        assert 0.2 <= time.monotonic() - started < 2
        assert answer.status == 504
        assert not sent
        assert (g.adjudicator.usage.calls, g.adjudicator.over_budget) == (0, False)


@pytest.mark.parametrize("tokens", [(-1_000_000, 0), (1000, -100)])
def test_negative_token_counts_give_no_money_back(tokens):
    with gateway(lambda _: reply(tokens=tokens)) as g:
        g.adjudicator.call(PROMPT)
        assert g.total.spent > 0
        assert g.adjudicator.usage.cost_estimated
        assert g.adjudicator.usage.input_tokens == 0


@pytest.mark.parametrize(
    "change",
    [
        {"prompt": "NaN"},
        {"completion": "inf"},
        {"overrides": [{"min_prompt_tokens": 5, "prompt": "-1"}]},
        {"overrides": [{"min_prompt_tokens": 5, "completion": "nan"}]},
        {"overrides": [{"min_prompt_tokens": float("inf")}]},
    ],
)
def test_prices_that_would_defeat_the_cap_are_refused(change):
    with pytest.raises(ConfigError, match="set input_price and output_price"):
        parse_price("m", {"prompt": "1", "completion": "2"} | change)
    assert parse_price("m", {"prompt": "0", "completion": "0"}).cost(10, 10) == 0
