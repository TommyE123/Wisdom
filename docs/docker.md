# Docker

The image contains Wisdom, git and the pinned OpenCodeReview engine, and runs as an ordinary user. It
is for local reviews. The GitHub workflow doesn't need it, and no image is published yet, so build it
yourself:

```bash
docker build --tag wisdom .
```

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
