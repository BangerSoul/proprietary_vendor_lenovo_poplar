#!/bin/bash
# Download and verify the published fixed-partition bundle.
set -eu
DEST=${1:-/tmp/poplar-verify}
TAG=lineage-21.0-alpha-latest-fixed
REPO=BangerSoul/android_device_lenovo_poplar
mkdir -p "$DEST"
cd "$DEST"

TOK=$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill 2>/dev/null | sed -n 's/^password=//p')

ASSETS=$(curl -sS -H "Authorization: token $TOK" -H "User-Agent: poplar-ci" \
    "https://api.github.com/repos/$REPO/releases/tags/$TAG" \
    | python3 -c "
import sys, json
d = json.load(sys.stdin)
for a in d.get('assets', []):
    print(a['name'], a['browser_download_url'], a['size'], a['updated_at'])
")
printf '%s\n' "$ASSETS" | tee asset-list.txt

printf '%s\n' "$ASSETS" | while read -r name url size updated; do
    if [ ! -f "$name" ] || [ "$(stat -c %s "$name")" != "$size" ]; then
        echo "downloading $name ($size bytes)"
        curl -sSL --retry 3 -H "Authorization: token $TOK" -H "User-Agent: poplar-ci" \
            -o "$name" "$url"
    else
        echo "cached $name"
    fi
done

echo "=== verify SHA256SUMS ==="
sha256sum -c SHA256SUMS.txt
