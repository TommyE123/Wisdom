# Releasing

[Release Please](https://github.com/googleapis/release-please) keeps one release pull request
open. It collects everything merged since the last release and works out the next version from the
pull request titles: `fix:` raises the last number and `feat:` the middle one. Before 1.0, a
breaking change (`feat!:`) also raises the middle one. The first release is 0.1.0.

Merging that pull request tags the version, creates the GitHub release with its notes and publishes
the image to `ghcr.io/tommye123/wisdom`, for amd64 and arm64. Nothing is released until you merge it.

## Set it up once

Until this is done the workflow says that releases are off and does nothing else.

1. **Create a [fine-grained personal access token][token]** for this repository only, with **Contents**,
   **Issues** and **Pull requests** set to **Read and write**. The default token won't do, because
   pull requests it opens don't start CI and so could never pass the required checks.
2. **Create an environment** named `release` under **Settings > Environments**, and limit it to the
   `main` branch.
3. **Add the token** to that environment as a secret named `RELEASE_PLEASE_TOKEN`.
4. **Allow only squash merging** under **Settings > General > Pull Requests**, with the pull request
   title as the default commit message. Release Please reads those commits.

When the token expires the workflow fails until you replace it.

A new image is private. To let others use it, open the package from your GitHub profile, then
**Package settings > Change visibility**.

[token]: https://github.com/settings/personal-access-tokens/new
