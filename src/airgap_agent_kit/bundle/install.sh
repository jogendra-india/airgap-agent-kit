#!/usr/bin/env bash
# Install this bundle. Uses no network. Run ./install.sh --help for options.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
prefix="" bin="" expect="" endpoint="" endpoint_model="" endpoint_key_file=""

usage() {
    cat <<'TEXT'
Usage: ./install.sh [options]

  --expect FINGERPRINT       refuse to install unless the bundle has this fingerprint,
                             which `airgap-kit pack` printed on the connected machine
  --prefix DIR               where to install (default: ~/.local/share/airgap-agent,
                             or /opt/airgap-agent for root)
  --bin DIR                  where to link the airgap-agent command (default: ~/.local/bin,
                             or /usr/local/bin for root)
  --endpoint URL             use an OpenAI-compatible server on your network, such as
                             http://10.0.0.5:8000/v1, instead of the packed model
  --endpoint-model NAME      the model to ask that server for
  --endpoint-key-file FILE   a file with that server's API key
TEXT
}

die() { echo "install.sh: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case $1 in
        --help | -h) usage; exit ;;
        --expect | --prefix | --bin | --endpoint | --endpoint-model | --endpoint-key-file)
            [ $# -ge 2 ] || die "$1 needs a value"
            name=${1#--}
            printf -v "${name//-/_}" %s "$2"
            shift 2
            ;;
        *) die "unknown option $1 (see --help)" ;;
    esac
done

if [ "$(id -u)" = 0 ]; then
    prefix=${prefix:-/opt/airgap-agent} bin=${bin:-/usr/local/bin}
else
    prefix=${prefix:-$HOME/.local/share/airgap-agent} bin=${bin:-$HOME/.local/bin}
fi
[ -z "$endpoint" ] || [ -n "$endpoint_model" ] || die "--endpoint also needs --endpoint-model"
[ "$(uname -s)-$(uname -m)" = Linux-x86_64 ] || die "this bundle is for Linux on x86_64, not $(uname -s) on $(uname -m)"
[ -e /lib64/ld-linux-x86-64.so.2 ] || die "this system has no glibc (Alpine Linux, for example), which opencode needs"
[ ! -e "$prefix" ] || [ -f "$prefix/INSTALLED.sha256" ] || die "$prefix exists and is not an airgap-agent install"

echo "Checking the bundle"
fingerprint=$(sha256sum "$here/SHA256SUMS" | cut -d ' ' -f 1)
if [ -n "$expect" ] && [ "$expect" != "$fingerprint" ]; then
    die "this is not the bundle you expected
  expected $expect
  found    $fingerprint"
fi
(cd "$here" && sha256sum --check --quiet SHA256SUMS) || die "the bundle is damaged. Copy it again."

mkdir -p "$(dirname "$prefix")" "$bin"
needed=$(du -sk "$here/files" | cut -f 1)
free=$(df -Pk "$(dirname "$prefix")" | awk 'NR == 2 {print $4}')
[ "$free" -gt "$needed" ] || die "not enough space in $(dirname "$prefix"): $((needed / 1024)) MB needed, $((free / 1024)) MB free"

echo "Installing to $prefix"
new="$prefix.new"
rm -rf "$new"
trap 'rm -rf "$new"' EXIT
mkdir "$new"
# Copy exactly the files on the checksum list, joining the ones that were split.
while read -r _ name; do
    case $name in files/*) file=${name#files/} ;; *) continue ;; esac
    mkdir -p "$new/$(dirname "$file")"
    case $file in
        *.part-000) cat "$here/${name%000}"[0-9][0-9][0-9] >"$new/${file%.part-000}" ;;
        *.part-[0-9][0-9][0-9]) ;;
        *) cp "$here/$name" "$new/$file" ;;
    esac
done <"$here/SHA256SUMS"
(cd "$new" && sha256sum --check --quiet INSTALLED.sha256) || die "the copy in $new does not match the bundle. Is the disk healthy?"

chmod -R u=rwX,go=rX "$new"
# Media such as FAT32 drop the executable bit, so set it here.
chmod 755 "$new/airgap-agent" "$new/agent/"*
[ ! -d "$new/server" ] || chmod 755 "$new/server/ld.so" "$new/server/llama-server"
if [ -n "$endpoint" ]; then
    printf 'ENDPOINT=%q\nENDPOINT_MODEL=%q\nENDPOINT_KEY_FILE=%q\n' \
        "$endpoint" "$endpoint_model" "$endpoint_key_file" >"$new/kit/site.env"
fi
echo "$bin/airgap-agent" >"$new/kit/link"

"$new/agent/rg" --version >/dev/null || die "the packed search tool does not run on this system"
"$new/agent/opencode" --version >/dev/null || die "the packed agent does not run on this system"
if [ -d "$new/server" ]; then
    "$new/server/ld.so" --library-path "$new/server" "$new/server/llama-server" --version >/dev/null 2>&1 ||
        die "the packed model server does not run on this system"
fi

rm -rf "$prefix"
mv "$new" "$prefix"
ln -sfn "$prefix/airgap-agent" "$bin/airgap-agent"

echo
echo "Installed. Next:"
case ":$PATH:" in *":$bin:"*) ;; *) echo "  export PATH=\"$bin:\$PATH\"" ;; esac
echo "  airgap-agent check      # tests the files, the model and the network isolation"
echo "  cd your-project && airgap-agent"
