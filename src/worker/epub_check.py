"""Перевірка завантаженого EPUB — функція File Scan Worker (FR-12, загроза T9, сценарій 10.2).

Перевіряє, що файл справді EPUB і безпечний для читалки:
- розмір не більший за 50 МБ;
- це коректний ZIP без шляхів на кшталт ../ чи абсолютних;
- перший запис `mimetype` зі вмістом `application/epub+zip`;
- META-INF/container.xml вказує на OPF-файл, який існує;
- XML без DOCTYPE/ENTITY (захист від XXE);
- сумарний розпакований розмір і коефіцієнт стиснення в межах (захист від zip-бомби).

Запуск з командного рядка: python epub_check.py book.epub
"""
from __future__ import annotations

import hashlib
import io
import json
import posixpath
import sys
import zipfile
import zlib
from dataclasses import asdict, dataclass
from xml.etree import ElementTree

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
MAX_RATIO = 100          # розпакований / стиснений
MAX_ENTRIES = 10_000
MAX_XML_BYTES = 2 * 1024 * 1024

NS_CONTAINER = "{urn:oasis:names:tc:opendocument:xmlns:container}"
NS_OPF = "{http://www.idpf.org/2007/opf}"
NS_DC = "{http://purl.org/dc/elements/1.1/}"


@dataclass
class ScanResult:
    status: str                 # READY або REJECTED
    reason: str | None          # машинний код причини відхилення
    sha256: str
    size_bytes: int
    title: str | None = None
    author: str | None = None
    language: str | None = None


class Rejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _safe_xml(data: bytes) -> ElementTree.Element:
    if len(data) > MAX_XML_BYTES:
        raise Rejected("XML_TOO_LARGE")
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in data.upper():
        raise Rejected("XML_DTD_FORBIDDEN")
    try:
        return ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise Rejected("XML_MALFORMED") from exc


def _check_names(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise Rejected("TOO_MANY_ENTRIES")
    total = 0
    for info in infos:
        name = info.filename
        normalized = posixpath.normpath(name)
        if name.startswith("/") or "\\" in name or normalized.startswith("..") or ":" in name.split("/")[0]:
            raise Rejected("UNSAFE_PATH")
        total += info.file_size
        if info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 1024 * 1024:
            raise Rejected("ZIP_BOMB_SUSPECTED")
    if total > MAX_UNPACKED_BYTES:
        raise Rejected("UNPACKED_TOO_LARGE")


def _check_structure(zf: zipfile.ZipFile) -> ElementTree.Element:
    first = zf.infolist()[0] if zf.infolist() else None
    if first is None or first.filename != "mimetype":
        raise Rejected("MIMETYPE_NOT_FIRST")
    if zf.read("mimetype").strip() != b"application/epub+zip":
        raise Rejected("WRONG_MIMETYPE")
    try:
        container = _safe_xml(zf.read("META-INF/container.xml"))
    except KeyError as exc:
        raise Rejected("NO_CONTAINER_XML") from exc
    rootfile = container.find(f".//{NS_CONTAINER}rootfile")
    opf_path = rootfile.get("full-path") if rootfile is not None else None
    if not opf_path:
        raise Rejected("NO_ROOTFILE")
    try:
        return _safe_xml(zf.read(opf_path))
    except KeyError as exc:
        raise Rejected("OPF_MISSING") from exc


def check_epub(data: bytes) -> ScanResult:
    digest = hashlib.sha256(data).hexdigest()
    result = ScanResult("REJECTED", None, digest, len(data))
    try:
        if len(data) > MAX_FILE_BYTES:
            raise Rejected("FILE_TOO_LARGE")
        if not data.startswith(b"PK"):
            raise Rejected("NOT_A_ZIP")
        try:
            zf = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as exc:
            raise Rejected("NOT_A_ZIP") from exc
        with zf:
            _check_names(zf)
            if zf.testzip() is not None:
                raise Rejected("CORRUPTED_ZIP")
            opf = _check_structure(zf)
        meta = opf.find(f"{NS_OPF}metadata")
        if meta is not None:
            title = meta.find(f"{NS_DC}title")
            author = meta.find(f"{NS_DC}creator")
            lang = meta.find(f"{NS_DC}language")
            result.title = title.text.strip() if title is not None and title.text else None
            result.author = author.text.strip() if author is not None and author.text else None
            result.language = lang.text.strip() if lang is not None and lang.text else None
        result.status = "READY"
    except Rejected as exc:
        result.reason = exc.reason
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, RuntimeError, EOFError, OSError):
        result.reason = "CORRUPTED_ZIP"
    return result


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Використання: python epub_check.py book.epub", file=sys.stderr)
        return 2
    with open(argv[1], "rb") as fh:
        result = check_epub(fh.read())
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))
    return 0 if result.status == "READY" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
