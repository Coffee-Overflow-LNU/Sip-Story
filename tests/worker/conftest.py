import io
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "worker"))

CONTAINER = b"""<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="id">sip-story-test</dc:identifier>
    <dc:title>Тіні забутих предків</dc:title>
    <dc:creator>Михайло Коцюбинський</dc:creator>
    <dc:language>uk</dc:language>
  </metadata>
  <manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c1"/></spine>
</package>""".encode()


def build_epub(entries=None, mimetype_first=True, mimetype=b"application/epub+zip"):
    """Збирає EPUB у пам'яті. entries: додаткові або замінні файли {ім'я: байти}."""
    files = {"META-INF/container.xml": CONTAINER, "OEBPS/content.opf": OPF,
             "OEBPS/c1.xhtml": b"<html><body><p>Hello</p></body></html>"}
    files.update(entries or {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if mimetype_first:
            zf.writestr(zipfile.ZipInfo("mimetype"), mimetype, compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            if data is not None:
                zf.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        if not mimetype_first:
            zf.writestr("mimetype", mimetype)
    return buf.getvalue()


@pytest.fixture
def epub_factory():
    return build_epub
