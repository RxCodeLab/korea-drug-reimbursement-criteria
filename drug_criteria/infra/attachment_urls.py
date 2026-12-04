import re
from io import BytesIO
from zipfile import BadZipFile, ZipFile
from zlib import decompress, error as ZlibError

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from drug_criteria.infra.common import validate_credential_urls


NON_URL_TEXT = re.compile(r"[^\x20-\x7e\t\n\r]+")
OLE_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")


def validate_binary_text(payload):
    validate_credential_urls(NON_URL_TEXT.sub(" ", payload.decode("ascii", errors="replace")))
    for codec in ("utf-16-le", "utf-16-be"):
        for offset in (0, 1):
            decoded = payload[offset:].decode(codec, errors="replace")
            validate_credential_urls(NON_URL_TEXT.sub(" ", decoded))


def pdf_urls(payload):
    try:
        pdf = PdfReader(BytesIO(payload))
        for page in pdf.pages:
            annotations = page["/Annots"] if "/Annots" in page else ()
            for reference in annotations:
                annotation = reference.get_object()
                action = annotation.get("/A")
                if action is not None:
                    uri = action.get_object().get("/URI")
                    if uri is not None:
                        uri = uri.get_object()
                        if isinstance(uri, bytes):
                            validate_binary_text(uri)
                        else:
                            validate_credential_urls(uri, direct=True)
            validate_credential_urls(page.extract_text() or "")
    except (PdfReadError, OSError) as exc:
        raise ValueError("PDF 첨부의 URL을 검사할 수 없습니다") from exc


def zip_urls(payload):
    try:
        with ZipFile(BytesIO(payload)) as archive:
            for member in archive.infolist():
                validate_credential_urls(member.filename)
                if not member.is_dir():
                    validate_binary_text(archive.read(member))
    except (BadZipFile, RuntimeError, OSError, ZlibError) as exc:
        raise ValueError("압축 첨부의 URL을 검사할 수 없습니다") from exc


def hwp_streams(payload):
    from olefile import OleFileIO

    try:
        with OleFileIO(BytesIO(payload)) as document:
            for name in document.listdir():
                with document.openstream(name) as stream:
                    raw = stream.read()
                yield raw
                try:
                    yield decompress(raw, -15)
                except ZlibError:
                    continue
    except OSError:
        return


def validate_attachment_urls(payload):
    validate_binary_text(payload)
    if payload.startswith(b"%PDF-"):
        pdf_urls(payload)
    elif payload.startswith(b"PK"):
        zip_urls(payload)
    elif payload.startswith(OLE_SIGNATURE):
        for stream in hwp_streams(payload):
            validate_binary_text(stream)
