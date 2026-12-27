#!/usr/bin/python3 -I
"""Checks the app that came back from a build host against the one built here, before it is signed.

Usage: check-remote-build.py ID LOCAL-REPO LOCAL-ARCH REMOTE-REPO REMOTE-ARCH

REMOTE-REPO is a repository of its own that holds nothing but the imported bundle. Both come from
the same sources, so they may differ only in what is compiled:

  - REMOTE-REPO holds exactly the one ref that was asked for
  - the metadata, with the permissions of the sandbox, is the same but for the architecture
  - both hold the same files with the same modes; the Python program, the rescue ramdisk, the
    translations and everything else that is no ELF file are the same byte for byte
  - an ELF file is one on both sides, for its architecture

Prints the ELF files: what they do is up to the build host, nothing here can tell. Exits with 1 and the
differences if there are any.
"""

import json
import os
import re
import subprocess
import sys

MACHINE = {"x86_64": 62, "aarch64": 183}   # e_machine, elf(5)
# Follow from the content, which is compared itself
SIZES = {"xa.download-size", "xa.installed-size"}
# flatpak-builder's record of the build, and the keys in it that name the runtime's own build
MANIFEST = "/files/manifest.json"
MANIFEST_ARCH = {"runtime-commit", "sdk-commit"}
ENTRY = re.compile(r"([-dl])(\d+) (\d+) (\d+) +(\d+) ([0-9a-f]{64})(?: ([0-9a-f]{64}))? (/.*)")


class Refused(Exception):
    pass


def ostree(repo, *args):
    r = subprocess.run(["ostree", f"--repo={repo}", *args], capture_output=True,
                       env={**os.environ, "LC_ALL": "C"})
    if r.returncode != 0:
        raise Refused(f"ostree {args[0]}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


class Build:
    def __init__(self, repo, app, arch):
        self.repo, self.arch = repo, arch
        self.ref = f"app/{app}/{arch}/master"

    def commit_metadata(self):
        keys = ostree(self.repo, "show", "--list-metadata-keys", self.ref).decode().split()
        return {k: ostree(self.repo, "show", f"--print-metadata-key={k}", self.ref).decode()
                for k in keys if k not in SIZES}

    def files(self):
        """What each path is: (type and mode, owner, checksums); a link's target is in its checksum"""
        out = {}
        for line in ostree(self.repo, "ls", "-R", "-C", self.ref, "/").decode().splitlines():
            m = ENTRY.fullmatch(line)
            if not m or m[8] in out:
                raise Refused(f"unexpected entry in {self.ref}: {line!r}")
            kind, mode, uid, gid, _size, checksum, dirmeta, path = m.groups()
            # The first checksum of a directory covers what is in it, which has its own lines
            out[path] = (kind + mode, uid, gid), dirmeta if kind == "d" else checksum
        return out

    def content(self, path):
        return ostree(self.repo, "cat", self.ref, path)

    def is_elf(self, data):
        return (data[:4] == b"\x7fELF" and len(data) >= 20 and
                int.from_bytes(data[18:20], "little") == MACHINE[self.arch])


def manifest(data):
    try:
        return {k: v for k, v in json.loads(data).items() if k not in MANIFEST_ARCH}
    except (ValueError, AttributeError):
        return data


def compare(app, here, there):
    """(differences, compiled files)"""
    def translated(text):
        return text.replace(f"/{here.arch}/", f"/{there.arch}/")

    refs = ostree(there.repo, "refs").decode().split()
    if refs != [there.ref]:
        raise Refused(f"it holds {', '.join(refs) or 'nothing'} instead of {there.ref} alone")
    # What the checksums below stand for is really there
    ostree(there.repo, "fsck", "--quiet", "--verify-bindings")

    wrong, compiled = [], []
    ours, theirs = here.commit_metadata(), there.commit_metadata()
    for key in sorted(ours.keys() | theirs.keys()):
        if key not in ours or key not in theirs or translated(ours[key]) != theirs[key]:
            wrong.append(f"{key} of the commit")
    ours, theirs = here.files(), there.files()
    for path in sorted(ours.keys() | theirs.keys()):
        if path not in ours or path not in theirs:
            wrong.append(f"{path} is only in the build {'from there' if path in theirs else 'from here'}")
            continue
        if ours[path] == theirs[path]:
            continue
        if ours[path][0] != theirs[path][0] or not ours[path][0][0].startswith("-"):
            wrong.append(f"{path} (type, mode, owner or target)")
            continue
        a, b = here.content(path), there.content(path)
        if path == "/metadata":
            same = translated(a.decode()).encode() == b
        elif path == MANIFEST:
            same = manifest(a) == manifest(b)
        else:
            same = here.is_elf(a) and there.is_elf(b)
            if same:
                compiled.append(path)
        if not same:
            wrong.append(path)
    return wrong, compiled


def main():
    if len(sys.argv) != 6 or not {sys.argv[3], sys.argv[5]} <= MACHINE.keys():
        sys.exit(__doc__.split("\n\n")[1])
    app, repo, arch, remote_repo, remote_arch = sys.argv[1:]
    try:
        wrong, compiled = compare(app, Build(repo, app, arch), Build(remote_repo, app, remote_arch))
    except Refused as e:
        sys.exit(f"Error: the build from the other host is refused: {e}")
    if wrong:
        sys.exit("Error: the build from the other host is refused, it differs from the one made here in\n  "
                 + "\n  ".join(wrong))
    print("\n".join(compiled))


if __name__ == "__main__":
    main()
