import os
import re
from io import BytesIO
from struct import unpack_from
from urllib.parse import quote, quote_plus, unquote
from zipfile import ZipFile
from zlib import decompress, decompressobj

from pypdf import PdfReader
from pypdf.generic import EncodedStreamObject, IndirectObject, NameObject, NullObject, StreamObject, TextStringObject

from drug_criteria.infra.common import CREDENTIAL_QUERY_KEYS


OLE_SIGNATURE = bytes.fromhex("d0cf11e0a1b11ae1")
PDF_REVISION_END = re.compile(rb"(?m)^startxref[ \t]*[\r\n]+[ \t]*[0-9]+[ \t]*[\r\n]+%%EOF[ \t]*(?=[\r\n]|$)")
PDF_IMAGE_FILTERS = {"/DCTDecode", "/DCT", "/JPXDecode", "/CCITTFaxDecode", "/CCF", "/JBIG2Decode"}


class AttachmentCredentialError(ValueError):
    pass


def credential_bytes():
    patterns = set()
    for key, value in os.environ.items():
        if key.casefold() not in CREDENTIAL_QUERY_KEYS or not value:
            continue
        for raw in {value, unquote(value)}:
            encoded = {quote(raw, safe=""), quote_plus(raw, safe="")}
            spellings = {raw, *encoded, *(re.sub(r"%[0-9A-F]{2}", lambda match: match[0].lower(), value)
                                          for value in encoded)}
            patterns.update(spelling.encode(codec) for spelling in spellings for codec in ("utf-8", "utf-16-le"))
    return patterns


def pdf_stream_chunks(stream):
    filters = stream.get("/Filter", ())
    if isinstance(filters, IndirectObject):
        filters = filters.get_object()
    if isinstance(filters, str):
        filters = [filters]
    params = stream.get("/DecodeParms", NullObject())
    if isinstance(params, IndirectObject):
        params = params.get_object()
    if not isinstance(params, list):
        params = [params] * len(filters)

    data = stream._data
    for name, options in zip(filters, params, strict=True):
        if name in {"/FlateDecode", "/Fl"}:
            decoder = decompressobj()
            decoder.decompress(data, max_length=75_000_001)
            if not decoder.eof:
                raise ValueError
        stage = EncodedStreamObject()
        stage._data = data
        stage[NameObject("/Filter")] = name
        stage[NameObject("/DecodeParms")] = options.get_object()
        if "/Height" in stream:
            stage[NameObject("/Height")] = stream["/Height"]
        data = stage.get_data()
        yield data
        if name in PDF_IMAGE_FILTERS:
            from PIL import Image

            with Image.open(BytesIO(data)) as image:
                yield image.tobytes()
    if not filters:
        yield data


def pdf_revision_chunks(payload):
    with PdfReader(BytesIO(payload), strict=True) as pdf:
        references = [IndirectObject(number, generation, pdf)
                      for generation, index in pdf.xref.items()
                      for number in index if number and not pdf.xref_free_entry.get(generation, {}).get(number)
                      and generation != 65535]
        references.extend(IndirectObject(number, 0, pdf) for number in pdf.xref_objStm)
        objects = [pdf.trailer, *(reference.get_object() for reference in references)]
        while objects:
            obj = objects.pop()
            if isinstance(obj, StreamObject):
                yield from pdf_stream_chunks(obj)
            if isinstance(obj, dict):
                objects.extend(obj.keys())
                objects.extend(obj.values())
            elif isinstance(obj, list):
                objects.extend(obj)
            elif isinstance(obj, TextStringObject):
                yield obj.original_bytes
                yield obj.encode()
            elif isinstance(obj, bytes):
                yield obj
            elif isinstance(obj, NameObject):
                yield obj.encode()


def pdf_chunks(payload):
    yield from pdf_revision_chunks(payload)
    for match in list(PDF_REVISION_END.finditer(payload))[:-1]:
        yield from pdf_revision_chunks(payload[:match.end()])


def zip_chunks(payload):
    with ZipFile(BytesIO(payload)) as archive:
        for member in archive.infolist():
            yield member.filename.encode()
            yield archive.read(member)


def hwp_bin_compression(doc_info):
    flags_by_name = {}
    offset = 0
    while offset < len(doc_info):
        header, = unpack_from("<I", doc_info, offset)
        offset += 4
        size = header >> 20
        if size == 0xFFF:
            size, = unpack_from("<I", doc_info, offset)
            offset += 4
        if offset + size > len(doc_info):
            raise ValueError
        if header & 0x3FF == 18:
            flags, = unpack_from("<H", doc_info, offset)
            if flags & 0xF in {1, 2}:
                identifier, = unpack_from("<H", doc_info, offset + 2)
                flags_by_name[f"BIN{identifier:04X}"] = (flags >> 4) & 3
        offset += size
    return flags_by_name


def hwp_streams(payload):
    from olefile import DEFECT_INCORRECT, OleFileIO

    with OleFileIO(BytesIO(payload), raise_defects=DEFECT_INCORRECT) as document:
        def read(name):
            with document.openstream(name) as stream:
                data = stream.read()
            if len(data) != document.get_size(name):
                raise ValueError
            return data

        flags = 0
        is_hwp = document.exists("FileHeader")
        bin_compression = {}
        if is_hwp:
            header = read("FileHeader")
            if not header.startswith(b"HWP Document File"):
                raise ValueError
            flags, = unpack_from("<I", header, 36)
            if flags & 6:
                raise ValueError
            doc_info = read("DocInfo")
            if flags & 1:
                doc_info = decompress(doc_info, -15)
                yield doc_info
            bin_compression = hwp_bin_compression(doc_info)

        for name in document.listdir():
            raw = read(name)
            yield raw
            if name[0] == "BinData" and is_hwp:
                mode = bin_compression.get(name[-1].partition(".")[0].upper(), 0)
                if mode == 1 or (mode == 0 and flags & 1):
                    yield decompress(raw, -15)
            elif flags & 1 and name[0] in {"BodyText", "Scripts", "ViewText"}:
                yield decompress(raw, -15)


def validate_attachment_urls(payload, *, patterns=None):
    if patterns is None:
        patterns = credential_bytes()

    def inspect(data):
        if any(pattern in data for pattern in patterns):
            raise AttachmentCredentialError("첨부파일에 설정된 인증정보가 포함되어 있습니다")

    inspect(payload)
    if payload.startswith(b"%PDF-"):
        kind, chunks = "PDF", pdf_chunks
    elif payload.startswith(b"PK"):
        kind, chunks = "ZIP", zip_chunks
    elif payload.startswith(OLE_SIGNATURE):
        kind, chunks = "OLE", hwp_streams
    else:
        return
    try:
        for data in chunks(payload):
            inspect(data)
    except AttachmentCredentialError:
        raise
    except Exception:
        raise ValueError(f"{kind} 첨부파일을 읽거나 압축 해제할 수 없습니다") from None


def validate_attachment_file(path):
    try:
        payload = path.read_bytes()
    except OSError:
        raise ValueError("첨부파일을 읽을 수 없습니다") from None
    validate_attachment_urls(payload)
