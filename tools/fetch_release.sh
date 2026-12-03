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

# Always refresh SHA256SUMS.txt first so fixed-size partition images (e.g.
# boot.img / vendor_boot.img / vbmeta.img) whose byte size matches an older
# release are still validated against the new release's hashes.
SUM_INFO=$(printf '%s\n' "$ASSETS" | awk '$1 == "SHA256SUMS.txt" { print $2, $3; exit }')
if [ -n "$SUM_INFO" ]; then
    set -- $SUM_INFO
    echo "downloading SHA256SUMS.txt ($2 bytes)"
    curl -sSL --retry 3 -H "Authorization: token $TOK" -H "User-Agent: poplar-ci" \
        -o SHA256SUMS.txt "$1"
fi

printf '%s\n' "$ASSETS" | while read -r name url size updated; do
    [ "$name" = "SHA256SUMS.txt" ] && continue
    EXPECTED=$( [ -f SHA256SUMS.txt ] && awk -v n="$name" '$2 == n { print $1; exit }' SHA256SUMS.txt || true )
    ACTUAL=""
    if [ -f "$name" ] && [ "$(stat -c %s "$name")" = "$size" ]; then
        ACTUAL=$(sha256sum "$name" | awk '{print $1}')
    fi
    if [ -n "$EXPECTED" ] && [ "$ACTUAL" = "$EXPECTED" ]; then
        echo "cached $name"
    elif [ -z "$EXPECTED" ] && [ -n "$ACTUAL" ]; then
        echo "cached $name"
    else
        echo "downloading $name ($size bytes)"
        curl -sSL --retry 3 -H "Authorization: token $TOK" -H "User-Agent: poplar-ci" \
            -o "$name" "$url"
    fi
done

echo "=== verify SHA256SUMS ==="
sha256sum -c SHA256SUMS.txt
