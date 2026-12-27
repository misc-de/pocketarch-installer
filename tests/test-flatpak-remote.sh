#!/bin/bash
# Tests what tools/flatpak.sh --remote takes over from another build host: runs it in a copy of the
# tree with a small app instead of the real one. ssh, rsync and flatpak-builder are stand-ins, no host is
# contacted and nothing is published; needs flatpak and ostree.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

ok() { echo "  ok: $*"; }
fail() { echo "FAILED: $*" >&2; exit 1; }

id=eu.pocketarch.Installer
export HOME=$tmp/home LC_ALL=C PYTHONDONTWRITEBYTECODE=1
export TREE=$tmp/tree BUNDLE=$tmp/remote.flatpak APP_ID=$id
mkdir -p "$HOME" "$TREE/build/rescue" "$tmp/bin"
cp -r "$root/tools" "$root/PKGBUILD" "$root/pocketarch-installer" "$root/$id.metainfo.xml" "$TREE/"
touch "$TREE/build/rescue/plinius-rescue-aarch64.cpio.lz4" "$TREE/build/rescue/plinius-rescue-tools-aarch64.tar.gz"
sed -i "s/^native=.*/native=x86_64/" "$TREE/tools/flatpak.sh"
repo=$TREE/build/flatpak/repo
ours=$TREE/build/flatpak/$id-aarch64.flatpak

# app DIR ARCH: the app as built for ARCH
cat > "$tmp/bin/make-app" <<'EOF'
#!/usr/bin/python3 -I
import json, os, sys
d, arch, app = sys.argv[1], sys.argv[2], os.environ["APP_ID"]
os.makedirs(f"{d}/files/bin")
os.makedirs(f"{d}/export")
machine = {"x86_64": 62, "aarch64": 183}[arch].to_bytes(2, "little")
files = {
    "metadata": f"[Application]\nname={app}\nruntime=org.gnome.Platform/{arch}/51\nsdk=org.gnome.Sdk/{arch}/51\n"
                "command=pocketarch-installer\n\n[Context]\nshared=network;\nfilesystems=home;\n",
    "files/bin/pocketarch-installer": "#!/usr/bin/python3\nprint('Gerät')\n",
    "files/bin/adb": b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00" + machine + arch.encode(),
    "files/rescue.cpio.lz4": bytes(range(256)),
    "files/manifest.json": json.dumps({"id": app, "sdk-commit": arch, "runtime-commit": arch}),
}
for name, data in files.items():
    with open(f"{d}/{name}", "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode())
    os.chmod(f"{d}/{name}", 0o755 if "/bin/" in name else 0o644)
os.symlink("bin/adb", f"{d}/files/link")
EOF
cat > "$tmp/bin/flatpak-builder" <<'EOF'
#!/bin/bash
for a; do case $a in --arch=*) arch=${a#*=} ;; --repo=*) repo=${a#*=} ;; esac; done
d=$(mktemp -d "$HOME/app.XXXXXX")
make-app "$d" "$arch"
flatpak build-export --arch="$arch" --disable-sandbox "$repo" "$d" >/dev/null
EOF
printf '#!/bin/bash\ncase $* in *--default-arch*) echo aarch64 ;; esac\n' > "$tmp/bin/ssh"
# The last argument but one names the source: only what comes from the host is copied
printf '#!/bin/bash\ncase ${*: -2:1} in host:*) cp -P "$BUNDLE" "${*: -1}" ;; esac\n' > "$tmp/bin/rsync"
chmod +x "$tmp"/bin/*
export PATH=$tmp/bin:$PATH

# remote [ARCH]: the host builds its app; change it in $app, then pack
remote() {
	remote_arch=${1:-aarch64}
	app=$tmp/app
	rm -rf "$app" "$tmp/remote-repo" "$BUNDLE"
	make-app "$app" "$remote_arch"
}
pack() {
	flatpak build-export --arch="$remote_arch" --disable-sandbox "$tmp/remote-repo" "$app" >/dev/null
	flatpak build-bundle --arch="$remote_arch" "$@" "$tmp/remote-repo" "$BUNDLE" "$id" >/dev/null
}
run() { "$TREE/tools/flatpak.sh" --remote host > "$tmp/out" 2>&1; }
content() { ostree --repo="$repo" cat "app/$id/$1/master" "$2"; }

remote
pack --repo-url=https://evil.example/repo
run || { cat "$tmp/out"; fail "a build that matches is taken"; }
grep -A2 "is up to host, no check here can tell" "$tmp/out" | grep -qx "      /files/bin/adb" ||
	fail "names what could not be checked"
[[ $(content aarch64 /files/bin/adb | tail -c 7) == aarch64 ]] || fail "the build is in the repository"
grep -q evil.example "$BUNDLE" || fail "the bundle from there names its own repository"
! grep -q evil.example "$ours" || fail "the file for the release is packed here"
[[ ! -e $TREE/build/flatpak/incoming ]] || fail "leaves nothing behind"
ok "a build that matches is taken, its bundle packed anew"

good=$(ostree --repo="$repo" rev-parse "app/$id/aarch64/master")
# refused WHAT TEXT: the packed bundle is refused with TEXT in the message, both builds stay as they were
refused() {
	rm -f "$ours"
	! run || fail "$1 is taken over"
	grep -qF -- "$2" "$tmp/out" || { cat "$tmp/out"; fail "$1: says why"; }
	[[ $(ostree --repo="$repo" rev-parse "app/$id/aarch64/master") == "$good" ]] || fail "$1: repository unchanged"
	[[ $(content x86_64 /files/bin/adb | tail -c 6) == x86_64 ]] || fail "$1: the build from here stays"
	[[ ! -e $ours ]] || fail "$1: no file for the release"
	ok "refused: $1"
}

remote x86_64
echo evil > "$app/files/bin/pocketarch-installer"
pack
refused "the app of the other architecture under this one's name" "instead of app/$id/aarch64/master alone"

remote
echo evil >> "$app/files/bin/pocketarch-installer"
pack
refused "a changed program" "/files/bin/pocketarch-installer"

remote
sed -i 's/filesystems=home;/filesystems=host;/' "$app/metadata"
pack
refused "more permissions" "xa.metadata of the commit"

remote
echo evil > "$app/files/bin/ip"
pack
refused "an additional file" "/files/bin/ip is only in the build from there"

remote
rm "$app/files/rescue.cpio.lz4"
pack
refused "a missing file" "/files/rescue.cpio.lz4 is only in the build from here"

remote
printf '#!/bin/sh\n' > "$app/files/bin/adb"
pack
refused "a script in place of a compiled program" "/files/bin/adb"

remote
chmod 644 "$app/files/bin/adb"
pack
refused "another mode" "/files/bin/adb (type, mode, owner or target)"

remote
ln -sfn bin/pocketarch-installer "$app/files/link"
pack
refused "a link to somewhere else" "/files/link"

remote
sed -i 's/"id"/"evil": 1, "id"/' "$app/files/manifest.json"
pack
refused "another manifest" "/files/manifest.json"

remote
touch "$app/files/$(printf 'bin/adb\n-00644 0 0 1 %064d /files/x' 0 | tr '/' '_')"
pack
refused "a file name with a line break" "unexpected entry"

ln -sf /etc/hostname "$BUNDLE"
refused "a link instead of a bundle" "host sent no bundle"

! "$TREE/tools/flatpak.sh" --remote host --arch aarch64 > "$tmp/out" 2>&1 || fail "--remote with one architecture"
grep -q "leave out --arch" "$tmp/out" || fail "--remote with one architecture: says why"
ok "--remote needs the build from here to compare with"
echo "All tests passed"
