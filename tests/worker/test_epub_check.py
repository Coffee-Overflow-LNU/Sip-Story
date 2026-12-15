import io
import zipfile

from epub_check import MAX_FILE_BYTES, check_epub


def test_valid_epub_is_ready_and_metadata_is_read(epub_factory):
    result = check_epub(epub_factory())
    assert result.status == "READY"
    assert result.reason is None
    assert result.title == "Тіні забутих предків"
    assert result.author == "Михайло Коцюбинський"
    assert result.language == "uk"
    assert len(result.sha256) == 64


def test_same_file_gives_same_hash(epub_factory):
    data = epub_factory()
    assert check_epub(data).sha256 == check_epub(data).sha256


def test_not_a_zip_is_rejected():
    assert check_epub(b"%PDF-1.7 not an epub").reason == "NOT_A_ZIP"


def test_broken_zip_is_rejected():
    assert check_epub(b"PK\x03\x04garbage").reason == "NOT_A_ZIP"


def test_too_large_file_is_rejected():
    assert check_epub(b"PK" + b"\0" * MAX_FILE_BYTES).reason == "FILE_TOO_LARGE"


def test_mimetype_must_be_first(epub_factory):
    assert check_epub(epub_factory(mimetype_first=False)).reason == "MIMETYPE_NOT_FIRST"


def test_wrong_mimetype(epub_factory):
    assert check_epub(epub_factory(mimetype=b"application/zip")).reason == "WRONG_MIMETYPE"


def test_missing_container(epub_factory):
    assert check_epub(epub_factory({"META-INF/container.xml": None})).reason == "NO_CONTAINER_XML"


def test_missing_opf(epub_factory):
    assert check_epub(epub_factory({"OEBPS/content.opf": None})).reason == "OPF_MISSING"


def test_xxe_doctype_is_rejected(epub_factory):
    evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x>&e;</x>'
    assert check_epub(epub_factory({"OEBPS/content.opf": evil})).reason == "XML_DTD_FORBIDDEN"


def test_path_traversal_is_rejected(epub_factory):
    assert check_epub(epub_factory({"../../evil.sh": b"rm -rf /"})).reason == "UNSAFE_PATH"


def test_zip_bomb_is_rejected(epub_factory):
    bomb = b"\0" * (20 * 1024 * 1024)   # 20 МБ нулів стискаються в кілька КБ
    assert check_epub(epub_factory({"OEBPS/bomb.bin": bomb})).reason == "ZIP_BOMB_SUSPECTED"


def test_corrupted_entry_is_rejected(epub_factory):
    data = bytearray(epub_factory({"OEBPS/c1.xhtml": b"<p>" + b"text " * 2000 + b"</p>"}))
    # Псуємо байти всередині стиснутого запису, не чіпаючи центральний каталог
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
        info = zf.getinfo("OEBPS/c1.xhtml")
    start = info.header_offset + 30 + len(info.filename) + 10
    for i in range(start, start + 20):
        data[i] ^= 0xFF
    assert check_epub(bytes(data)).status == "REJECTED"
