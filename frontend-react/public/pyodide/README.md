# Pyodide 314.0.8 with numpy and pandas

Unchanged files from the npm package `pyodide@314.0.8`, licence MPL-2.0, source: https://github.com/pyodide/pyodide.
`python_stdlib.zip` is the Python standard library, PSF licence, source: https://github.com/python/cpython.

npm integrity: `sha512-74Wq1kXOC+CCEzAfxuRAO701nAcCMLjf8NrwvWpu8S41dVMXwXmLQ05dYB+F4e46AdnGo0oq7YHSVUpHsoarLQ==`

The `.whl` files are unchanged builds from the same Pyodide release (`https://cdn.jsdelivr.net/pyodide/v314.0.8/full/`). Their SHA-256
values are those in its `pyodide-lock.json`. Each file holds its own licence text:

| Package | Licence, as the package states it |
|---|---|
| numpy 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| pandas 3.0.2 | BSD 3-Clause |
| python-dateutil 2.9.0.post0 | Dual: BSD or Apache |
| pytz 2026.1.post1, six 1.17.0 | MIT |
| tzdata 2025.3 | Apache-2.0 |

A run loads them only when its code mentions their name. Nothing is downloaded from the internet at that time.

To update: unpack the new package, replace the four files and the wheels, put their SHA-256 values and versions in
`src/sandbox/manifest.js`, then run the attack page (`tests/browser_sandbox/README.md`).
