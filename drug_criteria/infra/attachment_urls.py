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
PDF_REVISION_END = re.compile(rb"(?m)^startxref[ \t]*[\r\n]+[ \t]*([0-9]+)[ \t]*[\r\n]+%%EOF[ \t]*(?=[\r\n]|$)")
PDF_LINEARIZED_HEADER = re.compile(
    rb"\A%PDF-[^\r\n]+[\r\n]+(?:%[^\r\n]+[\r\n]+)?"
    rb"[0-9]+\s+0\s+obj\s*<<\s*/Linearized\s+1\b[^<>]*?/L\s+([0-9]+)\b[^<>]*>>\s*endobj\s*"
)
PDF_IMAGE_FILTERS = {"/DCTDecode", "/DCT", "/JPXDecode", "/CCITTFaxDecode", "/CCF", "/JBIG2Decode"}
ZIP_SIGNATURES = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
CREDENTIAL_ENCODINGS = ("utf-8", "utf-16-le", "utf-16-be")
MAX_CONTAINER_DEPTH = 3


class AttachmentCredentialError(ValueError):
    pass


def credential_spellings():
    for key, value in os.environ.items():
        if key.casefold() not in CREDENTIAL_QUERY_KEYS or not value:
            continue
        decoded = unquote(value)
        spellings = {value, decoded}
        for raw in {value, decoded}:
            encoded = {quote(raw, safe=""), quote_plus(raw, safe="")}
            spellings.update(encoded)
            spellings.update(re.sub(r"%[0-9A-F]{2}", lambda match: match[0].lower(), form) for form in encoded)
        yield value, spellings


def credential_bytes():
    anywhere = set()
    assigned = set()
    for value, spellings in credential_spellings():
        (anywhere if len(value) >= 16 else assigned).update(spellings)

    patterns = {spelling.encode(codec) for spelling in anywhere for codec in CREDENTIAL_ENCODINGS}
    assignments = []
    if assigned:
        keys = sorted(CREDENTIAL_QUERY_KEYS)
        delimiters = ("&\"'<# \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\xa0\u1680"
                      "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
                      "\u2028\u2029\u202f\u205f\u3000")
        for codec in CREDENTIAL_ENCODINGS:
            def alternatives(forms):
                return b"|".join(re.escape(form.encode(codec)) for form in forms)

            word = b"[a-zA-Z0-9_]"
            if codec == "utf-16-le":
                word += b"\0"
            elif codec == "utf-16-be":
                word = b"\0" + word
            assignments.append(re.compile(
                b"(?<!" + word + b")(?i:" + alternatives(keys) + b")(?i:"
                + alternatives(("=", "%3D")) + b")(?:" + alternatives(sorted(assigned))
                + b")(?=" + alternatives(delimiters) + rb"|\Z)"
            ))
    return patterns, assignments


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
        for page in pdf.pages:
            yield page.extract_text().encode()


def pdf_chunks(payload):
    yield from pdf_revision_chunks(payload)
    earlier = list(PDF_REVISION_END.finditer(payload))[:-1]
    header = PDF_LINEARIZED_HEADER.match(payload[:1024])
    if earlier and header and int(header[1]) == len(payload) and earlier[0][1] == b"0":
        stub = payload[header.end():earlier[0].start()]
        if stub.startswith(b"xref") and not re.search(rb"\b(?:obj|stream)\b", stub):
            earlier = earlier[1:]
    for match in earlier:
        yield from pdf_revision_chunks(payload[:match.end()])


def zip_chunks(payload, inspect):
    with ZipFile(BytesIO(payload)) as archive:
        for member in archive.infolist():
            inspect(member.filename.encode())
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
    anywhere, assignments = patterns

    def inspect(data):
        if any(pattern in data for pattern in anywhere) or any(pattern.search(data) for pattern in assignments):
            raise AttachmentCredentialError("첨부파일에 설정된 인증정보가 포함되어 있습니다")

    def scan(data, depth):
        inspect(data)
        if data.startswith(b"%PDF-"):
            kind, chunks = "PDF", pdf_chunks
        elif data.startswith(ZIP_SIGNATURES):
            kind, chunks = "ZIP", lambda payload: zip_chunks(payload, inspect)
        elif data.startswith(OLE_SIGNATURE):
            kind, chunks = "OLE", hwp_streams
        else:
            return
        try:
            for chunk in chunks(data):
                if depth < MAX_CONTAINER_DEPTH and kind in {"ZIP", "OLE"}:
                    scan(chunk, depth + 1)
                else:
                    inspect(chunk)
        except AttachmentCredentialError:
            raise
        except Exception:
            raise ValueError(f"{kind} 첨부파일을 읽거나 압축 해제할 수 없습니다") from None

    scan(payload, 0)


def validate_attachment_file(path):
    try:
        payload = path.read_bytes()
    except OSError:
        raise ValueError("첨부파일을 읽을 수 없습니다") from None
    validate_attachment_urls(payload)
