"""Helpers for QA tests (kept out of conftest.py to avoid module-name clashes)."""
import io, zipfile


def make_zip(files: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A_NS = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
X_NS = ('xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')


def docx(body: str) -> bytes:
    return make_zip({
        "[Content_Types].xml": "<Types/>",
        "word/document.xml": f"<w:document {W_NS}><w:body>{body}</w:body></w:document>",
    })
