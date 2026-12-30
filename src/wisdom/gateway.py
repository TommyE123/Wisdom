"""Provider access: key custody, metering and spending limits.

OpenCodeReview talks to a localhost server with a throwaway token. The real key stays in this process.
The adjudicator uses the same `Lane.call`, so every model call Wisdom makes is metered in one place.
"""

import hashlib
import hmac
import json
import math
import os
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, NamedTuple, Self, TypeGuard, override

import httpx

from .config import Config, ConfigError, ModelRef
from .deepwiki import MAX_LOOKUPS, TIMEOUT_S, DeepWiki, DeepWikiError, serve
from .models import Usage

if TYPE_CHECKING:
    from collections.abc import Callable

MAX_BODY = 32 * 1024 * 1024
DEFAULT_MAX_OUTPUT = 16384
# With little money left, a call may still write this much. With less than that left, it is refused.
MIN_OUTPUT = 4096
CATALOGUE_ATTEMPTS = 3
REQUEST_TIMEOUT_S = 300
MAX_CALLS_PER_REVIEWER = 300
WIKI_PATH = "/deepwiki"


class NotOfferedError(ConfigError):
    """The provider no longer lists a model."""


class Price(NamedTuple):
    """USD per token, with optional surcharges for long prompts: (from, input, output)."""

    input: float
    output: float
    tiers: tuple[tuple[int, float, float], ...] = ()

    def rates(self, input_tokens: int) -> tuple[float, float]:
        """The highest prices that could apply to a prompt of this length."""
        applicable = [t[1:] for t in self.tiers if input_tokens >= t[0]]
        inputs, outputs = zip((self.input, self.output), *applicable, strict=True)
        return max(inputs), max(outputs)

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        rates = self.rates(input_tokens)
        return input_tokens * rates[0] + output_tokens * rates[1]


class Response(NamedTuple):
    """A provider's reply, or the gateway's refusal."""

    status: int
    body: bytes
    retry_after: str = ""


def _error(status: int, message: str) -> Response:
    return Response(
        status, json.dumps({"error": {"message": message, "type": "wisdom_gateway"}}).encode()
    )


class Budget:
    """A spending cap shared by several lanes, enforced by reserving before each call."""

    def __init__(self, limit: float) -> None:
        self.limit = limit
        self.spent = 0.0
        self.reserved = 0.0


class Lane:
    """The metered route for one participant: one model, one token, its own caps."""

    def __init__(
        self, gateway: Gateway, name: str, ref: ModelRef, budgets: list[Budget], max_calls: int
    ) -> None:
        self.name = name
        self.ref = ref
        self.token = secrets.token_urlsafe(32)
        self.usage = Usage()
        self.lookups = 0  # questions sent to DeepWiki
        self.cut_short = False  # an answer hit an output limit lowered to fit the budget
        self._gateway = gateway
        self._budgets = budgets
        self._max_calls = max_calls
        self._closed = False
        self._in_flight: list[float] = []
        self._reasoning: dict[str, Any] = {}
        provider = gateway.config.provider(ref.provider)
        self._url = f"{provider.base_url}/chat/completions"
        self._key = gateway.keys[provider.api_key_env]
        self._extra = {**provider.extra_body, **ref.extra_body}
        self._price = gateway.prices[(ref.provider, ref.model)]

    @property
    def url(self) -> str:
        return self._gateway.url

    @property
    def over_budget(self) -> bool:
        return self.usage.refused_calls > 0

    def close(self) -> None:
        """Refuse further calls, e.g. from an engine process that outlived its deadline."""
        with self._gateway.settled:
            self._closed = True
            self._gateway.settled.notify_all()

    def call(self, payload: dict[str, Any], deadline: float | None = None) -> Response:
        """Send one request. `deadline`, in `time.monotonic()`, also covers waiting for the budget."""
        if payload.get("stream"):
            return _error(400, "streaming is not supported")
        payload = {**payload, **self._extra, "model": self.ref.model}
        if "max_completion_tokens" in payload:
            payload.pop("max_tokens", None)  # providers accept only one of them
        cap_key = "max_completion_tokens" if "max_completion_tokens" in payload else "max_tokens"
        max_output = payload.setdefault(cap_key, DEFAULT_MAX_OUTPUT)
        if not isinstance(max_output, int) or max_output < 1:
            return _error(400, f"invalid {cap_key}")
        conversation = self._restore_reasoning(payload)
        # Source code averages well over three bytes per token, so this errs towards overestimating.
        prompt_tokens = math.ceil(len(json.dumps(payload).encode()) / 3)
        granted = self._reserve(prompt_tokens, max_output, deadline)
        if isinstance(granted, Response):
            return granted
        payload[cap_key] = granted
        prompt_cost = self._price.cost(prompt_tokens, 0)
        reply = self._send(
            json.dumps(payload).encode(),
            self._price.cost(prompt_tokens, granted),
            prompt_cost,
            deadline,
        )
        choice = _choice(reply.body)
        self._remember_reasoning(conversation, choice.get("message"))
        if granted < max_output and choice.get("finish_reason") == "length":
            self.cut_short = True
        return reply

    def lookup_tool(self) -> dict[str, Any] | None:
        """The tool that asks DeepWiki, if it's switched on and can be used."""
        return self._gateway.wiki.tool() if self._gateway.config.review.deepwiki else None

    def look_up(self, arguments: dict[str, Any], deadline: float) -> str:
        """Ask DeepWiki. Raises `DeepWikiError` with text for the model."""
        with self._gateway.settled:
            if self.lookups >= MAX_LOOKUPS:
                raise DeepWikiError("no lookups left; decide with what you know")
            self.lookups += 1
        return self._gateway.wiki.ask(arguments, deadline)

    def serve_wiki(self, message: dict[str, Any]) -> Response:
        """Answer OpenCodeReview, which sees the gateway as an MCP server."""
        answer = serve(
            message, self.lookup_tool(), lambda a: self.look_up(a, time.monotonic() + TIMEOUT_S)
        )
        return Response(200, json.dumps(answer).encode()) if answer else Response(202, b"")

    def _remember_reasoning(self, conversation: str, message: Any) -> None:
        """Keep what OpenCodeReview drops: some models refuse a tool's result without it."""
        if not isinstance(message, dict):
            return
        key, details = _calls_key(message), message.get("reasoning_details")
        if key and details:
            self._reasoning[key] = self._reasoning[conversation + key] = details

    def _restore_reasoning(self, payload: dict[str, Any]) -> str:
        """Put it back, and return what identifies this conversation so far."""
        messages = payload.get("messages")
        if not isinstance(messages, list):
            return ""
        restored, so_far = [], hashlib.sha256()
        for message in messages:
            # Without an exact match, such as after an edit to the history, the same calls will do.
            key = _calls_key(message)
            details = key and (
                self._reasoning.get(so_far.hexdigest() + key) or self._reasoning.get(key)
            )
            so_far.update(json.dumps(message).encode())
            if details and "reasoning_details" not in message:
                message = {**message, "reasoning_details": details}  # noqa: PLW2901
            restored.append(message)
        payload["messages"] = restored
        return so_far.hexdigest()

    def _send(
        self, content: bytes, estimate: float, prompt_cost: float, deadline: float | None
    ) -> Response:
        try:
            reply = self._post(content, deadline)
        except httpx.ConnectError, httpx.ConnectTimeout:  # nothing was sent
            self._settle(estimate, None, charge=0.0)
            return _error(502, "could not connect to the provider")
        except httpx.HTTPError as exc:
            # The provider may have done, and billed, the work: charge the reservation.
            self._settle(estimate, None, charge=estimate)
            return _error(504, f"provider request failed: {type(exc).__name__}")
        except BaseException:
            self._settle(estimate, None, charge=estimate)
            raise
        ok = httpx.codes.is_success(reply.status)  # HTTPStatus() rejects codes such as 529
        if ok and _only_an_error(reply.body):
            # It failed after it started, so the prompt may have been billed.
            self._settle(estimate, None, charge=prompt_cost)
            return _error(502, "the provider reported an error")
        self._settle(estimate, reply.body if ok else None, charge=estimate if ok else 0.0)
        return reply._replace(retry_after="") if ok else reply

    def _post(self, content: bytes, latest: float | None) -> Response:
        """httpx limits each read, so a slow trickle has to be cut off here."""
        timeout: float = REQUEST_TIMEOUT_S
        if latest is not None:
            timeout = max(0.001, min(timeout, latest - time.monotonic()))
        deadline = time.monotonic() + timeout
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        with self._gateway.client.stream(
            "POST", self._url, content=content, headers=headers, timeout=timeout
        ) as reply:
            body = bytearray()
            for chunk in reply.iter_bytes():
                body += chunk
                if time.monotonic() > deadline:
                    raise httpx.ReadTimeout("the reply took too long")
            return Response(reply.status_code, bytes(body), reply.headers.get("retry-after", ""))

    def recorded(self) -> Usage:
        """Usage so far. Calls still in flight count at their reservation."""
        with self._gateway.settled:
            usage = self.usage.model_copy()
            if self._in_flight:
                usage.cost_usd += sum(self._in_flight)
                usage.cost_estimated = True
            return usage

    def _affordable(self, prompt_tokens: int, max_output: int) -> int:
        """How many output tokens the rest of the budget covers, up to what was asked for."""
        if all(
            b.spent + self._price.cost(prompt_tokens, max_output) <= b.limit for b in self._budgets
        ):
            return max_output
        left = min(b.limit - b.spent for b in self._budgets) - self._price.cost(prompt_tokens, 0)
        rate = self._price.rates(prompt_tokens)[1]
        # One token less than fits, so that rounding can't push the reservation over the limit.
        return min(max_output, int(left / rate) - 1) if rate and left > 0 else 0

    def _reserve(
        self, prompt_tokens: int, max_output: int, deadline: float | None
    ) -> Response | int:
        """Reserve the most the call can cost. Returns the output tokens it may use."""
        with self._gateway.settled:
            while True:
                if self._closed:
                    return _error(403, "this reviewer's run has ended")
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    return _error(504, "out of time")
                if self.usage.calls >= self._max_calls:
                    self.usage.refused_calls += 1
                    return _error(402, "call limit reached")
                granted = self._affordable(prompt_tokens, max_output)
                if granted < min(max_output, MIN_OUTPUT):
                    self.usage.refused_calls += 1
                    return _error(402, "spending limit reached")
                estimate = self._price.cost(prompt_tokens, granted)
                if all(b.spent + b.reserved + estimate <= b.limit for b in self._budgets):
                    break
                # It fits once calls in flight settle for less than they reserved.
                self._gateway.settled.wait(left)
            self.usage.calls += 1
            self._in_flight.append(estimate)
            for budget in self._budgets:
                budget.reserved += estimate
            return granted

    def _settle(self, estimate: float, body: bytes | None, *, charge: float) -> None:
        """`charge` is what the call counts as when the provider doesn't say what it used."""
        parsed = self._parse(body) if body is not None else None
        with self._gateway.settled:
            if parsed:
                input_tokens, output_tokens, cost = parsed
                self.usage.input_tokens += input_tokens
                self.usage.output_tokens += output_tokens
            else:
                cost = charge
                self.usage.cost_estimated |= charge > 0
            if body is None:
                self.usage.failed_calls += 1
            self.usage.cost_usd += cost
            self._in_flight.remove(estimate)
            for budget in self._budgets:
                budget.reserved = max(0.0, budget.reserved - estimate)
                budget.spent += cost
            self._gateway.settled.notify_all()

    def _parse(self, body: bytes) -> tuple[int, int, float] | None:
        """Tokens and cost. A cost reported by the provider wins over the price table."""
        try:
            usage = json.loads(body)["usage"]
            tokens = int(usage["prompt_tokens"]), int(usage["completion_tokens"])
            reported = usage.get("cost")
            cost = _bill(usage, reported) if _is_cost(reported) else self._price.cost(*tokens)
        except ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError:
            return None
        if min(tokens) < 0:  # it would give money back
            return None
        return *tokens, cost


def _is_cost(value: Any) -> TypeGuard[float]:
    return isinstance(value, int | float) and math.isfinite(value) and value >= 0


def _bill(usage: dict[str, Any], reported: float) -> float:
    """With your own provider key, OpenRouter's cost is only its fee; the provider bills the rest."""
    upstream = (usage.get("cost_details") or {}).get("upstream_inference_cost")
    if not _is_cost(upstream):
        return float(reported)
    return float(reported + upstream if usage.get("is_byok", upstream > reported) else reported)


def _only_an_error(body: bytes) -> bool:
    """OpenRouter answers 200 when a model fails after it started."""
    try:
        data = json.loads(body)
    except ValueError, RecursionError:
        return False
    return (
        isinstance(data, dict)
        and bool(data.get("error"))
        and not (data.get("usage") or data.get("choices"))
    )


def _choice(body: bytes) -> dict[str, Any]:
    try:
        choice = json.loads(body)["choices"][0]
    except ValueError, KeyError, IndexError, TypeError, RecursionError:
        return {}
    return choice if isinstance(choice, dict) else {}


def _calls_key(message: Any) -> str:
    """What identifies a message with tool calls. Some providers reuse the calls' ids."""
    try:
        calls = [(c["id"], c["function"]["name"], c["function"]["arguments"])
                 for c in message["tool_calls"]]  # fmt: skip
    except KeyError, TypeError:
        return ""
    return json.dumps(calls) if calls else ""


class Gateway:
    """Holds the keys and serves metered lanes to the engine and the adjudicator."""

    def __init__(
        self, config: Config, env: dict[str, str] | None = None, client: httpx.Client | None = None
    ) -> None:
        env = dict(os.environ) if env is None else env
        self.config = config
        self.settled = threading.Condition()
        self.client = client or httpx.Client(limits=httpx.Limits(max_connections=200))
        self.wiki = DeepWiki()
        refs = [*config.panel, config.adjudicator]
        self.keys: dict[str, str] = {}
        for ref in refs:
            name = config.provider(ref.provider).api_key_env
            value = env.get(name, "").strip()
            if not value:
                raise ConfigError(
                    f"{name} is not set (needed by provider '{ref.provider}'). GitHub Actions "
                    "passes on only OPENROUTER_API_KEY: add that as a repository secret, pass it under "
                    "`secrets:`, and call every model through OpenRouter. In Azure DevOps, add "
                    f"{name} to the Review step's `env`"
                )
            self.keys[name] = value
        self.unavailable: dict[str, str] = {}  # reviewer to the reason it can't run
        self.prices = self._load_prices()

        limits = config.limits
        self.total = Budget(limits.max_usd)
        self.panel_budget = Budget(limits.max_usd * (1 - limits.adjudication_share))
        panel = [r for r in config.panel if r.name not in self.unavailable]
        if len(panel) < limits.min_reviewers:
            raise ConfigError(
                f"too few reviewers left ({limits.min_reviewers} required): "
                + "; ".join(self.unavailable.values())
            )
        share = self.panel_budget.limit / len(panel)
        self.reviewers = {
            r.name: Lane(
                self, r.name, r, [Budget(r.max_usd or share), self.panel_budget, self.total],
                MAX_CALLS_PER_REVIEWER,
            )
            for r in panel
        }  # fmt: skip
        adjudicator = config.adjudicator
        budgets = [self.total] + ([Budget(adjudicator.max_usd)] if adjudicator.max_usd else [])
        self.adjudicator = Lane(self, "adjudicator", adjudicator, budgets, max_calls=1000)
        self._by_token = {lane.token: lane for lane in self.reviewers.values()}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self._route))
        self._server.daemon_threads = True

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> Self:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        for lane in self.reviewers.values():
            lane.close()
        self._server.shutdown()
        self._server.server_close()
        self.client.close()

    def redact(self, text: str) -> str:
        for key in self.keys.values():
            text = text.replace(key, "[redacted]")
        return text

    def _route(self, path: str, token: str, payload: dict[str, Any]) -> Response:
        for known, lane in self._by_token.items():
            if hmac.compare_digest(known.encode(), token.encode()):
                return lane.serve_wiki(payload) if path == WIKI_PATH else lane.call(payload)
        return _error(401, "unknown token")

    def _load_prices(self) -> dict[tuple[str, str], Price]:
        prices: dict[tuple[str, str], Price] = {}
        catalogues: dict[str, dict[str, Any]] = {}
        for reviewer in self.config.panel:
            try:
                price = self._price(reviewer, catalogues)
            except NotOfferedError as exc:  # the others can still review
                self.unavailable[reviewer.name] = str(exc)
            else:
                prices[reviewer.provider, reviewer.model] = price
        adjudicator = self.config.adjudicator
        prices[adjudicator.provider, adjudicator.model] = self._price(adjudicator, catalogues)
        return prices

    def _price(self, ref: ModelRef, catalogues: dict[str, dict[str, Any]]) -> Price:
        if ref.input_price is not None and ref.output_price is not None:
            return Price(ref.input_price / 1e6, ref.output_price / 1e6)
        if ref.provider not in catalogues:
            url = f"{self.config.provider(ref.provider).base_url}/models"
            catalogues[ref.provider] = self._fetch_catalogue(url)
        if ref.model not in catalogues[ref.provider]:
            raise NotOfferedError(
                f"model '{ref.model}' is not offered by provider '{ref.provider}'"
            )
        return parse_price(ref.model, catalogues[ref.provider][ref.model])

    def _fetch_catalogue(self, url: str) -> dict[str, Any]:
        for attempt in range(CATALOGUE_ATTEMPTS):
            try:
                reply = self.client.get(url, timeout=30)
                reply.raise_for_status()
                return {m["id"]: m.get("pricing") for m in reply.json()["data"]}
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                if attempt == CATALOGUE_ATTEMPTS - 1:
                    raise ConfigError(f"could not load model prices: {type(exc).__name__}") from exc
        raise AssertionError("unreachable")


def parse_price(model: str, entry: Any) -> Price:
    """Read one entry of an OpenRouter-style price catalogue."""
    try:
        base = float(entry["prompt"]), float(entry["completion"])
        # Other conditions, such as the time of day, are ignored: the highest price is assumed.
        price = Price(
            *base,
            tuple(
                (
                    int(tier.get("min_prompt_tokens") or 0),
                    float(tier.get("prompt", base[0])),
                    float(tier.get("completion", base[1])),
                )
                for tier in entry.get("overrides") or []
            ),
        )
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        raise ConfigError(
            f"model '{model}' has no usable price; set input_price and output_price"
        ) from exc
    rates = [*base, *(rate for tier in price.tiers for rate in tier[1:])]
    if not all(math.isfinite(rate) and rate >= 0 for rate in rates):
        raise ConfigError(f"model '{model}' has variable pricing; set input_price and output_price")
    return price


def _handler(route: Callable[[str, str, dict[str, Any]], Response]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            if self.path not in ("/chat/completions", WIKI_PATH):
                self._send(_error(404, "unsupported path"))
            elif not 0 < length <= MAX_BODY:
                self._send(_error(413, "invalid request size"))
            else:
                try:
                    payload = json.loads(self.rfile.read(length))
                except ValueError:
                    payload = None
                if not isinstance(payload, dict):
                    self._send(_error(400, "invalid JSON"))
                    return
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                self._send(route(self.path, token, payload))

        def do_GET(self) -> None:
            self._send(_error(405, "only POST is supported"))  # as MCP requires

        def _send(self, response: Response) -> None:
            try:
                self.send_response(response.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(response.body)))
                if response.retry_after:
                    self.send_header("Retry-After", response.retry_after)
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(response.body)
            except OSError:
                pass  # the engine gave up waiting

        @override
        def log_message(self, format: str, *args: Any) -> None:
            """Requests contain source code: never log them."""

    return Handler
