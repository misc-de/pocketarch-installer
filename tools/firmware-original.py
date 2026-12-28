#!/usr/bin/env python3
"""Lays out the original init_boot of a Motorola build as the app looks for it on the download server
(fetch_firmware_original):

    tools/firmware-original.py FOLDER... OUT

FOLDER is an unpacked Motorola package, or any folder with one init_boot*.img and one vbmeta*.img of the same build
(BUILD.txt then holds the build as the phone names it: "W1UI36H.39-25-11-4 2734cd-58da6"). The files go to
OUT/CODENAME/firmware/BUILD/, after the same checks as in the app: signed by Motorola, of that build, and init_boot is
the one vbmeta describes. OUT is then uploaded as images/ of the download server."""
import importlib.machinery
import importlib.util
import pathlib
import re
import sys

sys.dont_write_bytecode = True
here = pathlib.Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("pocketarch_installer", str(here.parent / "pocketarch-installer"))
app = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(app)


def lay_out(folder, out):
    """The folder the two files went to; SystemExit if they are not what the app would take."""
    images = {}
    for name in ("vbmeta", "init_boot"):
        # vbmeta_system.img is another image
        found = [p for p in folder.glob(f"{name}*.img") if not p.name.startswith("vbmeta_")]
        if len(found) != 1:
            raise SystemExit(f"{folder}: {len(found)} files {name}*.img, there must be one")
        images[name] = found[0].read_bytes()
    if (folder / app.FLASHFILE).is_file():
        build = app.firmware_build(app.read_flashfile(str(folder)))
    elif (folder / "BUILD.txt").is_file():
        build = (folder / "BUILD.txt").read_text().strip()
    else:
        raise SystemExit(f"{folder}: neither {app.FLASHFILE} nor BUILD.txt")
    if not re.fullmatch(r"[A-Za-z0-9.-]+ [0-9a-f]+-[0-9a-f]+", build):
        raise SystemExit(f"{folder}: unexpected build {build!r}")
    if not app.avb_signed_by(images["vbmeta"], app.MOTOROLA_AVB_KEY):
        raise SystemExit(f"{folder}: vbmeta is not signed by Motorola")
    codename, number = app.avb_motorola_build(images["vbmeta"])
    if number != build.split(" ")[1] or not any(p.image_dir == codename for p in app.PROFILES):
        raise SystemExit(f"{folder}: vbmeta is of {codename or '–'} {number or '–'}, not of {build}")
    if not app.original_confirmed(images):
        raise SystemExit(f"{folder}: init_boot is not the one vbmeta describes")
    target = out / codename / "firmware" / build.replace(" ", "_")
    target.mkdir(parents=True, exist_ok=True)
    for name, data in images.items():
        (target / f"{name}.img").write_bytes(data)
    return target


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    for source in sys.argv[1:-1]:
        print(lay_out(pathlib.Path(source), pathlib.Path(sys.argv[-1])))
