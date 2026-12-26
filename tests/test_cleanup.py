"""The part of /cleanup that decides what is a spare photo, without a phone."""
from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("cleanup_phone", Path(__file__).resolve().parents[1] / "skills" / "cleanup" / "phone.py")
phone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(phone)


def shot(time: float, look: int = 0, **more) -> dict:
    return {"time": time, "print": look, "favorite": False, "score": 0.5, "bytes": 1, **more}


def test_only_alike_shots_of_one_moment_are_spare_and_the_best_is_kept() -> None:
    other = (1 << 200) - 1
    a, best, fav = shot(0), shot(5, score=0.9), shot(100, favorite=True, score=0.1)
    groups = phone.look_alikes([a, best, shot(20, other), fav, shot(110, score=0.9), shot(500), shot(5000)])
    assert groups == [[best, a], [fav, shot(110, score=0.9)]]


def test_hidden_photos_are_left_out_and_trash_is_marked(tmp_path: Path) -> None:
    db = sqlite3.connect(tmp_path / "p.sqlite")
    db.execute("create table ZASSET(Z_PK, ZDIRECTORY, ZFILENAME, ZDATECREATED, ZKIND, ZKINDSUBTYPE, ZISDETECTEDSCREENSHOT, ZFAVORITE, ZOVERALLAESTHETICSCORE, ZDURATION, ZTRASHEDSTATE, ZVISIBILITYSTATE, ZHIDDEN)")
    db.execute("create table ZADDITIONALASSETATTRIBUTES(ZASSET, ZORIGINALFILESIZE)")
    for pk, (name, trash, hidden) in enumerate([("A.MOV", 0, 0), ("B.MOV", 1, 0), ("SECRET.MOV", 0, 1)]):
        db.execute("insert into ZASSET values(?,?,?,?,1,0,0,0,0,65.2,?,0,?)", (pk, "DCIM/100APPLE", name, pk, trash, hidden))
        db.execute("insert into ZADDITIONALASSETATTRIBUTES values(?,1000)", (pk,))
    db.commit()
    assert [(i["file"], i["trash"], i["seconds"], i["bytes"]) for i in phone.library(tmp_path / "p.sqlite")] == [("A.MOV", False, 65, 1000), ("B.MOV", True, 65, 1000)]


def test_unknown_words_do_nothing() -> None:
    with pytest.raises(SystemExit):
        phone.main(["uninstall"])


def test_a_name_from_the_phone_cannot_choose_where_a_file_goes() -> None:
    for name in ("../../../.bashrc", "..\\..\\x", "/etc/passwd"):
        assert phone.thumb_path({"dir": "../..", "file": name}).parent == phone.HOME / "thumbs"
        assert phone.thumb_path({"dir": "../..", "file": name}).name.strip("0123456789abcdef") == ".jpg"


def test_another_device_in_the_phones_place_is_refused() -> None:
    import asyncio
    import ssl
    from types import SimpleNamespace as Fake

    def link(cert: bytes | None) -> Fake:
        return Fake(writer=Fake(get_extra_info=lambda _: cert and Fake(getpeercert=lambda _: cert)))

    def device(first: bytes | None, later: bytes | None = None) -> Fake:
        async def create(port: int) -> Fake:
            return link(later)

        return Fake(pair_record={"DeviceCertificate": ssl.DER_cert_to_PEM_cert(b"phone").encode()}, service=link(first), create_service_connection=create)

    for cert in (b"other", None):  # None: no encryption at all
        with pytest.raises(ConnectionError):
            phone.only_paired_phone(device(cert))
        with pytest.raises(ConnectionError):
            asyncio.run(phone.only_paired_phone(device(b"phone", cert)).create_service_connection(1))
    assert asyncio.run(phone.only_paired_phone(device(b"phone", b"phone")).create_service_connection(1))
