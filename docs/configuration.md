# Configuration

Wisdom works without a configuration file. To change something, create `.github/wisdom.toml` with only
the settings you want to change. A local run reads the same file from the working tree, or the one you
name with `--config`.

On GitHub, the file is read from the pull request's **base** commit. A change takes effect once it is
merged, so a pull request can't change how it is reviewed.

To change models or anything else without a merge, put the settings in an Actions variable,
[`WISDOM_CONFIG`](github-setup.md#changing-models-without-editing-a-file). It is laid over the file.
Locally, an environment variable of that name does the same.

A misspelt setting is an error, not ignored. To check a file for free, run the workflow with **Only
check the setup**, or run `wisdom check` locally.

## Every setting and its default

```toml
[limits]
max_usd = 5.0                  # the most one review may spend, in US dollars
adjudication_share = 0.4       # part of max_usd kept back for checking findings, between 0 and 1
min_reviewers = 2              # fewer finished reviewers make the review incomplete
parallel_reviewers = 6         # how many run at once
reviewer_attempts = 2          # tries for a reviewer that fails outright, 1-5
reviewer_timeout_minutes = 20  # for each try
max_calls_per_reviewer = 300   # model calls
request_timeout_seconds = 300  # for one model call
request_retries = 2            # retries of one failed adjudicator call, 0-10

[engine]                       # how OpenCodeReview runs
effort = "low"                 # low, medium or high: 1, 2 or 3 rounds, so also what it costs
concurrency = 4                # subtasks each reviewer runs at once, 1-32
filter = true                  # OpenCodeReview's own filtering of weak findings
language = "English"           # language the findings are written in

[review]
when = "every_push"            # or "first" or "manual"; see below
exclude = []                   # paths to leave out, such as ["vendor/**", "**/*.min.js"]
include_pr_description = true  # show the models the title and description, marked as untrusted

[publish]
request_changes = true         # false: only ever comment
request_changes_at = "high"    # lowest severity that blocks: critical, high, medium or low
approve = false                # allow approvals; see below
show_reviewers = true          # say who found what, and what each model cost
diagrams = true                # draw how critical and high bugs happen, when that helps

[adjudicator]                  # checks every finding
provider = "openrouter"
model = "anthropic/claude-opus-5.6"
sweep = true                   # also look for bugs that every reviewer missed
batch_size = 8                 # findings checked in one conversation, 1-30
max_steps = 30                 # roughly, model calls in one conversation, 3-100
timeout_minutes = 20           # for all of adjudication

[[reviewers]]
name = "OpenAI"
model = "openai/gpt-6.2-sol"

[[reviewers]]
name = "Gemini"
model = "google/gemini-helium"

[[reviewers]]
name = "DeepSeek"
model = "deepseek/deepseek-v4.1-flash-1214"

[[reviewers]]
name = "GLM"
model = "z-ai/glm-5.4"

[[reviewers]]
name = "Kimi"
model = "moonshotai/kimi-k3.1-pro"

[[reviewers]]
name = "Grok"
model = "x-ai/grok-4.7"
```

**`when`** decides which reviews start by themselves on GitHub: one for every push, only the first for
each pull request, or none. Asking for one works in every case.
[Choosing how often it runs](github-setup.md#choosing-how-often-it-runs) has the details.

**Approvals** are off because a bot's approval can satisfy a branch protection rule that was meant for
people. When they are off, a clean review is posted as a comment.

## Choosing models

Listing any `[[reviewers]]` replaces the whole default panel, so list every reviewer you want. One is
enough if you also set `min_reviewers = 1` under `[limits]`; otherwise Wisdom needs at least two. Each
takes these settings, and all but `name` and `enabled` also work under `[adjudicator]`:

| Setting        | Default        | Meaning                                                              |
|----------------|----------------|----------------------------------------------------------------------|
| `name`         | required       | Shown in the review. Unique, 40 characters at most                   |
| `model`        | required       | The provider's name for the model                                    |
| `provider`     | `"openrouter"` | Where the model is called                                            |
| `enabled`      | `true`         | `false` keeps the entry but skips it                                 |
| `max_usd`      | not set        | A cap for this model alone. Reviewers otherwise share equally        |
| `input_price`  | not set        | US dollars per million tokens. Overrides the provider's own price    |
| `output_price` | not set        | The same, for tokens the model writes. Set both prices or neither    |
| `extra_body`   | `{}`           | Extra fields for every request, such as a provider's reasoning level |

- **Mix companies.** The point of a panel is that its members miss different things. Two models from
  one company are more likely to share a blind spot.
- **Spend on the adjudicator.** It decides what gets published, so use the strongest model you can
  afford, and one that isn't on the panel.
- **Models need tool calling.** Reviewers and the adjudicator work by calling tools.

The default models are starting points. They have not been measured against each other yet.
The [benchmark](benchmark.md) can compare models on planted bugs, but there are no real scores yet.

Once Wisdom has run for a while, `wisdom collect` downloads past results and `wisdom stats` compares
the reviewers: what each found, what was rejected and what a confirmed bug cost. Drop those that
don't earn their place.

## Adding a provider

Any service that speaks the OpenAI chat-completions protocol works. Describe it, then refer to it by
name:

```toml
[providers.deepseek]
base_url = "https://api.deepseek.com"
api_key_env = "DEEPSEEK_API_KEY"

[[reviewers]]
name = "DeepSeek"
provider = "deepseek"
model = "the-model-name-your-provider-uses"
input_price = 0.30
output_price = 1.20
```

| Setting       | Default    | Meaning                                                                    |
|---------------|------------|----------------------------------------------------------------------------|
| `base_url`    | required   | Must use `https`. Wisdom adds `/chat/completions`                          |
| `api_key_env` | required   | The variable that holds the key. Must end in `_API_KEY`                    |
| `pricing`     | `"config"` | `"openrouter"` if the service lists prices at `/models` as OpenRouter does |
| `extra_body`  | `{}`       | Extra fields for every request to this provider                            |

The prices above are examples; use your provider's. They are required unless the provider lists its
own, because without them the spending cap can't be enforced. On GitHub, also
[pass the key to the workflow](github-setup.md#using-a-provider-directly).

Some providers refuse `max_tokens` for some models. Set
`extra_body = { max_completion_tokens = 16384 }` and Wisdom sends that instead.

`openrouter` is built in. Define `[providers.openrouter]` yourself to add to it, for example to use
only hosts that don't train on your code: [`examples/wisdom.toml`](../examples/wisdom.toml) shows how.

## Controlling cost

`limits.max_usd` is a hard cap on one review. Before each call Wisdom reserves the most that call could
cost. When the money left doesn't cover a long answer, Wisdom asks for a shorter one, and refuses the
call if even that would cross the cap. A reviewer that runs out stops there. If too few finish, the
review is marked incomplete.

OpenCodeReview retries a failed call up to five times. That isn't configurable, and each attempt that
times out counts at the most it could have cost.

The cap relies on the prices being right. It also covers one review, not a month, so set a credit
limit on the key itself.

To spend less, in rough order of effect:

1. **Use fewer or cheaper reviewers.** Two different companies already give you a second opinion.
2. **Exclude files that don't need review**, such as generated or vendored code.
3. **Keep `effort = "low"`.** Each step up adds a round over the same files.
4. **Turn off `sweep`.** You lose the search for bugs that everyone missed.
5. **Review only when asked.** Delete the `pull_request` trigger from your workflow file.

For example, two reviewers and no sweep:

```toml
[adjudicator]
sweep = false

[[reviewers]]
name = "DeepSeek"
model = "deepseek/deepseek-v4.1-flash-1214"

[[reviewers]]
name = "GLM"
model = "z-ai/glm-5.4"
```
