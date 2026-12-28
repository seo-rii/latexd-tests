# Cross-repository triggering

There are two supported integration modes.

## Tokenless reusable workflow

This is the default. The `latexd` CI workflow calls:

```yaml
jobs:
  component-diff:
    uses: seo-rii/latexd-tests/.github/workflows/_component-diff.yml@main
    with:
      latexd_ref: ${{ github.sha }}
      suite_ref: main
      tier: smoke

  licensed-corpus:
    if: github.event_name == 'push'
    uses: seo-rii/latexd-tests/.github/workflows/_test-latexd.yml@main
    with:
      latexd_ref: ${{ github.sha }}
      suite_ref: main
      tier: smoke

  renderer-benchmark:
    if: github.event_name == 'push'
    uses: seo-rii/latexd-tests/.github/workflows/_benchmark-latexd.yml@main
    with:
      latexd_ref: ${{ github.sha }}
      suite_ref: main
      iterations: 3
```

GitHub executes these workflows owned by `latexd-tests` as part of the
triggering `latexd` run. They test the exact commit and need only
`contents: read`. This is preferred because no long-lived cross-repository
credential is required. Production callers should pin both `uses` and
`suite_ref` to the same reviewed latexd-tests commit instead of `main`.

The corpus job is intentionally limited to trusted pushes. Running untrusted
pull-request code with remote-only papers would allow a malicious test change
to print or upload the downloaded artifacts.

## Published viewer check

`_check-viewer.yml` confirms that a deployed viewer serves one exact WASI
module and imports the smoke tier. It waits up to ten minutes for the new page.
The weekly browser run calls it for the main branch. `latexd` can also call it
right after a deployment, where the digest comes from the build that was
deployed. Add this step and output to the build job of `pages.yml`

```yaml
- id: module
  run: |
    digest=$(sha256sum web/apps/viewer/static/wasi/latexd-wasi.wasm | cut -d' ' -f1)
    echo "wasi_sha256=$digest" >> "$GITHUB_OUTPUT"
```

and then call the workflow from a job after `deploy`:

```yaml
check:
  needs: [build, deploy]
  uses: seo-rii/latexd-tests/.github/workflows/_check-viewer.yml@main
  with:
    latexd_ref: ${{ github.sha }}
    suite_ref: main
    expected_sha256: ${{ needs.build.outputs.wasi_sha256 }}
  permissions:
    contents: read
```

`latexd` does not have this job yet.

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

The receiving workflow checks out `client_payload.sha` and runs the component
diff, the smoke tier and the renderer benchmark. Do not store
a broad personal token when the tokenless reusable workflow is sufficient.
