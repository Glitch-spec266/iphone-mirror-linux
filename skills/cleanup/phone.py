# /// script
# requires-python = ">=3.11"
# dependencies = ["pymobiledevice3", "pillow"]
# ///
"""What fills this iPhone, read over USB or Wi-Fi. Only `uninstall` changes the phone.

  uv run phone.py scan                 sizes of apps, big videos, look-alike photos; writes report.json and sheets to look at
  uv run phone.py uninstall BUNDLE_ID  remove one app and its data
  uv run phone.py forget               delete the copies that scan made on this computer
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import inspect
import json
import logging
import os
import plistlib
import shutil
import sqlite3
import ssl
import subprocess
import sys
from pathlib import Path
from typing import Any

HOME = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "iphone-mirror" / "cleanup"
APPLE_EPOCH = 978307200
SAME_MOMENT = 90  # seconds between two shots of the same thing
ALIKE = 60  # of 256 bits that may differ
SHOWN = 40
PIECE = 1 << 20  # bytes; what one dropped connection can cost


async def aw(x: Any) -> Any:
    return await x if inspect.isawaitable(x) else x


def only_paired_phone(phone: Any) -> Any:
    """Over Wi-Fi anyone can claim to be the phone, and pymobiledevice3 does not check. Only the phone has the key of its certificate."""
    paired = ssl.PEM_cert_to_DER_cert(phone.pair_record["DeviceCertificate"].decode().strip())
    unchecked = phone.create_service_connection

    def check(connection: Any) -> Any:
        tls = connection.writer.get_extra_info("ssl_object")
        if not tls or tls.getpeercert(True) != paired:
            raise ConnectionError("another device answered in the phone's place")
        return connection

    async def checked(*args: Any, **kwargs: Any) -> Any:
        return check(await unchecked(*args, **kwargs))

    check(phone.service)
    phone.create_service_connection = checked
    return phone


async def connect() -> Any:
    from pymobiledevice3.lockdown import create_using_tcp, create_using_usbmux

    try:
        phone = await aw(create_using_usbmux(autopair=False))
        cable = getattr(phone.service.mux_device, "connection_type", "") == "USB"
        return phone if cable else only_paired_phone(phone)
    except Exception as exc:
        problem: Exception = exc
    if not shutil.which("avahi-browse"):  # macOS and Windows find the phone on Wi-Fi by themselves, above
        raise SystemExit(f"No iPhone reached ({problem!r}). Unlock it, plug it in and tap Trust.")
    found = subprocess.run(["timeout", "8", "avahi-browse", "-rtp", "_apple-mobdev2._tcp"], capture_output=True, text=True).stdout
    addresses = {f[7] for line in found.splitlines() if line.startswith("=") and (f := line.split(";"))[2] == "IPv4"}
    for record in Path("/var/lib/lockdown").glob("*-*.plist"):
        for ip in addresses:
            try:
                pair = plistlib.loads(record.read_bytes())
                return only_paired_phone(await aw(create_using_tcp(ip, identifier=record.stem, pair_record=pair, autopair=False)))
            except Exception as exc:
                problem = exc
    raise SystemExit(f"No iPhone reached ({problem!r}). Unlock it, plug it in and tap Trust.")


class Files:
    """The phone's media folder. Wi-Fi drops now and then, so a failed read is tried again on a new connection."""

    afc: Any = None

    async def read(self, path: str) -> bytes | None:
        from pymobiledevice3.exceptions import AfcFileNotFoundError
        from pymobiledevice3.services.afc import AfcService

        data, failures = b"", 0
        while True:
            try:
                self.afc = self.afc or AfcService(lockdown=await connect())
                size = int((await aw(self.afc.stat(path)))["st_size"])
                handle = await aw(self.afc.fopen(path))
                if data:
                    await aw(self.afc.fseek(handle, len(data)))
                while len(data) < size:
                    piece = await aw(self.afc.fread(handle, min(PIECE, size - len(data))))
                    if not piece:
                        break
                    data, failures = data + piece, 0
                await aw(self.afc.fclose(handle))
                return data
            except AfcFileNotFoundError:
                return None
            except Exception:
                self.afc, failures = None, failures + 1
                if failures > 4:
                    raise
                await asyncio.sleep(1)


def private(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(data)


def thumb_path(item: dict[str, Any]) -> Path:
    """Named by a hash: the names come from the phone, and must not choose a place on this computer."""
    return HOME / "thumbs" / (hashlib.sha256(f"{item['dir']}/{item['file']}".encode()).hexdigest() + ".jpg")


def fingerprint(path: Path) -> int:
    from PIL import Image

    d = Image.open(path).convert("L").resize((17, 16)).tobytes()
    bits = 0
    for y in range(16):
        for x in range(16):
            bits = bits << 1 | (d[y * 17 + x] > d[y * 17 + x + 1])
    return bits


def look_alikes(photos: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Shots of one moment that look the same, the one to keep first. `photos` is in order of time."""
    groups: list[list[dict[str, Any]]] = []
    for p in photos:
        last = groups[-1] if groups else []
        if last and p["time"] - last[-1]["time"] < SAME_MOMENT and any((p["print"] ^ q["print"]).bit_count() <= ALIKE for q in last[-4:]):
            last.append(p)
        else:
            groups.append([p])
    return [sorted(g, key=lambda p: (p["favorite"], p["score"], p["bytes"]), reverse=True) for g in groups if len(g) > 1]


def library(db: Path) -> list[dict[str, Any]]:
    rows = sqlite3.connect(db).execute(
        """select a.ZDIRECTORY, a.ZFILENAME, a.ZDATECREATED, a.ZKIND, a.ZKINDSUBTYPE = 10, a.ZISDETECTEDSCREENSHOT, a.ZFAVORITE,
                  a.ZOVERALLAESTHETICSCORE, x.ZORIGINALFILESIZE, a.ZDURATION, a.ZTRASHEDSTATE
           from ZASSET a left join ZADDITIONALASSETATTRIBUTES x on x.ZASSET = a.Z_PK
           where a.ZVISIBILITYSTATE = 0 and a.ZHIDDEN = 0 and a.ZDATECREATED is not null order by a.ZDATECREATED"""
    )
    return [
        {"dir": d or "", "file": f, "time": t + APPLE_EPOCH, "video": kind == 1, "screenshot": bool(shot), "page": bool(page), "favorite": bool(fav),
         "score": score or 0, "bytes": size or 0, "seconds": round(secs or 0), "trash": bool(trash)}
        for d, f, t, kind, shot, page, fav, score, size, secs, trash in rows
    ]


def when(item: dict[str, Any]) -> str:
    d = datetime.datetime.fromtimestamp(item["time"])
    return f"{d:%b} {d.day}, {d:%Y %H:%M}"


def sheet(rows: list[list[dict[str, Any]]], name: str) -> list[str]:
    """Pictures of the candidates, numbered as in the report, 5 rows a sheet."""
    from PIL import Image, ImageDraw

    made = []
    rows = [row[i : i + 6] for row in rows for i in range(0, len(row), 6)]
    for start in range(0, len(rows), 5):
        page = Image.new("RGB", (6 * 230, 5 * 260), "white")
        draw = ImageDraw.Draw(page)
        for y, row in enumerate(rows[start : start + 5]):
            for x, item in enumerate(row):
                if item.get("thumb"):
                    im = Image.open(item["thumb"]).convert("RGB")
                    im.thumbnail((224, 224))
                    page.paste(im, (x * 230, y * 260 + 30))
                draw.text((x * 230 + 2, y * 260 + 2), f"{item['label']}\n{when(item)}  {item['bytes'] / 1e6:.0f} MB", fill="black")
        path = HOME / f"{name}-{start // 5 + 1}.jpg"
        page.save(path, quality=80)
        made.append(str(path))
    return made


async def scan() -> None:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    HOME.mkdir(parents=True, exist_ok=True)
    HOME.chmod(0o700)
    phone = await connect()
    disk = await aw(phone.get_value("com.apple.disk_usage", None)) or {}
    apps = await aw(InstallationProxyService(lockdown=phone).get_apps(application_type="User", calculate_sizes=True))
    files = Files()
    for name in ("Photos.sqlite", "Photos.sqlite-wal"):
        (HOME / name).unlink(missing_ok=True)
        if data := await files.read(f"/PhotoData/{name}"):
            private(HOME / name, data)
    items = library(HOME / "Photos.sqlite")
    here = [i for i in items if not i["trash"]]
    videos = sorted((i for i in here if i["video"]), key=lambda i: -i["bytes"])
    photos = [i for i in here if not i["video"]]
    shots = [p for p in photos if not (p["screenshot"] or p["page"])]  # two pictures of one web page or list look alike and still differ
    near = [p for a, p, b in zip([None, *shots], shots, [*shots[1:], None])
            if (a and p["time"] - a["time"] < SAME_MOMENT) or (b and b["time"] - p["time"] < SAME_MOMENT)]
    for i in [*near, *videos[:SHOWN]]:
        path = thumb_path(i)
        if not path.exists() and (data := await files.read(f"/PhotoData/Thumbnails/V2/{i['dir']}/{i['file']}/5005.JPG")):
            private(path, data)
        if path.exists():
            i["thumb"] = str(path)
    alike = look_alikes([{**p, "print": fingerprint(Path(p["thumb"]))} for p in near if p.get("thumb")])
    for n, group in enumerate(alike, 1):
        for k, p in enumerate(group):
            p["label"] = f"{n}{'abcdefghijklmnopqrstuvwxyz'[min(k, 25)]}" + (" keep" if not k else "")
            del p["print"]
    for n, v in enumerate(videos[:SHOWN], 1):
        v["label"] = f"V{n}  {v['seconds'] // 60}:{v['seconds'] % 60:02}"
    big = videos[:SHOWN]
    report = {
        "free_bytes": disk.get("AmountDataAvailable") or disk.get("TotalDataAvailable"),
        "apps": sorted(({"name": a.get("CFBundleDisplayName") or a.get("CFBundleName") or b, "id": b, "bytes": (a.get("StaticDiskUsage") or 0) + (a.get("DynamicDiskUsage") or 0)}
                        for b, a in apps.items()), key=lambda a: -a["bytes"]),
        "videos": {"count": len(videos), "bytes": sum(v["bytes"] for v in videos), "biggest": big},
        "look_alikes": alike,
        "screenshots": {"count": sum(p["screenshot"] for p in photos), "bytes": sum(p["bytes"] for p in photos if p["screenshot"])},
        "recently_deleted": {"count": sum(i["trash"] for i in items), "bytes": sum(i["bytes"] for i in items if i["trash"])},
        "sheets": {"videos": sheet([big], "videos"), "look_alikes": sheet(alike, "look-alikes")},
    }
    private(HOME / "report.json", json.dumps(report, indent=1).encode())
    gb = lambda n: f"{(n or 0) / 1e9:.1f} GB"  # noqa: E731
    extra = [p for g in alike for p in g[1:]]
    print(f"Free: {gb(report['free_bytes'])}")
    print(f"Apps: {len(apps)}, {gb(sum(a['bytes'] for a in report['apps']))}. Biggest: " + ", ".join(f"{a['name']} {gb(a['bytes'])}" for a in report["apps"][:8]))
    print(f"Videos: {len(videos)}, {gb(report['videos']['bytes'])}. The {len(big)} biggest: {gb(sum(v['bytes'] for v in big))}")
    print(f"Look-alike photos: {len(alike)} groups, {len(extra)} spare, {gb(sum(p['bytes'] for p in extra))}")
    print(f"Screenshots: {report['screenshots']['count']}, {gb(report['screenshots']['bytes'])}")
    print(f"Recently Deleted: {report['recently_deleted']['count']}, {gb(report['recently_deleted']['bytes'])}")
    print(f"Details: {HOME / 'report.json'}\nSheets: {len(report['sheets']['videos'])} of videos, {len(report['sheets']['look_alikes'])} of look-alikes, in {HOME}")


async def uninstall(bundle: str) -> None:
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    service = InstallationProxyService(lockdown=await connect())
    if bundle not in await aw(service.get_apps(application_type="User", bundle_identifiers=[bundle])):
        raise SystemExit(f"{bundle} is not an app you installed on this iPhone")
    await aw(service.uninstall(bundle))
    left = await aw(service.get_apps(bundle_identifiers=[bundle]))
    print("Still installed" if bundle in left else f"Removed {bundle}")


def main(args: list[str]) -> None:
    match args:
        case ["scan"]:
            asyncio.run(scan())
        case ["uninstall", bundle]:
            asyncio.run(uninstall(bundle))
        case ["forget"]:
            shutil.rmtree(HOME, ignore_errors=True)
            print(f"Deleted {HOME}")
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    os.umask(0o077)
    sys.stdout.reconfigure(encoding="utf-8")
    logging.disable(logging.ERROR)  # dropped Wi-Fi connections are tried again
    main(sys.argv[1:])
