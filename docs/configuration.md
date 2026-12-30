# Configuration

Wisdom works without a configuration file. To change something, create `.github/wisdom.toml` with only
the settings you want to change.

On GitHub, the file is read from the pull request's **base** commit. A change takes effect once it is
merged, so a pull request can't change how it is reviewed.

To change models or anything else without a merge, put the settings in an Actions variable,
[`WISDOM_CONFIG`](github-setup.md#changing-models-without-editing-a-file). It is laid over the file.

A misspelt setting is an error, not ignored. To check a file for free, run the workflow with **Only
check the setup**.

## Every setting and its default

```toml
[limits]
max_usd = 5.0                  # the most one review may spend, in US dollars
adjudication_share = 0.4       # part of max_usd kept back for checking findings, between 0 and 1
parallel_reviewers = 6         # how many run at once
min_reviewers = 2              # fewer finished reviewers make the review incomplete
reviewer_timeout_minutes = 20  # for each try

[engine]                       # how OpenCodeReview runs
effort = "low"                 # low, medium or high: 1, 2 or 3 rounds, so also what it costs
concurrency = 4                # subtasks each reviewer runs at once, 1-32

[review]
when = "manual"                # or "first" or "every_push"; see below
exclude = []                   # paths to leave out, such as ["vendor/**", "**/*.min.js"]
include_pr_description = true  # show the models the title and description, marked as untrusted
deepwiki = false               # let them ask an outside service about other projects; see below

[publish]
request_changes = true         # false: only ever comment
request_changes_at = "high"    # lowest severity that blocks: critical, high, medium or low
approve = false                # allow approvals; see below
show_reviewers = true          # say who found what, and what each model cost
diagrams = true                # draw how critical and high bugs happen, when that helps

[adjudicator]                  # checks what the reviewers found
provider = "openrouter"
model = "anthropic/claude-opus-5.6"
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
```

**`when`** decides which reviews start by themselves on GitHub: none, only the first for each pull
request, or one for every push. Whatever it says, only the repository's owner can start a review.
[Choosing how often it runs](github-setup.md#choosing-how-often-it-runs) has the details.

**`parallel_reviewers`** and **`concurrency`** are for providers that allow only a few requests a
minute, as free models usually do. Lower both if you run into such a limit.

**Approvals** are off because a bot's approval can satisfy a branch protection rule that was meant for
people. When they are off, a clean review is posted as a comment.

**`deepwiki`** lets the reviewers and the adjudicator ask [DeepWiki](https://deepwiki.com) about
public GitHub repositories, to catch bugs that depend on how another tool behaves. It is free and
needs no key.

- **Leave it off for private repositories.** Questions go to an outside company. The models are told
  not to put your code in them, but nothing can guarantee it.
- **It may not help.** The models decide when to ask, and answers can be wrong. The run's log says
  how many lookups each model made, but not what it asked.
- **Reviews cost a little more**, because the models read the answers. The spending cap still holds.
- **A failure never stops a review.** Each lookup has a minute, each model gets ten, and after three
  failures in a row the review carries on without. The free setup check says whether DeepWiki answers.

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

If a provider stops offering a reviewer's model, Wisdom skips that reviewer, says so in the review and
carries on while at least `min_reviewers` remain. Without the adjudicator's model it can't start.

The default models are starting points. They have not been measured against each other yet.
Each review shows what every reviewer raised, how much of it was confirmed and what it cost.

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
own, because without them the spending cap can't be enforced.

The GitHub workflow passes on only `OPENROUTER_API_KEY`, so on GitHub every model has to come from
OpenRouter. In Azure DevOps, add a line for the other key to your pipeline file.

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
2. **Exclude files that don't need review**, such as generated or vendored code. List each pattern
   separately, and use `gen/**` for a directory: `gen` alone excludes nothing in it.
3. **Keep `effort = "low"`.** Each step up adds a round over the same files.
4. **Review only when asked.** This is the default, `when = "manual"`.

For example, a panel of two:

```toml
[[reviewers]]
name = "DeepSeek"
model = "deepseek/deepseek-v4.1-flash-1214"

[[reviewers]]
name = "GLM"
model = "z-ai/glm-5.4"
```
