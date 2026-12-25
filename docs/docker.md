# Docker

The image contains Wisdom, git and the pinned OpenCodeReview engine, and runs as an ordinary user. It
is for local reviews; the GitHub workflow doesn't need it. Build it yourself:

```bash
docker build --tag wisdom .
```

Each [release](releasing.md) also publishes it as `ghcr.io/tommye123/wisdom`. There are none yet.

Mount the repository to review at `/repo`. This checks the setup and costs nothing:

```bash
docker run --rm --volume "$PWD:/repo:ro" wisdom check --base main
```

A review also needs a key and somewhere to write its result:

```bash
docker run --rm --env OPENROUTER_API_KEY --user "$(id -u):$(id -g)" \
  --volume "$PWD:/repo" wisdom review --base main
```

It prints the review and saves `wisdom-out/result.json`. `--user` makes that file yours.
