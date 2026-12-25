# Mutation testing

Coverage shows which lines the tests run. Mutation testing shows whether the tests would notice if
those lines were wrong. [Mutmut](https://mutmut.readthedocs.io/) makes one small change at a time, such
as `>=` to `>`, and runs the tests. If one fails, the mutant is **killed**. If all pass, it
**survived**, and that behaviour isn't really tested.

The score is `(killed + timeout) / generated`. A timeout counts because the tests noticed that the code
hung. The score is informational: there is no threshold and it never blocks a merge.

## Running it

Mutmut needs Linux or macOS.

```bash
./mutation.sh                                # everything
./mutation.sh "wisdom.pipeline.x_decide*"    # some mutants, in seconds
uv run --group mutation mutmut show <name>   # what a mutant changed
```

`mutation.sh` always starts from nothing, because Mutmut keeps old verdicts when only the tests have
changed.

The **Mutation Testing** workflow does a full run on pull requests that change the code or the tests.
Its summary shows the score, and its artifact lists the survivors.

## The badge

The README badge shows the score in `.github/badges/mutation.json`. To refresh it, run this and commit
the file:

```bash
UPDATE_MUTATION_BADGE=1 ./mutation.sh
```

Nothing refreshes it automatically, because that would need a workflow that can push to this
repository. The workflow posts a notice when the badge and the measured score differ.

## Reading the survivors

Start with the code where a mistake does harm:

| Code                              | What a mistake would do                         |
|-----------------------------------|-------------------------------------------------|
| `pipeline.decide`, `gaps`         | Approve something it shouldn't                  |
| `github.publish`                  | Post the wrong verdict, or lose a finding       |
| `gateway.Lane`, `Gateway`         | Spend more than the cap                         |
| `adjudicate.verify_quote`, `repo` | Confirm a finding that isn't tied to the change |

Many survivors elsewhere are noise: the wording of log messages, prompts and help text, or changes that
make no difference. Don't write a test only to kill one.

## What it leaves out

- **The integration tests**, which run the real engine and take seconds each. `tests/fake_engine.py`
  stands in for the engine instead.
- **Decorated functions**, such as properties and validators, which Mutmut doesn't mutate.
- **Tests that read repository files**, which don't exist in the copy Mutmut works in. They test no
  application code.
