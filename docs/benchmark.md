# Benchmark

`wisdom bench` runs the normal review on small changes with known bugs and scores every model, the
panel as a whole and the final review. It answers two questions:

- Which models find the most for their cost?
- Do the panel and the adjudicator beat the best single model by enough to be worth paying for?

**No real scores exist yet.** The scoring has only been tested with simulated models. Real scores
need a provider key and come with [#6](https://github.com/TommyE123/wisdom/issues/6).

## Run it

Install the engine first with `npm ci --ignore-scripts --prefix engine`. From the root of this
repository:

```bash
uv run wisdom bench                      # shows the maximum cost and stops
export OPENROUTER_API_KEY=...            # the key your configuration needs
uv run wisdom bench --case refunds --yes # one case, to try it cheaply
uv run wisdom bench --yes                # every case
```

It uses `.github/wisdom.toml` if there is one, `--config` if you give it, and otherwise the default
models. `WISDOM_CONFIG` applies on top, if it is set. The benchmark ignores `review.exclude`, which
describes your own files, not the cases.

## What it can cost

Nothing is sent to a model without `--yes`. Two limits apply:

- Each review keeps its own cap, `limits.max_usd` (5 dollars by default).
- `--max-usd` caps the whole run (20 dollars by default).

A review starts only if its whole cap still fits under the total, because a review short of money
would score unfairly. So a run can stop with money left. The report then lists the cases that didn't
run. The caps are enforced by Wisdom, from the prices the provider publishes. A spending limit on the
key itself is a good second barrier.

## What you get

Each run writes a new directory, `wisdom-out/bench-<time>`:

- `report.md`: the tables, also printed at the end
- `scores.json`: the same scores as data
- `reviews/`: the full result of every review, which `wisdom stats --dir` can also read

These are updated after each case, so a run that fails half way keeps what you paid for. The exit
status is 3 if any case was incomplete or didn't run.

| Column        | Meaning                                                                     |
|---------------|-----------------------------------------------------------------------------|
| Bugs found    | Planted bugs that at least one finding points at                            |
| Rated too low | Of those, bugs that were never given at least the severity they deserve     |
| Only finder   | Bugs no other reviewer found; for the final review, bugs no reviewer raised |
| Unmatched     | Findings that point elsewhere, on changes that have a planted bug           |
| False alarms  | Findings on clean changes                                                   |
| Unfinished    | Reviews that failed or stopped part way, which lowers the score             |
| Time          | Total running time; the reviewers run in parallel, so theirs overlap        |

Each model is scored on what it reported, before adjudication. "All reviewers, unchecked" is what
you would get by publishing everything the panel said. The final review counts only confirmed
findings. What it left for a person to decide is counted separately, below the first table and in the
last one.

## What the scores can't tell you

A finding matches a planted bug when it names the same file and overlapping lines. Plain code decides
that, so no model marks its own work, but it has limits:

- A finding about something else on the same lines counts as finding the bug.
- A finding that covers most of a file matches easily.
- A correct finding that points somewhere the case doesn't list counts as unmatched.
- An unmatched finding isn't always wrong. It may be a real problem that nobody planted.

Read the findings in `reviews/` before you trust a surprising score.

Eight bugs and three clean changes are also a small sample, and models answer differently each time.
A difference of one or two bugs between models means little. Run it more than once before you change
the panel. The best single model is picked after the fact, which flatters it slightly. The cases are
public too, so future models may have seen them in training.

## The cases

Each directory in `benchmarks/` is one change:

- `case.toml`: the pull request's title and description, and the planted bugs. The models see only the
  title and description.
- `base/`: the files before the change
- `head/`: only the files that the change adds or edits

Every source file has `.txt` added to its name, so that linters and security scanners don't report
the planted bugs as problems in this repository. `wisdom bench` removes it.

| Case             | Language   | What is planted                                     |
|------------------|------------|-----------------------------------------------------|
| `attachments`    | Python     | A path check that lets one customer reach another's |
| `frame-decoder`  | C          | A size check that misses part of the input          |
| `live-updates`   | TypeScript | A timer that is never stopped                       |
| `order-export`   | Python     | Rows lost at a page boundary                        |
| `profile-cache`  | TypeScript | A failure that is remembered for ever               |
| `rate-limiter`   | Java       | Parallel requests that get past a limit             |
| `refunds`        | Ruby       | A check lost while tidying up                       |
| `storage-quota`  | Python     | A change that breaks a caller it doesn't touch      |
| `customer-list`  | Python     | Nothing                                             |
| `shipping-label` | Java       | Nothing                                             |
| `webhook-retry`  | TypeScript | Nothing                                             |

To add a case, copy a directory and edit it. For each bug, list every place where a reviewer could
fairly point, including an unchanged caller. Don't let the code, the title or the description hint at
the bug. `tests/test_bench.py` checks new cases automatically.
