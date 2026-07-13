# Cross-repository triggering

There are two supported integration modes.

## Tokenless reusable workflow

This is the default. The `latexd` CI workflow calls:

```yaml
jobs:
  licensed-corpus:
    if: github.event_name == 'push'
    uses: seo-rii/latexd-tests/.github/workflows/_test-latexd.yml@main
    with:
      latexd_ref: ${{ github.sha }}
      suite_ref: main
      tier: smoke
```

GitHub executes the workflow owned by `latexd-tests` as part of the triggering
`latexd` run. It tests the exact commit and needs only `contents: read`. This is
preferred because no long-lived cross-repository credential is required.

The corpus job is intentionally limited to trusted pushes. Running untrusted
pull-request code with remote-only papers would allow a malicious test change
to print or upload the downloaded artifacts.

## Separate latexd-tests run

GitHub's repository-scoped `GITHUB_TOKEN` cannot dispatch a workflow in another
repository. A separate run in the `latexd-tests` Actions tab therefore requires
a GitHub App installation token or a fine-grained personal access token scoped
only to `seo-rii/latexd-tests` with Actions write access.

Store that token as `LATEXD_TESTS_DISPATCH_TOKEN` in `latexd`, then add this
trusted-push step:

```yaml
- name: Dispatch latexd-tests
  env:
    GH_TOKEN: ${{ secrets.LATEXD_TESTS_DISPATCH_TOKEN }}
    LATEXD_SHA: ${{ github.sha }}
  run: |
    gh api --method POST repos/seo-rii/latexd-tests/dispatches \
      -f event_type=latexd-push \
      -f client_payload[sha]="$LATEXD_SHA"
```

The receiving workflow validates `client_payload.sha`, checks out that exact
latexd commit, and runs the smoke tier. Do not store a broad personal token when
the tokenless reusable workflow is sufficient.
