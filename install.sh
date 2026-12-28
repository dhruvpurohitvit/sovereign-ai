#!/usr/bin/env bash
# Sovereign AI for Linux and macOS:
#   curl -fsSL https://raw.githubusercontent.com/dhruvpurohitvit/sovereign-ai/main/install.sh | bash
# Everything goes into ~/Sovereign. Run it again to update; your chats and files stay.
set -euo pipefail
source="${SOVEREIGN_SOURCE:-https://github.com/dhruvpurohitvit/sovereign-ai/archive/refs/heads/main.tar.gz}"
app="${SOVEREIGN_HOME:-$HOME/Sovereign}"; node="$app/.node"
mkdir -p "$app" "$HOME/.local/bin"; tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

if ! command -v uv >/dev/null; then
  echo "Getting uv, which looks after Python"; curl -LsSf https://astral.sh/uv/install.sh | sh >/dev/null; export PATH="$HOME/.local/bin:$PATH"
fi
if ! command -v npm >/dev/null && [[ ! -x "$node/bin/npm" ]]; then
  echo "Getting Node.js, which builds the web app once (about 50 MB)"
  dist=https://nodejs.org/dist/latest-v22.x
  case "$(uname -s)" in Darwin) os=darwin ;; *) os=linux ;; esac
  case "$(uname -m)" in arm64 | aarch64) arch=arm64 ;; *) arch=x64 ;; esac
  curl -fsSL --retry 4 "$dist/SHASUMS256.txt" -o "$tmp/sums"
  read -r sha name < <(grep -E " node-v[0-9.]+-$os-$arch\.tar\.gz$" "$tmp/sums")
  curl -fsSL --retry 4 "$dist/$name" -o "$tmp/node.tgz"
  if command -v sha256sum >/dev/null; then got="$(sha256sum "$tmp/node.tgz")"; else got="$(shasum -a 256 "$tmp/node.tgz")"; fi
  [[ "${got%% *}" == "$sha" ]] || { echo "The Node.js download was damaged. Run this again."; exit 1; }
  mkdir -p "$node"; tar -xzf "$tmp/node.tgz" -C "$node" --strip-components=1
fi
[[ -x "$node/bin/npm" ]] && export PATH="$node/bin:$PATH"

if [[ -x "$app/.venv/bin/python" && -f "$app/.sovereign/sovereign.pid" ]]; then "$app/.venv/bin/python" "$app/sovereign.py" stop; fi
echo "Getting Sovereign AI into $app"
if [[ -f "$source" ]]; then cp "$source" "$tmp/app.tgz"; else curl -fsSL --retry 4 "$source" -o "$tmp/app.tgz"; fi
tar -xzf "$tmp/app.tgz" -C "$app" --strip-components=1
printf '#!/bin/sh\nexec "%s/.venv/bin/python" "%s/sovereign.py" "$@"\n' "$app" "$app" > "$HOME/.local/bin/sovereign"
chmod +x "$HOME/.local/bin/sovereign"

uv python install -q 3.12
python="$(uv python find --managed-python 3.12)"
# This script arrives through a pipe, so questions are read from the terminal itself.
input=/dev/null; if (: </dev/tty) 2>/dev/null; then input=/dev/tty; fi
# shellcheck disable=SC2086
"$python" "$app/sovereign.py" ${SOVEREIGN_ARGS:-} <"$input"
echo; echo "Next time type:  sovereign"
case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "(first add $HOME/.local/bin to your PATH)" ;; esac
