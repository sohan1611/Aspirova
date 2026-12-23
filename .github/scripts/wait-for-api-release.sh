#!/usr/bin/env bash
# Wait until the live API runs a commit that contains the last backend change.
set -euo pipefail

# Same paths as the build filter in render.yaml: nothing else redeploys the API.
wanted=$(git log -1 --format=%H -- backend render.yaml ':(exclude)backend/tests')
attempts=${WAIT_ATTEMPTS:-80}
for ((i = 1; i <= attempts; i++)); do
  live=$(curl -fsS -m 10 -o /dev/null -D - "$API_URL/health" 2>/dev/null |
    tr -d '\r' | awk 'tolower($1) == "x-aspirova-release:" { print $2 }') || live=""
  if [[ "$live" =~ ^[0-9a-f]{40}$ ]]; then
    git cat-file -e "$live^{commit}" 2>/dev/null || git fetch -q origin "$live" || true
    if git merge-base --is-ancestor "$wanted" "$live" 2>/dev/null; then
      echo "The API runs $live, which includes $wanted."
      exit 0
    fi
  fi
  echo "Attempt $i: the API runs ${live:-an unknown release}; waiting for $wanted."
  sleep "${WAIT_SECONDS:-15}"
done
echo "::error::The API did not reach $wanted. Check the Render deploy, then run this workflow again."
exit 1
