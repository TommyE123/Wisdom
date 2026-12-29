# Mutation testing

Coverage shows which lines the tests run. Mutation testing shows whether the tests would notice if
those lines were wrong. [Mutmut](https://mutmut.readthedocs.io/) makes one small change at a time,
such as `>=` to `>`, and runs the tests. If one fails, the mutant is **killed**. If all pass, it
**survived**, and that behaviour isn't really tested.

The score is `(killed + timeout) / generated`. A timeout counts because the tests noticed that the
code hung. There is no minimum score, and the check isn't required. A pull request still shouldn't
lower the score unless the owner agrees.

## Running it

```bash
./mutation.sh                                  # everything
./mutation.sh "wisdom.findings*"               # some mutants
uv run --group mutation mutmut show <name>     # what a mutant changed
```

`mutation.sh` always starts from nothing, because Mutmut keeps old verdicts when only the tests have
changed.

Some mutants loop forever and fill the memory, so `mutation.sh` limits each process to 3 GB. Mutmut
calls the ones that hit the limit killed, suspicious or a segfault, and only killed counts as caught.
On GitHub, the log shows the memory in use every 30 seconds.

## In GitHub

- **Mutation Testing** does a full run on pull requests that change the code, the tests or the
  mutation testing setup, and whenever you start it from the Actions tab. It comments with the score
  next to the one on `main`. Runs you start yourself, and pull requests from forks, show the score
  only on the run's page. The run's artifact lists the survivors.
- **Update Mutation Results** does a full run after each merge to `main`. If the score changed, it
  opens a pull request that updates `.github/badges/mutation.json` and merges itself once the
  required checks pass. The README badge and the comments read that file. On such a pull request, the
  tests and MegaLinter are skipped, and **Unit Tests** only validates that file.

If `main` moves during an update, nothing is saved, and the run for the newer commit takes over.

### The token it needs

GitHub doesn't start checks on a pull request opened with the workflow's own token, so **Update
Mutation Results** needs a personal access token:

1. Create a
   [fine-grained token](https://github.com/settings/personal-access-tokens/new) for this repository
   only, with **Contents** and **Pull requests** set to **Read and write**.
2. In **Settings > Environments**, create an environment called `badge-push`. Under **Deployment
   branches and tags**, allow only `main`.
3. Add the token to that environment as a secret called `BADGE_PUSH_TOKEN`.
4. In **Settings > Rules**, exclude `chore/update-mutation-results` from any ruleset that blocks force
   pushes. Otherwise a score update that is still open can't be replaced by a newer one.

**Allow auto-merge** must be on in the repository settings. When the token expires, the workflow fails
until you replace the secret. Nothing else is affected.

## Reading the survivors

Start with the code where a mistake does harm: the verdict (`pipeline`), what gets published
(`github`), spending (`gateway`), and the checks on findings (`adjudicate`, `repo`).

Many survivors elsewhere are noise: the wording of log messages, prompts and help text, or changes
that make no difference. Don't write a test only to kill one.

## What it leaves out

- **The integration tests**, which run the real engine and take seconds each. `tests/fake_engine.py`
  stands in for the engine instead.
- **Most decorated functions**, such as properties and validators, which Mutmut doesn't mutate.
- **Tests that read repository files**, which don't exist in the copy Mutmut works in.
