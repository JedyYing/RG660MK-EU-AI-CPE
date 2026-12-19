#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -f "$tmp/lib.so" "$tmp/mt200-dialog"; rmdir "$tmp"' EXIT
ssh mt200 'cat /data/local/tmp/qnn/lib/libGenie.so' > "$tmp/lib.so"
echo "574dd353b2351036578740f1332f61be7a7f508c7414b1da3c5f82da356c2e1f  $tmp/lib.so" | sha256sum -c -
cd "$tmp"
here=$OLDPWD
cp "$here/resident.c" ./resident.c
trap 'rm -f "$tmp/resident.c" "$tmp/lib.so" "$tmp/mt200-dialog"; rmdir "$tmp"' EXIT
aarch64-linux-gnu-gcc -O2 -Wall -Werror -I "${GENIE_INC:-$HOME/Downloads/QNN/Yolo11/QNN/snpe-2.44/include/Genie}" resident.c ./lib.so -Wl,--allow-shlib-undefined -o mt200-dialog
sha256sum mt200-dialog
if [[ ${1:-} == --install ]]; then
    ssh mt200 'mkdir -p ~/aicpe && cat > ~/aicpe/dialog-stream.new && chmod 700 ~/aicpe/dialog-stream.new && mv ~/aicpe/dialog-stream.new ~/aicpe/dialog-stream' < mt200-dialog
fi
