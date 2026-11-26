"""QA — document ingestion/extraction (gateway `document_extractor`).

Section A: security & robustness controls (must keep passing).
Section B: fidelity defects (strict xfail, IDs referenced in QA_REPORT.md).
"""
import pytest
from qa_helpers import make_zip, docx, A_NS, X_NS



# ───────────────────────── A. controls ─────────────────────────
class TestRejectsHostileInput:
    def test_empty_file(self, extractor):
        with pytest.raises(ValueError):
            extractor.extract_document(b"", "a.txt")

    @pytest.mark.parametrize("name", ["a.exe", "noext", ".txt", "a.docx ", "x.tar.gz", "a.doc", "a.xls", "a.ppt"])
    def test_unsupported_or_malformed_names(self, extractor, name):
        with pytest.raises(ValueError):
            extractor.extract_document(b"hello", name)

    @pytest.mark.parametrize("name", ["a.pdf", "a.png", "a.docx", "a.rtf"])
    def test_magic_byte_mismatch(self, extractor, name):
        with pytest.raises(ValueError, match="does not match"):
            extractor.extract_document(b"just plain text, not that format", name)

    def test_zip_bomb_rejected_quickly(self, extractor):
        import time
        bomb = make_zip({"word/document.xml": b"0" * (160 * 1024 * 1024)})
        t = time.time()
        with pytest.raises(ValueError, match="safety limits"):
            extractor.extract_document(bomb, "bomb.docx")
        assert time.time() - t < 15

    def test_too_many_members(self, extractor):
        z = make_zip({f"f{i}.xml": "x" for i in range(3100)})
        with pytest.raises(ValueError, match="safety limits"):
            extractor.extract_document(z, "many.docx")

    def test_billion_laughs_xml(self, extractor):
        ents = '<!ENTITY a "aaaaaaaaaa">' + "".join(
            f'<!ENTITY {n} "' + f"&{p};" * 10 + '">' for p, n in zip("abcdef", "bcdefg"))
        raw = f'<?xml version="1.0"?><!DOCTYPE l [{ents}]><r>&g;</r>'.encode()
        with pytest.raises(ValueError, match="Invalid XML"):
            extractor.extract_document(raw, "a.xml")

    def test_corrupt_office_archive(self, extractor):
        with pytest.raises(ValueError):
            extractor.extract_document(b"PK\x03\x04garbage", "a.docx")

    def test_wrong_office_type_inside_docx(self, extractor):
        with pytest.raises(ValueError, match="Invalid DOCX"):
            extractor.extract_document(make_zip({"xl/workbook.xml": "<x/>"}), "a.docx")

    def test_invalid_json(self, extractor):
        with pytest.raises(ValueError, match="Invalid JSON"):
            extractor.extract_document(b"{nope", "a.json")

    def test_script_and_style_never_indexed(self, extractor):
        r = extractor.extract_document(
            b"<html><script>alert(1)</script><style>p{}</style><p>visible</p></html>", "a.html")
        assert "alert" not in r.text and "visible" in r.text

    def test_null_bytes_stripped(self, extractor):
        assert "\x00" not in extractor.extract_document(b"a\x00b", "a.txt").text


class TestEncodings:
    def test_utf8_bom(self, extractor):
        assert extractor.extract_document("\ufeffcafé".encode("utf-8"), "a.txt").text == "café"

    def test_utf16(self, extractor):
        assert extractor.extract_document("héllo wörld".encode("utf-16"), "a.txt").text == "héllo wörld"

    def test_cp1252_fallback(self, extractor):
        assert "€" in extractor.extract_document("price 5€".encode("cp1252"), "a.txt").text

    def test_csv_roundtrip(self, extractor):
        r = extractor.extract_document(b'name,city\n"Doe, J",Pune\n', "a.csv")
        assert "Doe, J | Pune" in r.text


# ───────────────────────── B. fidelity defects ─────────────────────────
class TestDocxFidelity:
    def test_runs_are_concatenated_without_spaces(self, extractor):
        r = extractor.extract_document(
            docx("<w:p><w:r><w:t>Inter</w:t></w:r><w:r><w:t>national travel</w:t></w:r></w:p>"), "a.docx")
        assert "International travel" in r.text

    def test_deleted_text_excluded(self, extractor):
        r = extractor.extract_document(docx(
            '<w:p><w:r><w:t>Notice is </w:t></w:r><w:del w:id="1"><w:r><w:delText>30</w:delText></w:r></w:del>'
            '<w:ins w:id="2"><w:r><w:t>60</w:t></w:r></w:ins><w:r><w:t> days</w:t></w:r></w:p>'), "a.docx")
        assert "30" not in r.text and "60" in r.text

    def test_table_stays_between_paragraphs(self, extractor):
        r = extractor.extract_document(docx(
            "<w:p><w:r><w:t>Intro</w:t></w:r></w:p>"
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>CELL</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
            "<w:p><w:r><w:t>Conclusion</w:t></w:r></w:p>"), "a.docx")
        assert r.text.index("Intro") < r.text.index("CELL") < r.text.index("Conclusion")

    def test_content_control_text_kept(self, extractor):
        r = extractor.extract_document(docx(
            "<w:p><w:r><w:t>Before</w:t></w:r></w:p>"
            "<w:sdt><w:sdtContent><w:p><w:r><w:t>CLAUSE</w:t></w:r></w:p></w:sdtContent></w:sdt>"), "a.docx")
        assert "CLAUSE" in r.text


class TestOtherFormats:
    def test_utf32(self, extractor):
        assert extractor.extract_document("hello world policy".encode("utf-32"), "a.txt").text == "hello world policy"

    def test_rtf_accents_and_font_table(self, extractor):
        rtf = rb"{\rtf1\ansi{\fonttbl{\f0 Times New Roman;}}\f0 Caf\'e9 policy}"
        t = extractor.extract_document(rtf, "a.rtf").text
        assert "Café" in t and "Times New Roman" not in t

    def test_pptx_notes_attributed_to_correct_slide(self, extractor):
        files = {f"ppt/slides/slide{i}.xml": f"<p {A_NS}><a:t>body {i}</a:t></p>" for i in range(1, 13)}
        files["ppt/notesSlides/notesSlide2.xml"] = f"<p {A_NS}><a:t>NOTE-2</a:t></p>"
        files["ppt/notesSlides/notesSlide11.xml"] = f"<p {A_NS}><a:t>NOTE-11</a:t></p>"
        segs = extractor.extract_document(make_zip(files), "a.pptx").segments
        notes = {s["text"].split("]")[1].strip(): s["metadata"]["slide"] for s in segs if "notes" in s["text"]}
        assert notes == {"NOTE-2": 2, "NOTE-11": 11}

    def test_xlsx_rich_shared_string(self, extractor):
        x = make_zip({
            "xl/workbook.xml": f'<workbook {X_NS}><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>',
            "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>',
            "xl/sharedStrings.xml": f"<sst {X_NS}><si><r><t>Rev</t></r><r><t>enue</t></r></si></sst>",
            "xl/worksheets/sheet1.xml": f'<worksheet {X_NS}><sheetData><row><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>',
        })
        assert "Revenue" in extractor.extract_document(x, "a.xlsx").text

    def test_eml_html_and_attachment(self, extractor):
        eml = (b"From: a@b.com\r\nTo: c@d.com\r\nSubject: Hi\r\nMIME-Version: 1.0\r\n"
               b"Content-Type: multipart/mixed; boundary=B\r\n\r\n"
               b"--B\r\nContent-Type: text/html\r\n\r\n<html><style>p{}</style><p>Hello <b>team</b></p></html>\r\n"
               b"--B\r\nContent-Type: text/plain\r\nContent-Disposition: attachment; filename=s.txt\r\n\r\nATTACH\r\n--B--\r\n")
        t = extractor.extract_document(eml, "a.eml").text
        assert "<p>" not in t and "ATTACH" not in t

    def test_csv_huge_field_is_clean_error(self, extractor):
        with pytest.raises(ValueError):
            extractor.extract_document(("a,b\n" + "x" * 200000 + ",1\n").encode(), "a.csv")
