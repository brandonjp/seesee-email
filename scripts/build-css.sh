#!/bin/sh
# Rebuild the bundled stylesheet. Needs Node, but only here: the result is committed,
# so installs, tests, and the Docker build do not.
set -eu
cd "$(dirname "$0")/.."
npx --yes tailwindcss@3.4.17 --config tailwind.config.js \
  --input scripts/tailwind.input.css --output seesee/static/tailwind.css --minify
