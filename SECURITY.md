# Security policy

## Reporting a vulnerability

Please don't open a public issue or pull request for a security problem.
[Report it privately](https://github.com/TommyE123/wisdom/security/advisories/new) instead. If that
page isn't available, open an issue that asks for a private contact and says nothing more.

Please include:

- the commit of Wisdom you use, and how you run it
- how to reproduce the problem, with simulated or harmless data where you can
- what an attacker could do with it

Wisdom is maintained by one person in their spare time, so there is no guaranteed response time.

## Supported versions

Only the latest release. Fixes are made on `main` and go out in the next one.

## What counts

Most welcome are ways for a pull request, a comment or a model's reply to:

- reach a provider key or a GitHub token
- run code, or change how Wisdom is configured
- get an approval, or hide a finding or a gap in the review
- spend more than the configured cap
- put mentions, HTML or disguised links in a published review

A model that is simply wrong, or that misses a bug, is not a vulnerability.
[Security](docs/security.md) describes the design and the risks that remain. Report problems in
OpenCodeReview [to that project](https://github.com/alibaba/open-code-review).
