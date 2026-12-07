"""
tests/test_rag_hybrid_and_parsers.py — Tests unitaires Issue #14
=================================================================
Couvre :
  1. Parseurs multi-formats (`api/services/document_parsers.py`) :
     .pdf, .docx, .xlsx, .xml, .json, .csv, .md, .txt + replis stdlib + mocks optionnels.
  2. Intégration CLI `scripts/ingest_corpus.py --docs` sur un corpus hétérogène.
  3. RAG hybride SQLite (`api/services/rag_store.py`) :
     FTS5/BM25 sûr sur ponctuation française, fusion RRF (k=60), batching embeddings,
     préfixes LightOn `mDenseOn`, reranker TEI / `mLateOn`, garde `sqlite_vec`.
  4. Vérificateur déterministe de citations (`api/services/citation_verifier.py`)
     et route REST `POST /api/v2/rag/verify-citations`.
"""

from __future__ import annotations

import json
import os
import sys
import types
import zipfile
import zlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from api.index import app
from api.services.citation_verifier import (
    STATUS_HALLUCINATED,
    STATUS_INSUFFICIENT_SOURCE,
    STATUS_VERIFIED,
    STATUS_WRONG_ATTRIBUTION,
    normalize_for_citation_match,
    verify_citation,
    verify_citations,
    verify_rag_answer_citations,
)
from api.services.document_parsers import (
    SUPPORTED_DOCUMENT_EXTENSIONS,
    compute_file_hash,
    parse_csv_file,
    parse_document,
    parse_docx_file,
    parse_json_file,
    parse_pdf_file,
    parse_text_file,
    parse_xlsx_file,
    parse_xml_file,
)
from api.services.rag_store import PersistentRAGStore
from scripts.ingest_corpus import build_parser, ingest_docs_path


def _create_minimal_docx(target: Path) -> None:
    document_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>Titre I Dispositions financières</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>Article 40</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>Les amendements augmentant une charge publique sont irrecevables.</w:t></w:r>
    </w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>Critère</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>Gage tabac accepté</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>"""
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("word/document.xml", document_xml.encode("utf-8"))


def _create_minimal_xlsx(target: Path) -> None:
    shared_strings = """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">
  <si><t>regle_id</t></si>
  <si><t>article_ref</t></si>
  <si><t>description</t></si>
  <si><t>Un amendement sans lien avec le texte constitue un cavalier législatif.</t></si>
</sst>"""
    workbook = """<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Irrecevabilites" sheetId="1" r:id="rId1"/>
  </sheets>
</workbook>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Target="worksheets/sheet1.xml"/>
</Relationships>"""
    sheet1 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="s"><v>1</v></c>
      <c r="C1" t="s"><v>2</v></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>R-45</t></is></c>
      <c r="B2" t="inlineStr"><is><t>Article 45</t></is></c>
      <c r="C2" t="s"><v>3</v></c>
    </row>
  </sheetData>
</worksheet>"""
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("xl/sharedStrings.xml", shared_strings.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", rels.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet1.encode("utf-8"))


def _create_simple_pdf(target: Path, pages_streams: list[bytes], compress: bool = False) -> None:
    chunks: list[bytes] = [b"%PDF-1.4\n"]
    for idx, st in enumerate(pages_streams, start=1):
        if compress:
            payload = zlib.compress(st)
            header = f"{idx} 0 obj\n<< /Length {len(payload)} /Filter /FlateDecode >>\nstream\n".encode("ascii")
        else:
            payload = st
            header = f"{idx} 0 obj\n<< /Length {len(payload)} >>\nstream\n".encode("ascii")
        chunks.append(header + payload + b"\nendstream\nendobj\n")
    chunks.append(b"%%EOF\n")
    target.write_bytes(b"".join(chunks))


# ══════════════════════════════════════════════════════════════════════════
# 1. PARSEURS MULTI-FORMATS
# ══════════════════════════════════════════════════════════════════════════

def test_supported_extensions_and_legal_hierarchy_chunking(tmp_path: Path):
    assert SUPPORTED_DOCUMENT_EXTENSIONS == {
        ".pdf", ".docx", ".xlsx", ".xml", ".json", ".csv", ".md", ".txt"
    }
    md_file = tmp_path / "code_budget.md"
    md_file.write_text(
        "# Titre I : Finances publiques\n"
        "## Chapitre 1 : Recevabilité\n"
        "Article 40\n"
        "Alinéa 1. Toute création de charge publique doit être gagée.\n\n"
        "Alinéa 2. Le gage sur les tabacs est recevable en loi de finances.\n",
        encoding="utf-8",
    )
    chunks = parse_text_file(md_file, max_chars=250)
    assert len(chunks) >= 2
    f_hash = compute_file_hash(md_file)
    for ch in chunks:
        assert ch["file_hash"] == f_hash
        assert ch["needs_ocr"] is False
        assert "Titre I" in ch["section_path"]
        assert "Article 40" in ch["article_ref"]


def test_parse_csv_and_json(tmp_path: Path):
    csv_file = tmp_path / "regles_semi.csv"
    csv_file.write_text(
        "regle_id;article_ref;categorie;description\n"
        "R-101;Article 40;Finances;Une perte de recettes sans compensation est irrecevable.\n",
        encoding="utf-8",
    )
    csv_chunks = parse_csv_file(csv_file)
    assert len(csv_chunks) == 1
    assert csv_chunks[0]["regle_id"] == "R-101"
    assert csv_chunks[0]["article_ref"] == "Article 40"
    assert csv_chunks[0]["section_path"] == "Finances"
    assert "irrecevable" in csv_chunks[0]["chunk_text"]

    json_file = tmp_path / "directive.json"
    json_file.write_text(
        json.dumps({
            "doc_id": "32024L0001",
            "titre": "Directive Test JSON",
            "articles": {
                "Article 3": "Les États membres assurent la transparence des algorithmes publics."
            },
        }),
        encoding="utf-8",
    )
    json_chunks = parse_json_file(json_file)
    assert len(json_chunks) == 1
    assert json_chunks[0]["doc_id"] == "32024L0001"
    assert json_chunks[0]["article_ref"] == "Article 3"


def test_parse_xml_legifrance_and_an_opendata(tmp_path: Path):
    an_xml = tmp_path / "amendement_an.xml"
    an_xml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<amendement>
  <uid>AMANR5L17-999</uid>
  <identification><numeroLong>CD42</numeroLong></identification>
  <pointeurFragmentTexte><division><titre>Article 2</titre></division></pointeurFragmentTexte>
  <corps><contenuAuteur>
    <dispositif>&lt;p&gt;Substituer aux mots : « deux ans » les mots : « cinq ans ».&lt;/p&gt;</dispositif>
    <exposeSommaire>&lt;p&gt;Allongement du délai de mise en conformité.&lt;/p&gt;</exposeSommaire>
  </contenuAuteur></corps>
</amendement>""",
        encoding="utf-8",
    )
    an_chunks = parse_xml_file(an_xml)
    assert len(an_chunks) == 1
    assert an_chunks[0]["doc_id"] == "AMANR5L17-999"
    assert an_chunks[0]["regle_id"] == "CD42"
    assert "deux ans" in an_chunks[0]["chunk_text"]

    leg_xml = tmp_path / "legifrance.xml"
    leg_xml.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<TEXTELR>
  <TITRE>Loi relative à la souveraineté numérique</TITRE>
  <ARTICLE num="1er">
    <CONTENU>
      <ALINEA num="1">Les données publiques sont hébergées sur un cloud souverain.</ALINEA>
      <ALINEA num="2">Un audit annuel de sécurité est obligatoire.</ALINEA>
    </CONTENU>
  </ARTICLE>
</TEXTELR>""",
        encoding="utf-8",
    )
    leg_chunks = parse_xml_file(leg_xml)
    assert len(leg_chunks) == 2
    assert leg_chunks[0]["article_ref"] == "Article 1er"
    assert leg_chunks[0]["alinea_ref"] == "Alinéa 1"
    assert "cloud souverain" in leg_chunks[0]["chunk_text"]


def test_parse_docx_stdlib_and_optional_mock(tmp_path: Path, monkeypatch):
    docx_file = tmp_path / "note_juridique.docx"
    _create_minimal_docx(docx_file)

    chunks = parse_docx_file(docx_file)
    assert len(chunks) >= 1
    joined = " ".join(c["chunk_text"] for c in chunks)
    assert "irrecevables" in joined
    assert "Gage tabac accepté" in joined
    assert any("Article 40" in c["section_path"] for c in chunks)

    # Test chemin optionnel `import docx` via module factice
    fake_docx = types.ModuleType("docx")

    class _FakeStyle:
        name = "Heading 1"

    class _FakePara:
        def __init__(self, text, style=None):
            self.text = text
            self.style = style

    class _FakeDoc:
        paragraphs = [
            _FakePara("Article 99", _FakeStyle()),
            _FakePara("Contenu extrait via python-docx mock."),
        ]
        tables = []

    fake_docx.Document = lambda path: _FakeDoc()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "docx", fake_docx)
    mocked_chunks = parse_docx_file(docx_file)
    assert any("python-docx mock" in c["chunk_text"] for c in mocked_chunks)


def test_parse_xlsx_stdlib_and_optional_mock(tmp_path: Path, monkeypatch):
    xlsx_file = tmp_path / "catalogue.xlsx"
    _create_minimal_xlsx(xlsx_file)

    chunks = parse_xlsx_file(xlsx_file)
    assert len(chunks) == 1
    assert chunks[0]["section_path"] == "Irrecevabilites"
    assert chunks[0]["regle_id"] == "R-45"
    assert chunks[0]["article_ref"] == "Article 45"
    assert "cavalier législatif" in chunks[0]["chunk_text"]

    # Test chemin optionnel `import openpyxl` via module factice
    fake_openpyxl = types.ModuleType("openpyxl")

    class _FakeSheet:
        def iter_rows(self, values_only=True):
            return [
                ("rule_id", "article_ref", "description"),
                ("R-MOCK", "Art. 1", "Règle chargée via openpyxl mock."),
            ]

    class _FakeWB:
        sheetnames = ["ReglesMock"]

        def __getitem__(self, name):
            return _FakeSheet()

        def close(self):
            pass

    fake_openpyxl.load_workbook = lambda *a, **kw: _FakeWB()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openpyxl", fake_openpyxl)
    mocked_chunks = parse_xlsx_file(xlsx_file)
    assert len(mocked_chunks) == 1
    assert mocked_chunks[0]["regle_id"] == "R-MOCK"
    assert "openpyxl mock" in mocked_chunks[0]["chunk_text"]


def test_parse_pdf_pure_python_ocr_and_optional_mock(tmp_path: Path, monkeypatch):
    # 1. PDF texte simple (Tj + TJ + FlateDecode)
    pdf_ok = tmp_path / "rapport.pdf"
    p1 = (
        b"BT /F1 12 Tf (Article 18 : Les pouvoirs adjudicateurs respectent l'egalite de traitement et la transparence.) Tj ET"
    )
    p2 = b"BT /F1 12 Tf [(Page 2 : ) (Le delai de transposition de la directive europeenne est fixe a vingt-quatre mois.)] TJ ET"
    _create_simple_pdf(pdf_ok, [p1, p2], compress=True)

    chunks = parse_pdf_file(pdf_ok)
    assert len(chunks) == 2
    assert chunks[0]["page_num"] == 1
    assert chunks[0]["needs_ocr"] is False
    assert "pouvoirs adjudicateurs" in chunks[0]["chunk_text"]
    assert chunks[1]["page_num"] == 2
    assert chunks[1]["needs_ocr"] is False
    assert "transposition" in chunks[1]["chunk_text"]

    # 2. PDF scanné (< 50 caractères sur la page -> needs_ocr=True)
    pdf_scan = tmp_path / "scan.pdf"
    _create_simple_pdf(pdf_scan, [b"BT /F1 12 Tf (Scan p1) Tj ET"], compress=False)
    scan_chunks = parse_pdf_file(pdf_scan)
    assert len(scan_chunks) == 1
    assert scan_chunks[0]["needs_ocr"] is True
    assert scan_chunks[0]["page_num"] == 1

    # 3. Flux binaire non décodable sans pypdf -> erreur explicite
    pdf_bin = tmp_path / "binaire_opaque.pdf"
    pdf_bin.write_bytes(
        b"%PDF-1.4\n1 0 obj\n<< /Length 16 /Filter /LZWDecode >>\nstream\n\x80\x01\xfe\xff\x00\x99\xaa\xbb\nendstream\nendobj\n%%EOF\n"
    )
    with pytest.raises(ValueError, match="pypdf"):
        parse_pdf_file(pdf_bin)

    # 4. Chemin optionnel `import pypdf` via module factice
    fake_pypdf = types.ModuleType("pypdf")

    class _FakePage:
        def __init__(self, txt):
            self._txt = txt

        def extract_text(self):
            return self._txt

    class _FakeReader:
        def __init__(self, path):
            self.pages = [_FakePage("Texte extrait via pypdf mock suffisamment long pour ne pas nécessiter d'OCR.")]

    fake_pypdf.PdfReader = _FakeReader  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pypdf", fake_pypdf)
    mocked_chunks = parse_pdf_file(pdf_ok)
    assert any("pypdf mock" in c["chunk_text"] for c in mocked_chunks)


def test_parse_document_dispatch_and_cli_ingest_multiformat(tmp_path: Path):
    corpus_dir = tmp_path / "corpus_multi"
    corpus_dir.mkdir()

    (corpus_dir / "note.txt").write_text(
        "Article 1er\nLa souveraineté parlementaire impose la traçabilité des amendements.\n",
        encoding="utf-8",
    )
    (corpus_dir / "tableau.csv").write_text(
        "regle_id,article_ref,description\nR-CSV,Art. 40,Interdiction de créer une charge sans gage.\n",
        encoding="utf-8",
    )
    _create_minimal_docx(corpus_dir / "doctrine.docx")
    _create_minimal_xlsx(corpus_dir / "matrice.xlsx")
    _create_simple_pdf(
        corpus_dir / "directive.pdf",
        [b"BT /F1 12 Tf (Article 9 : Accuse de reception sous sept jours pour tout signalement interne.) Tj ET"],
    )

    bad_file = tmp_path / "archive.bin"
    bad_file.write_bytes(b"123")
    with pytest.raises(ValueError, match="non support"):
        parse_document(bad_file)

    store = PersistentRAGStore(db_path=tmp_path / "multi_rag.db")
    inserted = ingest_docs_path(corpus_dir, store)
    assert inserted >= 5

    res = store.query_rag("cavalier législatif article 45", min_score=0.45)
    assert res["status"] == "ok"
    assert any("cavalier" in r["chunk_text"].lower() for r in res["results"])

    help_text = build_parser().format_help()
    for ext in (".pdf", ".docx", ".xlsx", ".xml"):
        assert ext in help_text


# ══════════════════════════════════════════════════════════════════════════
# 2. RAG HYBRIDE SQLITE : FTS5 + RRF + BATCHING + LIGHTON + RERANKER
# ══════════════════════════════════════════════════════════════════════════

def test_rag_fts5_safe_query_french_punctuation_and_rrf_fusion(tmp_path: Path, monkeypatch):
    store = PersistentRAGStore(db_path=tmp_path / "hybrid_rrf.db")

    # Chunk 1 : fort score vectoriel, mais ne contient pas les mots FTS5 de la requête
    store.ingest_chunk(
        doc_id="DOC-VEC-ONLY",
        titre="Note générale",
        article_ref="Article 1",
        chunk_text="Dispositions générales relatives à l'organisation administrative.",
        embedding=[0.90, 0.43, 0.0],
    )
    # Chunk 2 : présent en FTS5/BM25 ET bon vecteur -> RRF doit le promouvoir en #1
    store.ingest_chunk(
        doc_id="DOC-HYBRID",
        titre="Protection des lanceurs d'alerte",
        article_ref="Article 19",
        chunk_text="Interdiction formelle de représailles contre l'auteur d'un signalement interne.",
        embedding=[0.85, 0.52, 0.0],
    )

    monkeypatch.setattr(store, "fetch_local_embedding", lambda text, timeout=2.0: [0.95, 0.30, 0.0])

    # Requête chargée de ponctuation française et mots-clés FTS5 (`AND`, `?`, `«»`, `'`, `-`)
    res = store.query_rag(
        "« Représailles » et signalement interne ? (AND / NOT — lanceurs d'alerte !)",
        top_k=2,
        min_score=0.45,
        try_remote_embedding=True,
    )
    assert res["status"] == "ok"
    assert len(res["results"]) == 2
    assert res["results"][0]["doc_id"] == "DOC-HYBRID"
    assert res["results"][0]["fts_rank"] == 1
    assert res["results"][0]["rrf_score"] > res["results"][1]["rrf_score"]
    assert 0.0 <= res["results"][0]["score"] <= 1.0


def test_rag_embedding_batching_and_lighton_mdenseon_prefixes(tmp_path: Path, monkeypatch):
    import api.services.rag_store as rs

    store = PersistentRAGStore(
        db_path=tmp_path / "batch_mdenseon.db",
        embedding_endpoint="http://127.0.0.1:1234/v1",
        embedding_model="lightonai/mDenseOn-v1",
    )

    captured_calls: list[dict] = []
    client_instances = 0

    class _FakeResp:
        status_code = 200

        def __init__(self, count: int):
            self._count = count

        def json(self):
            return {
                "data": [
                    {"index": i, "embedding": [1.0, float(i)]}
                    for i in range(self._count)
                ]
            }

    class _FakeClient:
        def __init__(self, timeout=5.0):
            nonlocal client_instances
            client_instances += 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured_calls.append({"url": url, "json": json})
            inp = json["input"]
            n = len(inp) if isinstance(inp, list) else 1
            return _FakeResp(n)

    monkeypatch.setattr(rs.httpx, "Client", _FakeClient)

    vecs = store.fetch_local_embeddings_batch(
        ["Texte un", "Texte deux", "Texte trois", "Texte quatre", "Texte cinq"],
        is_query=False,
        batch_size=2,
    )
    assert len(vecs) == 5
    assert client_instances == 1
    assert len(captured_calls) == 3  # 2 + 2 + 1
    assert captured_calls[0]["json"]["input"][0].startswith("document: ")

    q_vec = store.fetch_local_embeddings_batch(["ma question"], is_query=True, batch_size=2)
    assert len(q_vec) == 1
    assert captured_calls[-1]["json"]["input"].startswith("query: ")


def test_rag_reranker_tei_and_mlateon_formats(tmp_path: Path, monkeypatch):
    import api.services.rag_store as rs

    store = PersistentRAGStore(db_path=tmp_path / "rerank.db")
    candidates = [
        {"doc_id": "D1", "chunk_text": "Premier texte moins pertinent.", "score": 0.8},
        {"doc_id": "D2", "chunk_text": "Deuxième texte hautement pertinent.", "score": 0.6},
    ]

    # 1. Désactivé silencieusement sans variable d'env
    monkeypatch.delenv("BOURBON_RERANKER_ENDPOINT", raising=False)
    assert store.rerank_candidates("pertinent", candidates) == candidates

    # 2. Format TEI liste `[{"index", "score"}]`
    monkeypatch.setenv("BOURBON_RERANKER_ENDPOINT", "http://127.0.0.1:8080")
    monkeypatch.setenv("BOURBON_RERANKER_MODEL", "lightonai/mLateOn")

    class _FakeRespList:
        status_code = 200

        def json(self):
            return [{"index": 1, "score": 0.99}, {"index": 0, "score": 0.12}]

    class _FakeClient:
        def __init__(self, timeout=3.0):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            assert url.endswith("/rerank")
            assert json["model"] == "lightonai/mLateOn"
            return _FakeRespList()

    monkeypatch.setattr(rs.httpx, "Client", _FakeClient)
    reranked = store.rerank_candidates("pertinent", candidates)
    assert reranked[0]["doc_id"] == "D2"
    assert reranked[0]["rerank_score"] == 0.99

    # 3. Format dict `{"results": [{"index", "relevance_score"}]}`
    class _FakeRespDict:
        status_code = 200

        def json(self):
            return {"results": [{"index": 0, "relevance_score": 0.95}, {"index": 1, "relevance_score": 0.25}]}

    _FakeClient.post = lambda self, url, headers=None, json=None: _FakeRespDict()  # type: ignore[method-assign]
    reranked_dict = store.rerank_candidates("pertinent", candidates)
    assert reranked_dict[0]["doc_id"] == "D1"
    assert reranked_dict[0]["rerank_score"] == 0.95


def test_sqlite_vec_lazy_optional_guard(tmp_path: Path, monkeypatch):
    fake_vec = types.ModuleType("sqlite_vec")
    fake_vec.load = lambda conn: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sqlite_vec", fake_vec)

    store = PersistentRAGStore(db_path=tmp_path / "vec_guard.db")
    # En environnement Python où enable_load_extension est disponible, sqlite_vec_enabled devient True ;
    # sinon False sans jamais lever d'exception.
    assert isinstance(store.list_sources_summary()["sqlite_vec_enabled"], bool)


# ══════════════════════════════════════════════════════════════════════════
# 3. VÉRIFICATEUR DÉTERMINISTE DE CITATIONS & ENDPOINT FASTAPI
# ══════════════════════════════════════════════════════════════════════════

def test_citation_verifier_accuracy_and_latency():
    chunks = [
        {
            "chunk_id": "c1",
            "doc_id": "CONST-1958",
            "article_ref": "Article 40",
            "chunk_text": (
                "Les propositions et amendements formulés par les membres du Parlement ne sont pas recevables "
                "lorsque leur adoption aurait pour conséquence soit une diminution des ressources publiques, "
                "soit la création ou l'aggravation d'une charge publique."
            ),
        },
        {
            "chunk_id": "c2",
            "doc_id": "AM-12",
            "article_ref": "Article 1er",
            "chunk_text": "À l'alinéa 1, substituer aux mots\xa0: «\u202fdeux ans\u202f» les mots\xa0: «\u202fcinq ans\u202f».",
        },
    ]

    # Normalisation accents, casse, guillemets typographiques, espaces insécables
    assert normalize_for_citation_match("« Deux\xa0ans »") == "deux ans"
    assert normalize_for_citation_match("mots : «\u202fdeux ans\u202f» les") == 'mots : "deux ans" les'

    ok = verify_citation(
        'diminution des ressources publiques, soit la creation ou l’aggravation d\'une charge publique.',
        chunks,
        doc_id="CONST-1958",
        article_ref="Art. 40",
    )
    assert ok["status"] == STATUS_VERIFIED
    assert ok["verified"] is True
    assert ok["latency_ms"] < 5.0

    ok_quotes = verify_citation(
        'substituer aux mots : "deux ans" les mots : "cinq ans"',
        chunks,
        doc_id="AM-12",
        article_ref="Article 1er",
    )
    assert ok_quotes["status"] == STATUS_VERIFIED
    assert ok_quotes["verified"] is True

    hallucinated = verify_citation(
        "Le Gouvernement peut suspendre l'article 40 par décret simple.",
        chunks,
        doc_id="CONST-1958",
    )
    assert hallucinated["status"] == STATUS_HALLUCINATED
    assert hallucinated["verified"] is False

    wrong_attr = verify_citation(
        "diminution des ressources publiques",
        chunks,
        doc_id="32019L1937",
        article_ref="Article 19",
    )
    assert wrong_attr["status"] == STATUS_WRONG_ATTRIBUTION
    assert wrong_attr["verified"] is False

    empty_src = verify_citation("texte quelconque", [])
    assert empty_src["status"] == STATUS_INSUFFICIENT_SOURCE
    assert empty_src["verified"] is False

    batch_res = verify_citations(
        [
            {"citation_text": "diminution des ressources publiques", "doc_id": "CONST-1958", "article_ref": "Article 40"},
            {"citation_text": "citation inventée", "doc_id": "CONST-1958"},
        ],
        chunks,
    )
    assert batch_res["all_verified"] is False
    assert batch_res["verified_count"] == 1
    assert batch_res["rejected_count"] == 1

    rag_verif = verify_rag_answer_citations({
        "status": "ok",
        "answer": "[CONST-1958 · Article 40] diminution des ressources publiques",
        "results": chunks,
    })
    assert rag_verif["status"] == STATUS_VERIFIED
    assert rag_verif["all_verified"] is True


def test_rag_verify_citations_fastapi_endpoint(tmp_path: Path, monkeypatch):
    import api.services.rag_store as rs

    temp_store = PersistentRAGStore(db_path=tmp_path / "verify_api.db")
    temp_store.seed_default_corpus()
    monkeypatch.setattr(rs, "_DEFAULT_STORE", temp_store)

    client = TestClient(app)

    # 1. Vérification contre le store par défaut (chunks omis)
    res_ok = client.post(
        "/api/v2/rag/verify-citations",
        json={
            "citations": [
                {
                    "citation_text": "interdire toute forme de représailles",
                    "doc_id": "32019L1937",
                    "article_ref": "Article 19",
                }
            ]
        },
    )
    assert res_ok.status_code == 200
    body_ok = res_ok.json()
    assert body_ok["status"] == STATUS_VERIFIED
    assert body_ok["all_verified"] is True

    # 2. Rejet d'une hallucination avec chunks explicites
    res_bad = client.post(
        "/api/v2/rag/verify-citations",
        json={
            "citation_text": "Cette phrase n'existe absolument pas dans le texte.",
            "doc_id": "CONST-1958",
            "chunks": [
                {
                    "chunk_id": "x1",
                    "doc_id": "CONST-1958",
                    "article_ref": "Article 40",
                    "chunk_text": "Une charge publique ne peut être aggravée.",
                }
            ],
        },
    )
    assert res_bad.status_code == 200
    assert res_bad.json()["status"] == STATUS_HALLUCINATED
    assert res_bad.json()["verified"] is False


def test_pdf_pure_python_rejects_cid_gibberish_and_skips_rag_pollution(tmp_path: Path, monkeypatch):
    import sys as _sys
    from api.services.document_parsers import _extract_pdf_pages_pure_python, _is_readable_pdf_text

    # Simule une extraction pure Python sans pypdf sur un flux contenant des glyphes CID corrompus
    cid_payload = b"BT /F1 12 Tf (\x08\x07\x06\x02\x03\x07\x00\x05\x04\x01\x12\x15\x01\x17\x17\x13\x17\x0f\x0e\x00\x0f\r\x12\x14\x18\x13) Tj ET"
    pdf_cid = tmp_path / "cid_corrompu.pdf"
    _create_simple_pdf(pdf_cid, [cid_payload], compress=True)

    extracted_pages = _extract_pdf_pages_pure_python(pdf_cid.read_bytes())
    assert extracted_pages == [""]
    assert _is_readable_pdf_text("\x08\x07\x06\x02\x03\x07\x00\x05\x04\x01\x12\x15\x01\x17") is False
    assert _is_readable_pdf_text("210-/.:8788NDLKBGKLKBEJMGAC@JAIFAHD?MGKN765E>D=D?HMLDB<KHM>ACAE?E?;MC@<>MHKJN") is False

    # Force le chemin sans pypdf pour vérifier parse_pdf_file -> needs_ocr=True sans fuite CID
    monkeypatch.setitem(_sys.modules, "pypdf", None)
    monkeypatch.setitem(_sys.modules, "PyPDF2", None)
    chunks = parse_pdf_file(pdf_cid)
    assert len(chunks) == 1
    assert chunks[0]["needs_ocr"] is True
    assert "[OCR requis" in chunks[0]["chunk_text"]

    # Vérifie que le RAG store n'ingère pas les chunks needs_ocr=True (zéro pollution FTS5/rag_chunks)
    store = PersistentRAGStore(db_path=tmp_path / "no_ocr_pollution.db")
    inserted = store.ingest_documents(chunks)
    assert inserted == 0
    assert store.count_chunks() == 0


def test_parse_real_bourbon_ia_pdf_non_regression():
    pdf_path = Path(__file__).resolve().parent.parent / "hackathon-an-2026" / "docs" / "bourbon.ia.pdf"
    assert pdf_path.is_file(), f"PDF introuvable : {pdf_path}"

    chunks = parse_pdf_file(pdf_path)
    assert len(chunks) >= 4
    readable_chunks = [c for c in chunks if not c["needs_ocr"]]
    assert len(readable_chunks) >= 3

    combined_lower = " ".join(c["chunk_text"] for c in readable_chunks).lower()
    assert "bourbon" in combined_lower
    assert "amendement" in combined_lower or "assemblée" in combined_lower

    for ch in chunks:
        text = ch["chunk_text"]
        assert "\ufffd" not in text
        assert not any((ord(c) < 32 and c not in "\n\r\t") or ord(c) == 127 for c in text)
