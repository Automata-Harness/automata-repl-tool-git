# automata-repl-tool-git

Python REPL-Tool providing the `automata.git` namespace for safe local Git inspection and writes, including managed linked worktrees under `.automata/worktrees`.

## Status

Pre-1.0, source-only. The tool is distributed as source, not published to PyPI. `dev` is the default integration branch and `main` is release-only. Feature and fix PRs target `dev` and are squash-merged; release PRs target `main` from `dev` with a merge commit. GitHub Actions workflows are currently disabled; run the local gates.

## Build and test

Prerequisites: Python 3.14. There is no build step; run the tests directly:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_*.py'
```

The local gate checks formatting and lint with the pinned `ruff` and `ty` versions in `requirements-dev.txt`, then runs the unittest suite:

```sh
bash scripts/ci/gates.sh
```

## Package layout

| File                   | Contents                                                                                        |
| ---------------------- | ----------------------------------------------------------------------------------------------- |
| `tool.toml`            | Manifest for package `git`, namespace `automata.git`, tool declarations, prompt and permissions |
| `git_tool.py`          | Implementation using fixed-argv Git invocations without a shell                                 |
| `tests/`               | Manifest contract tests and structured `changes` behavior tests                                 |
| `requirements-dev.txt` | Pinned `ruff` and `ty` versions used by the gate                                                |

The package exposes `repo_info`, `status`, `log`, `diff`, `changes`, `show`, `branch_list`, `worktree_list`, `stage`, `commit`, `branch_create`, `branch_delete`, `merge`, `worktree_create` and `worktree_remove`. It refuses network and history-rewriting operations such as push, fetch, pull, clone, rebase, reset, stash, clean, amend, force and `--no-verify`.

## Quickstart

Install the package into a workspace tool layer and validate it:

```sh
mkdir -p .automata/tools/git
cp tool.toml git_tool.py .automata/tools/git/
automata extensions tools validate --root .
```

In a Python terminal, call the bound namespace:

```python
automata.git.repo_info()
automata.git.diff(from_rev="HEAD~1", to_rev="HEAD", paths=["src/lib.rs"])
```

## Documentation

- Manifest and tool contracts: [tool.toml](tool.toml), [git_tool.py](git_tool.py)
- Umbrella docs: [extensions](../automata/docs/extensions.md), [repl terminals](../automata/docs/repl-terminals.md), [install](../automata/docs/install.md), [configuration](../automata/docs/configuration.md)

## Contributing

Use Angular commit messages with a DCO `Signed-off-by:` trailer (`git commit -s`), and open PRs against `dev`. See [CONTRIBUTING.md](CONTRIBUTING.md), [GOVERNANCE.md](GOVERNANCE.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

Install hooks with `bash scripts/install-hooks.sh`. Run `bash scripts/ci/gates.sh`, `bash scripts/gates/config.sh` and `python3 scripts/ci/hygiene.py` before review; a missing tool is exit 2, never green. GitHub Actions workflows are currently disabled.

## Security

Follow [SECURITY.md](SECURITY.md) to report vulnerabilities; do not open a public issue for an exploitable defect.

## License

Licensed under MIT OR Apache-2.0. See [LICENSE-MIT](LICENSE-MIT) and [LICENSE-APACHE](LICENSE-APACHE).
