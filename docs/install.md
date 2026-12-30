# Install blue-silence

Requires Python 3.11+ on macOS, Linux or WSL2, and Git for the synthetic demo and project workflows. blue-silence is distributed under Apache-2.0; see `LICENSE` and `NOTICE`.

## 1. One-line package installation

From an existing local checkout, using [uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/):

```sh
uv tool install .
# Or, if you use pipx:
pipx install .
```

Run the installed CLI or its self-contained synthetic verification demo from any working directory:

```sh
blusil --help
blusil setup
blusil-demo
```

The package installer creates an isolated Python environment and exposes the `blusil` and `blusil-demo` commands on your tool manager's executable directory. If the command is not found, follow the tool manager's PATH instructions. The package installation has **zero Python runtime dependencies**. Its build uses `setuptools>=77`, which must be cached or available as a local wheel for an offline build. If that build dependency and a compatible Python are already available, a no-network installation is possible:

```sh
uv tool install --offline .
```

This offline mode was tested in a separate tool environment with a locally cached build dependency. The source was removed afterward and the installed commands still worked. `blusil-demo` ran the real synthetic proposal, failed verification, selective repair and final verified result in a temporary state directory; it does not require a model or a paid service. The pipx command uses the same standard Python metadata, but the pipx executable itself was not available for local testing.

To install directly from the public Git repository:

```sh
pipx install 'git+https://github.com/pullyo/blue-silence.git'
# or
uv tool install 'git+https://github.com/pullyo/blue-silence.git'
```

To run the demonstration without keeping an installed tool:

```sh
uvx --from 'git+https://github.com/pullyo/blue-silence.git' blusil-demo
```

A local checkout can use `uvx --from . blusil-demo` instead. An already-built wheel can be used offline with `uvx --offline --from /path/to/blue_silence-0.1.0-py3-none-any.whl blusil-demo` if Python is already available. These commands distinguish the distribution name `blue-silence` from the executable names `blusil` and `blusil-demo`.

**Reserved for after an actual PyPI publication:** the registry commands below will resolve the released package. They are not a verified public installation path until publication and ownership of that distribution are separately confirmed.

```sh
uvx --from blue-silence blusil-demo
uvx --from blue-silence blusil --help
uv tool install blue-silence
```

Direct Git URL installation requires network access and an accessible revision; local source installation was independently tested. For a private checkout, use authorized Git authentication; never put access tokens in a command or URL. Prefer an explicitly reviewed tag or commit for reproducible installation. A bare `pipx install blue-silence` is not offered as a verified command because the package has not been published to a Python package registry. No npm/npx package or agent-plugin distribution has been implemented or published.

The installed `blusil` command uses `~/.blue-silence-state` by default. It does not silently import the checkout's existing state or credentials. Use `--state` before a command to select an existing compatible state directory explicitly:

```sh
blusil --state "$HOME/blusil-test-state" status
```

The wheel includes the Python application, built-in skills, terminal artwork and synthetic example fixtures. The minimal source distribution builds the package but omits checkout-dependent integration tests, large demonstration media and repository documentation; use a Git checkout for those materials. It excludes checkout-local credential files, existing state, and the optional Rust release binary. The native scheduler uses its existing Python fallback when the executable is absent; optional model runtimes and external tools remain separately configured. The optional document-advisor workflow that reads a checkout-local `.env.document-model.json` should continue to be run from the checkout until configured support for packaged installations is added. The installer does not sign in, provision model credentials, or download models.

Remove the tool using the same manager:

```sh
uv tool uninstall blue-silence
# Or:
pipx uninstall blue-silence
```

Uninstalling the tool does not remove `~/.blue-silence-state`.

## 2. Completely dependency-free checkout launcher

If you do not have uv/pipx or a cached package build tool, the checkout can also be installed using only Python's standard library:

```sh
./install
```

This creates `~/.local/bin/blusil`, a symbolic link to the checkout's existing executable `blusil` launcher. No network, registry, `sudo`, pip or external Python packages are used by this installer. It does not copy the project or change shell startup files. Repeating the command is safe; an unrelated file or link at that destination is never overwritten.

If `~/.local/bin` is not on your current PATH, use the absolute command or add the directory for this shell:

```sh
~/.local/bin/blusil --help
export PATH="$HOME/.local/bin:$PATH"
blusil setup
```

To use a different launcher directory:

```sh
./install --bin-dir "$HOME/bin"
```

The checkout must stay at its current path. The launcher resolves its own location, so commands work from other directories and retain the checkout's existing assets, settings, optional native scheduler, and `.owner-chef-state` directory. Run the evidence demo using `python3 -B examples/demo_evidence.py` from the checkout. The existing `./blusil`, `./kimjang`, and `python3 -B -m ownerchef` entry points remain unchanged. The module form uses the current directory's state by default; the checkout launcher uses the checkout state.

Remove only the installed checkout launcher from the same checkout with:

```sh
./install --uninstall
```

For a custom launcher directory, pass the same `--bin-dir` again. Uninstall does not delete the checkout, settings, work files or state. If relocating your checkout, uninstall first and reinstall from the new path. Do not use both installation methods to create competing `blusil` commands in the same executable directory.

## Regression checks

```sh
python3 -B -m unittest discover -s tests -p test_install.py -v
BLUSIL_TEST_PACKAGING=1 python3 -B -m unittest discover -s tests -p test_install_package.py -v
```

The second test is opt-in because it needs uv and cached setuptools. It installs from a temporary source copy, removes the copy, tests the real installed commands, audits packaged assets and private-data exclusion using synthetic canaries, and verifies the full demo result. Neither test installs into the actual user's executable directory.
