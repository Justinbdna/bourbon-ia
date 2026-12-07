"""
api/services/document_parsers.py — Parseurs documentaires multi-formats & découpage légistique
==============================================================================================
Supporte 100 % hors-ligne sans dépendance lourde obligatoire :
  `.pdf`, `.docx`, `.xlsx`, `.xml`, `.json`, `.csv`, `.md`, `.txt`

Imports optionnels paresseux :
  - `pypdf` / `PyPDF2` pour PDF (repli extracteur pur Python `Tj`/`TJ` + `zlib`)
  - `docx` (python-docx) pour DOCX (repli stdlib `zipfile` + `word/document.xml`)
  - `openpyxl` pour XLSX (repli stdlib `zipfile` + `xl/sharedStrings.xml` + `sheet*.xml`)
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
import zlib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional

try:
    from api.legal_helpers import clean_html_text
except ModuleNotFoundError:
    from legal_helpers import clean_html_text  # type: ignore

SUPPORTED_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset({
    ".pdf",
    ".docx",
    ".xlsx",
    ".xml",
    ".json",
    ".csv",
    ".md",
    ".txt",
})

_MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$")
_TITRE_RE = re.compile(r"^Titre\s+(?:[IVXLCDM]+|\d+|premier|Ier)\b.*$", re.IGNORECASE)
_CHAPITRE_RE = re.compile(r"^Chapitre\s+(?:[IVXLCDM]+|\d+|premier|Ier)\b.*$", re.IGNORECASE)
_SECTION_RE = re.compile(r"^Section\s+(?:[IVXLCDM]+|\d+|premi[eè]re|1re)\b.*$", re.IGNORECASE)
_ARTICLE_RE = re.compile(
    r"^((?:Article|Art\.?)\s+(?:premier|unique|1er|\d+(?:\s*(?:bis|ter|quater|quinquies))?|[LRD]\.?\s*\d[\d\-\.]*))(?:\s*[:\-–—]\s*(.+))?$",
    re.IGNORECASE,
)
_REGLE_RE = re.compile(r"^(?:R[eè]gle|REGLE|RULE)\s*(?:n[°o]?\s*)?([A-Z0-9][A-Z0-9\-_.]*)?\b.*$", re.IGNORECASE)
_ALINEA_RE = re.compile(r"^(?:Alin[eé]a\s+\d+|[IVXLCDM]+\.\s+\S|\d+[°)]\s+\S)", re.IGNORECASE)


def compute_file_hash(file_path: str | Path) -> str:
    """Calcule l'empreinte SHA-256 hexadécimale d'un fichier."""
    path = Path(file_path)
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(65536)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _make_chunk(
    *,
    doc_id: str,
    titre: str,
    article_ref: str,
    source_type: str,
    chunk_text: str,
    page_num: Optional[int] = None,
    section_path: str = "",
    alinea_ref: str = "",
    regle_id: str = "",
    file_hash: str = "",
    needs_ocr: bool = False,
) -> dict[str, Any]:
    return {
        "doc_id": str(doc_id).strip(),
        "titre": str(titre or "").strip(),
        "article_ref": str(article_ref or "").strip(),
        "source_type": str(source_type or "document_reference").strip(),
        "chunk_text": str(chunk_text or "").strip(),
        "page_num": page_num,
        "section_path": str(section_path or "").strip(),
        "alinea_ref": str(alinea_ref or "").strip(),
        "regle_id": str(regle_id or "").strip(),
        "file_hash": str(file_hash or "").strip(),
        "needs_ocr": bool(needs_ocr),
    }


def _split_long_block(text: str, max_chars: int) -> list[str]:
    """Découpe un bloc dépassant `max_chars` en respectant autant que possible les limites de mots."""
    clean = text.strip()
    if not clean:
        return []
    if len(clean) <= max_chars:
        return [clean]
    parts: list[str] = []
    remaining = clean
    while len(remaining) > max_chars:
        cut = remaining.rfind("\n", 0, max_chars + 1)
        if cut < max_chars // 3:
            cut = remaining.rfind(" ", 0, max_chars + 1)
        if cut <= 0:
            cut = max_chars
        piece = remaining[:cut].strip()
        if piece:
            parts.append(piece)
        remaining = remaining[cut:].strip()
    if remaining:
        parts.append(remaining)
    return parts


def chunk_legal_text(
    text: str,
    doc_id: str,
    titre: str = "",
    source_type: str = "document_reference",
    page_num: Optional[int] = None,
    file_hash: str = "",
    max_chars: int = 1200,
    needs_ocr: bool = False,
    default_article_ref: str = "",
    default_section_path: str = "",
) -> list[dict[str, Any]]:
    """
    Découpe un texte juridique ou Markdown en chunks structurés selon la hiérarchie :
    `Titre > Chapitre > Section > Article > Alinéa / Règle` et titres Markdown `#`..`####`.
    """
    clean_doc_id = str(doc_id or "document").strip()
    clean_titre = str(titre or clean_doc_id.replace("_", " ")).strip()
    effective_max = max(100, int(max_chars or 1200))

    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return []

    md_levels: list[str] = ["", "", "", ""]
    legal_levels: dict[str, str] = {
        "titre": "",
        "chapitre": "",
        "section": "",
        "article": default_article_ref,
    }
    current_article_ref = default_article_ref
    current_alinea_ref = ""
    current_regle_id = ""
    buffer: list[str] = []
    buffer_len = 0
    chunks: list[dict[str, Any]] = []

    def _build_section_path() -> str:
        parts = [p for p in md_levels if p]
        for key in ("titre", "chapitre", "section", "article"):
            val = legal_levels[key]
            if val and val not in parts:
                parts.append(val)
        if not parts and default_section_path:
            return default_section_path
        return " > ".join(parts)

    def _flush() -> None:
        nonlocal buffer, buffer_len
        joined = "\n\n".join(buffer).strip()
        buffer = []
        buffer_len = 0
        if not joined:
            return
        sec_path = _build_section_path()
        art_ref = current_article_ref or sec_path.split(" > ")[-1] if sec_path else default_article_ref
        for sub in _split_long_block(joined, effective_max):
            chunks.append(
                _make_chunk(
                    doc_id=clean_doc_id,
                    titre=clean_titre,
                    article_ref=art_ref,
                    source_type=source_type,
                    chunk_text=sub,
                    page_num=page_num,
                    section_path=sec_path,
                    alinea_ref=current_alinea_ref,
                    regle_id=current_regle_id,
                    file_hash=file_hash,
                    needs_ocr=needs_ocr,
                )
            )

    for block in re.split(r"\n\s*\n", raw):
        lines = [ln.rstrip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue

        body_lines: list[str] = []
        for ln in lines:
            stripped = ln.strip()
            md_match = _MD_HEADING_RE.match(stripped)
            if md_match:
                if body_lines:
                    part = "\n".join(body_lines).strip()
                    if buffer_len + len(part) + 2 > effective_max and buffer:
                        _flush()
                    buffer.append(part)
                    buffer_len += len(part) + 2
                    body_lines = []
                _flush()
                lvl = len(md_match.group(1))
                heading_text = md_match.group(2).strip()
                md_levels[lvl - 1] = heading_text
                for i in range(lvl, 4):
                    md_levels[i] = ""
                current_article_ref = heading_text
                current_alinea_ref = ""
                reg_m = _REGLE_RE.match(heading_text)
                current_regle_id = (reg_m.group(1) or "").strip() if reg_m else ""
                continue

            if _TITRE_RE.match(stripped):
                if body_lines:
                    buffer.append("\n".join(body_lines).strip())
                    body_lines = []
                _flush()
                legal_levels["titre"] = stripped
                legal_levels["chapitre"] = ""
                legal_levels["section"] = ""
                legal_levels["article"] = ""
                current_article_ref = stripped
                current_alinea_ref = ""
                continue

            if _CHAPITRE_RE.match(stripped):
                if body_lines:
                    buffer.append("\n".join(body_lines).strip())
                    body_lines = []
                _flush()
                legal_levels["chapitre"] = stripped
                legal_levels["section"] = ""
                legal_levels["article"] = ""
                current_article_ref = stripped
                current_alinea_ref = ""
                continue

            if _SECTION_RE.match(stripped):
                if body_lines:
                    buffer.append("\n".join(body_lines).strip())
                    body_lines = []
                _flush()
                legal_levels["section"] = stripped
                legal_levels["article"] = ""
                current_article_ref = stripped
                current_alinea_ref = ""
                continue

            art_m = _ARTICLE_RE.match(stripped)
            if art_m:
                art_head = art_m.group(1).strip()
                art_tail = (art_m.group(2) or "").strip()
                is_inline_sentence = bool(art_tail and (len(art_tail) > 35 or "." in art_tail))
                if not art_tail or is_inline_sentence or len(stripped) <= 140:
                    if body_lines:
                        buffer.append("\n".join(body_lines).strip())
                        body_lines = []
                    _flush()
                    art_label = art_head if is_inline_sentence else stripped
                    legal_levels["article"] = art_label
                    current_article_ref = art_label
                    current_alinea_ref = ""
                    if is_inline_sentence:
                        body_lines.append(stripped)
                    continue

            reg_m = _REGLE_RE.match(stripped)
            if reg_m and len(stripped) <= 140 and (":" in stripped or "-" in stripped or reg_m.group(1)):
                if body_lines:
                    buffer.append("\n".join(body_lines).strip())
                    body_lines = []
                _flush()
                current_regle_id = (reg_m.group(1) or stripped).strip()
                if not current_article_ref:
                    current_article_ref = stripped
                body_lines.append(stripped)
                continue

            al_m = _ALINEA_RE.match(stripped)
            if al_m:
                if body_lines:
                    part = "\n".join(body_lines).strip()
                    if buffer_len + len(part) + 2 > effective_max and buffer:
                        _flush()
                    buffer.append(part)
                    buffer_len += len(part) + 2
                    body_lines = []
                new_al_ref = al_m.group(0).strip().rstrip(".")
                if current_alinea_ref and new_al_ref != current_alinea_ref and buffer:
                    _flush()
                current_alinea_ref = new_al_ref

            body_lines.append(stripped)

        if body_lines:
            clean_block = "\n".join(body_lines).strip()
            if len(clean_block) > effective_max:
                _flush()
                sec_path = _build_section_path()
                art_ref = current_article_ref or (sec_path.split(" > ")[-1] if sec_path else default_article_ref)
                for sub in _split_long_block(clean_block, effective_max):
                    chunks.append(
                        _make_chunk(
                            doc_id=clean_doc_id,
                            titre=clean_titre,
                            article_ref=art_ref,
                            source_type=source_type,
                            chunk_text=sub,
                            page_num=page_num,
                            section_path=sec_path,
                            alinea_ref=current_alinea_ref,
                            regle_id=current_regle_id,
                            file_hash=file_hash,
                            needs_ocr=needs_ocr,
                        )
                    )
            else:
                if buffer_len + len(clean_block) + 2 > effective_max and buffer:
                    _flush()
                buffer.append(clean_block)
                buffer_len += len(clean_block) + 2

    _flush()
    return chunks


def _read_text_auto(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def parse_text_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """Parse un fichier `.md` ou `.txt` avec découpage légistique hiérarchique."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier texte introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")
    raw = _read_text_auto(path)
    return chunk_legal_text(
        raw,
        doc_id=resolved_doc_id,
        titre=resolved_titre,
        source_type=source_type,
        file_hash=file_hash,
        max_chars=max_chars,
    )


def parse_csv_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """Parse un fichier `.csv` (détection auto `;` vs `,`) en chunks structurés."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier CSV introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")
    content = _read_text_auto(path)
    lines = [ln for ln in content.splitlines() if ln.strip()]
    if not lines:
        return []
    delimiter = ";" if lines[0].count(";") > lines[0].count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    chunks: list[dict[str, Any]] = []
    for idx, row in enumerate(reader, start=1):
        clean_row = {str(k).strip(): str(v).strip() for k, v in row.items() if k is not None and str(v or "").strip()}
        if not clean_row:
            continue
        regle_id = (
            clean_row.get("regle_id")
            or clean_row.get("rule_id")
            or clean_row.get("id")
            or ""
        )
        article_ref = (
            clean_row.get("article_ref")
            or clean_row.get("code_article")
            or clean_row.get("article")
            or f"Ligne {idx}"
        )
        row_titre = clean_row.get("titre") or clean_row.get("title") or resolved_titre
        sec_path = clean_row.get("section_path") or clean_row.get("categorie") or clean_row.get("section") or ""
        alinea_ref = clean_row.get("alinea_ref") or clean_row.get("alinea") or ""
        direct_text = clean_row.get("chunk_text") or clean_row.get("description") or clean_row.get("texte") or clean_row.get("content")
        if direct_text and len(clean_row) <= 4:
            row_text = direct_text
        else:
            row_text = " | ".join(f"{k}: {v}" for k, v in clean_row.items())
        for sub in _split_long_block(row_text, max(100, max_chars)):
            chunks.append(
                _make_chunk(
                    doc_id=clean_row.get("doc_id") or resolved_doc_id,
                    titre=row_titre,
                    article_ref=article_ref,
                    source_type=clean_row.get("source_type") or source_type,
                    chunk_text=sub,
                    section_path=sec_path,
                    alinea_ref=alinea_ref,
                    regle_id=regle_id,
                    file_hash=file_hash,
                )
            )
    return chunks


def parse_json_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """Parse un fichier `.json` (chunks, directives, règles ou JSON Open Data AN)."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier JSON introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")
    parsed = json.loads(_read_text_auto(path))

    chunks: list[dict[str, Any]] = []

    def _emit_dict_item(item: dict[str, Any], default_doc: str, default_titre: str) -> None:
        item_doc_id = str(item.get("doc_id") or item.get("celex_id") or item.get("uid") or item.get("id") or default_doc).strip()
        item_titre = str(item.get("titre") or item.get("title") or default_titre).strip()
        item_source = str(item.get("source_type") or ("directive_ue" if item.get("celex_id") else source_type)).strip()
        item_regle = str(item.get("regle_id") or item.get("rule_id") or "").strip()
        item_sec = str(item.get("section_path") or item.get("categorie") or "").strip()
        item_alinea = str(item.get("alinea_ref") or item.get("alinea") or "").strip()
        item_page = item.get("page_num")

        articles = item.get("articles")
        if isinstance(articles, list):
            for art in articles:
                if not isinstance(art, dict):
                    continue
                art_ref = str(art.get("article_ref") or art.get("article_id") or art.get("id") or "Article").strip()
                art_titre = str(art.get("titre") or art.get("title") or item_titre).strip()
                text = str(art.get("chunk_text") or art.get("content") or art.get("text") or "").strip()
                if text:
                    for sub in _split_long_block(text, max(100, max_chars)):
                        chunks.append(
                            _make_chunk(
                                doc_id=item_doc_id,
                                titre=art_titre,
                                article_ref=art_ref,
                                source_type=item_source,
                                chunk_text=sub,
                                page_num=art.get("page_num", item_page),
                                section_path=str(art.get("section_path") or item_sec or art_ref),
                                alinea_ref=str(art.get("alinea_ref") or item_alinea),
                                regle_id=str(art.get("regle_id") or item_regle),
                                file_hash=file_hash,
                            )
                        )
            return
        if isinstance(articles, dict):
            for art_ref, art_text in articles.items():
                text = str(art_text or "").strip()
                if text:
                    for sub in _split_long_block(text, max(100, max_chars)):
                        chunks.append(
                            _make_chunk(
                                doc_id=item_doc_id,
                                titre=item_titre,
                                article_ref=str(art_ref),
                                source_type=item_source,
                                chunk_text=sub,
                                section_path=str(art_ref),
                                regle_id=item_regle,
                                file_hash=file_hash,
                            )
                        )
            return

        dispositif = item.get("dispositif")
        expose = item.get("exposeSommaire") or item.get("expose_sommaire")
        if not dispositif and isinstance(item.get("corps"), dict):
            ca = item["corps"].get("contenuAuteur") or item["corps"]
            if isinstance(ca, dict):
                dispositif = ca.get("dispositif")
                expose = ca.get("exposeSommaire") or expose

        raw_text = str(
            item.get("chunk_text")
            or item.get("content")
            or item.get("text")
            or item.get("description")
            or ""
        ).strip()
        if not raw_text and (dispositif or expose):
            raw_text = clean_html_text(f"{dispositif or ''}\n\n{expose or ''}".strip())

        art_ref = str(item.get("article_ref") or item.get("article_id") or item.get("article") or item.get("code_article") or "").strip()
        if raw_text:
            for sub in _split_long_block(raw_text, max(100, max_chars)):
                chunks.append(
                    _make_chunk(
                        doc_id=item_doc_id,
                        titre=item_titre,
                        article_ref=art_ref,
                        source_type=item_source,
                        chunk_text=sub,
                        page_num=item_page,
                        section_path=item_sec or art_ref,
                        alinea_ref=item_alinea,
                        regle_id=item_regle,
                        file_hash=file_hash,
                    )
                )

    if isinstance(parsed, list):
        for entry in parsed:
            if isinstance(entry, dict):
                _emit_dict_item(entry, resolved_doc_id, resolved_titre)
            elif entry is not None and str(entry).strip():
                chunks.extend(
                    chunk_legal_text(
                        str(entry),
                        doc_id=resolved_doc_id,
                        titre=resolved_titre,
                        source_type=source_type,
                        file_hash=file_hash,
                        max_chars=max_chars,
                    )
                )
    elif isinstance(parsed, dict):
        handled = False
        for key in ("documents", "chunks", "rules", "regles", "amendements"):
            if isinstance(parsed.get(key), list):
                handled = True
                for entry in parsed[key]:
                    if isinstance(entry, dict):
                        _emit_dict_item(entry, resolved_doc_id, resolved_titre)
                break
        if not handled:
            _emit_dict_item(parsed, resolved_doc_id, resolved_titre)
            if not chunks:
                serialized = json.dumps(parsed, ensure_ascii=False, indent=2)
                chunks.extend(
                    chunk_legal_text(
                        serialized,
                        doc_id=resolved_doc_id,
                        titre=resolved_titre,
                        source_type=source_type,
                        file_hash=file_hash,
                        max_chars=max_chars,
                    )
                )

    return chunks


def _xml_local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1].lower() if tag else ""


def _xml_element_text(el: Optional[ET.Element]) -> str:
    if el is None:
        return ""
    raw = "".join(el.itertext())
    return clean_html_text(raw)


def parse_xml_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """
    Parse un fichier `.xml` (Open Data AN `<amendement>`, `<dispositif>`, `<exposeSommaire>`
    et Légifrance `<ARTICLE>`, `<ALINEA>`, `<CONTENU>`, `<TITRE>`).
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier XML introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")

    raw_xml = _read_text_auto(path)
    root = ET.fromstring(raw_xml)
    chunks: list[dict[str, Any]] = []

    doc_title = resolved_titre
    for el in root.iter():
        if _xml_local_tag(el.tag) in ("titre", "titre_txt", "titre_full") and _xml_element_text(el):
            doc_title = _xml_element_text(el)
            break

    # 1. Structure Open Data Assemblée nationale : <amendement>
    amendements = [el for el in root.iter() if _xml_local_tag(el.tag) == "amendement"]
    if amendements:
        for am in amendements:
            uid = ""
            num_long = ""
            division_titre = ""
            dispositif = ""
            expose = ""
            for child in am.iter():
                ltag = _xml_local_tag(child.tag)
                if ltag == "uid" and not uid:
                    uid = _xml_element_text(child)
                elif ltag in ("numerolong", "numero") and not num_long:
                    num_long = _xml_element_text(child)
                elif ltag == "titre" and not division_titre:
                    division_titre = _xml_element_text(child)
                elif ltag == "dispositif":
                    dispositif = _xml_element_text(child)
                elif ltag in ("exposesommaire", "expose_sommaire"):
                    expose = _xml_element_text(child)

            combined = "\n\n".join(part for part in (dispositif, expose) if part).strip()
            if not combined:
                continue
            am_doc_id = uid or resolved_doc_id
            art_ref = division_titre or (f"Amendement {num_long}" if num_long else "Amendement")
            for sub in _split_long_block(combined, max(100, max_chars)):
                chunks.append(
                    _make_chunk(
                        doc_id=am_doc_id,
                        titre=doc_title,
                        article_ref=art_ref,
                        source_type=source_type,
                        chunk_text=sub,
                        section_path=art_ref,
                        regle_id=num_long or uid,
                        file_hash=file_hash,
                    )
                )
        if chunks:
            return chunks

    # 2. Structure Légifrance / Texte législatif : <ARTICLE> / <ALINEA> / <CONTENU>
    articles = [el for el in root.iter() if _xml_local_tag(el.tag) == "article"]
    if articles:
        for idx, art in enumerate(articles, start=1):
            art_num = art.attrib.get("num") or art.attrib.get("id") or ""
            art_titre = ""
            alineas: list[tuple[str, str]] = []
            contenus: list[str] = []

            for child in art.iter():
                ltag = _xml_local_tag(child.tag)
                if ltag in ("num", "numero") and not art_num:
                    art_num = _xml_element_text(child)
                elif ltag == "titre" and not art_titre:
                    art_titre = _xml_element_text(child)
                elif ltag == "alinea":
                    al_txt = _xml_element_text(child)
                    if al_txt:
                        al_num = child.attrib.get("num") or str(len(alineas) + 1)
                        alineas.append((f"Alinéa {al_num}", al_txt))
                elif ltag == "contenu" and not alineas:
                    c_txt = _xml_element_text(child)
                    if c_txt:
                        contenus.append(c_txt)

            art_ref = f"Article {art_num}".strip() if art_num and not str(art_num).lower().startswith("art") else (art_num or art_titre or f"Article {idx}")
            if alineas:
                for al_ref, al_txt in alineas:
                    for sub in _split_long_block(al_txt, max(100, max_chars)):
                        chunks.append(
                            _make_chunk(
                                doc_id=resolved_doc_id,
                                titre=doc_title,
                                article_ref=art_ref,
                                source_type=source_type,
                                chunk_text=sub,
                                section_path=f"{doc_title} > {art_ref}" if doc_title else art_ref,
                                alinea_ref=al_ref,
                                file_hash=file_hash,
                            )
                        )
            else:
                body = "\n\n".join(contenus).strip() or _xml_element_text(art)
                if body:
                    for sub in _split_long_block(body, max(100, max_chars)):
                        chunks.append(
                            _make_chunk(
                                doc_id=resolved_doc_id,
                                titre=doc_title,
                                article_ref=art_ref,
                                source_type=source_type,
                                chunk_text=sub,
                                section_path=f"{doc_title} > {art_ref}" if doc_title else art_ref,
                                file_hash=file_hash,
                            )
                        )
        if chunks:
            return chunks

    # 3. Repli XML générique (<ALINEA>, <CONTENU>, ou texte intégral)
    generic_parts: list[str] = []
    for el in root.iter():
        if _xml_local_tag(el.tag) in ("contenu", "alinea", "p", "texte"):
            txt = _xml_element_text(el)
            if txt and txt not in generic_parts:
                generic_parts.append(txt)
    full_text = "\n\n".join(generic_parts).strip() or _xml_element_text(root)
    return chunk_legal_text(
        full_text,
        doc_id=resolved_doc_id,
        titre=doc_title,
        source_type=source_type,
        file_hash=file_hash,
        max_chars=max_chars,
    )


def _docx_style_to_markdown_prefix(style_name: str) -> str:
    low = (style_name or "").strip().lower()
    if not low:
        return ""
    if low in ("title", "titre", "heading1", "heading 1", "titre1", "titre 1"):
        return "# "
    if low in ("heading2", "heading 2", "titre2", "titre 2", "subtitle"):
        return "## "
    if low in ("heading3", "heading 3", "titre3", "titre 3"):
        return "### "
    if low in ("heading4", "heading 4", "titre4", "titre 4"):
        return "#### "
    m = re.search(r"(?:heading|titre)\s*([1-4])", low)
    if m:
        return "#" * int(m.group(1)) + " "
    return ""


def parse_docx_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """
    Parse un fichier `.docx` en tentant `import docx` puis repli stdlib
    `zipfile` + `xml.etree.ElementTree` sur `word/document.xml`.
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier DOCX introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")

    lines: list[str] = []
    try:
        import docx  # type: ignore

        document = docx.Document(str(path))
        for para in document.paragraphs:
            txt = (para.text or "").strip()
            if not txt:
                continue
            style_name = getattr(getattr(para, "style", None), "name", "") or ""
            prefix = _docx_style_to_markdown_prefix(style_name)
            lines.append(f"{prefix}{txt}")
        for table in getattr(document, "tables", []):
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))
    except Exception:
        lines.clear()
        w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError(f"Archive DOCX invalide (word/document.xml absent) : {path}")
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        body = root.find(f"{{{w_ns}}}body")
        container = body if body is not None else root

        def _extract_p_text(p_el: ET.Element) -> tuple[str, str]:
            style_val = ""
            ppr = p_el.find(f"{{{w_ns}}}pPr")
            if ppr is not None:
                pstyle = ppr.find(f"{{{w_ns}}}pStyle")
                if pstyle is not None:
                    style_val = pstyle.attrib.get(f"{{{w_ns}}}val", "") or pstyle.attrib.get("val", "")
            parts: list[str] = []
            for node in p_el.iter():
                ltag = _xml_local_tag(node.tag)
                if ltag == "t" and node.text:
                    parts.append(node.text)
                elif ltag == "tab":
                    parts.append(" ")
                elif ltag in ("br", "cr"):
                    parts.append("\n")
            return style_val, "".join(parts).strip()

        for child in container:
            ltag = _xml_local_tag(child.tag)
            if ltag == "p":
                style_val, txt = _extract_p_text(child)
                if txt:
                    prefix = _docx_style_to_markdown_prefix(style_val)
                    lines.append(f"{prefix}{txt}")
            elif ltag == "tbl":
                for tr in child.findall(f"{{{w_ns}}}tr"):
                    row_cells: list[str] = []
                    for tc in tr.findall(f"{{{w_ns}}}tc"):
                        cell_parts = [
                            _extract_p_text(p)[1]
                            for p in tc.findall(f"{{{w_ns}}}p")
                        ]
                        cell_txt = " ".join(c for c in cell_parts if c).strip()
                        if cell_txt:
                            row_cells.append(cell_txt)
                    if row_cells:
                        lines.append(" | ".join(row_cells))

    full_text = "\n\n".join(lines).strip()
    return chunk_legal_text(
        full_text,
        doc_id=resolved_doc_id,
        titre=resolved_titre,
        source_type=source_type,
        file_hash=file_hash,
        max_chars=max_chars,
    )


def _col_letters_to_index(cell_ref: str) -> Optional[int]:
    m = re.match(r"^([A-Za-z]+)", cell_ref or "")
    if not m:
        return None
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _xlsx_rows_to_chunks(
    sheet_name: str,
    rows: list[list[str]],
    *,
    doc_id: str,
    titre: str,
    source_type: str,
    file_hash: str,
    max_chars: int,
) -> list[dict[str, Any]]:
    non_empty_rows = [r for r in rows if any(str(c or "").strip() for c in r)]
    if not non_empty_rows:
        return []

    headers = [str(c or "").strip() or f"col_{i+1}" for i, c in enumerate(non_empty_rows[0])]
    data_rows = non_empty_rows[1:] if len(non_empty_rows) > 1 else non_empty_rows
    chunks: list[dict[str, Any]] = []

    for row_idx, row in enumerate(data_rows, start=1):
        pairs: list[tuple[str, str]] = []
        row_map: dict[str, str] = {}
        for col_i, val in enumerate(row):
            clean_val = str(val or "").strip()
            if not clean_val:
                continue
            header = headers[col_i] if col_i < len(headers) else f"col_{col_i + 1}"
            pairs.append((header, clean_val))
            row_map[header.lower()] = clean_val
        if not pairs:
            continue

        regle_id = (
            row_map.get("regle_id")
            or row_map.get("rule_id")
            or row_map.get("id")
            or row_map.get("code")
            or ""
        )
        article_ref = (
            row_map.get("article_ref")
            or row_map.get("code_article")
            or row_map.get("article")
            or f"{sheet_name} · Ligne {row_idx}"
        )
        row_titre = row_map.get("titre") or row_map.get("title") or titre
        row_text = " | ".join(f"{k}: {v}" for k, v in pairs)
        for sub in _split_long_block(row_text, max(100, max_chars)):
            chunks.append(
                _make_chunk(
                    doc_id=doc_id,
                    titre=row_titre,
                    article_ref=article_ref,
                    source_type=source_type,
                    chunk_text=sub,
                    section_path=sheet_name,
                    regle_id=regle_id,
                    file_hash=file_hash,
                )
            )
    return chunks


def parse_xlsx_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """
    Parse un fichier `.xlsx` en tentant `import openpyxl`, sinon repli stdlib
    `zipfile` + `xml.etree.ElementTree` (`sharedStrings.xml`, `workbook.xml`, `sheet*.xml`).
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier XLSX introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")
    chunks: list[dict[str, Any]] = []

    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        try:
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows = [
                    ["" if cell is None else str(cell) for cell in row]
                    for row in ws.iter_rows(values_only=True)
                ]
                chunks.extend(
                    _xlsx_rows_to_chunks(
                        sheet_name,
                        rows,
                        doc_id=resolved_doc_id,
                        titre=resolved_titre,
                        source_type=source_type,
                        file_hash=file_hash,
                        max_chars=max_chars,
                    )
                )
        finally:
            wb.close()
        return chunks
    except Exception:
        chunks.clear()

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root:
                if _xml_local_tag(si.tag) == "si":
                    txt_parts = [
                        el.text for el in si.iter() if _xml_local_tag(el.tag) == "t" and el.text
                    ]
                    shared_strings.append("".join(txt_parts))

        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "")
                if rid and target:
                    norm_target = target.lstrip("/")
                    if not norm_target.startswith("xl/"):
                        norm_target = f"xl/{norm_target}"
                    rels_map[rid] = norm_target

        sheets_info: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for el in wb_root.iter():
                if _xml_local_tag(el.tag) == "sheet":
                    s_name = el.attrib.get("name") or f"Feuille {len(sheets_info) + 1}"
                    rid = next(
                        (v for k, v in el.attrib.items() if k.endswith("}id") or k == "r:id"),
                        "",
                    )
                    target = rels_map.get(rid, "")
                    if target in names:
                        sheets_info.append((s_name, target))

        if not sheets_info:
            sheet_files = sorted(n for n in names if re.match(r"^xl/worksheets/sheet\d+\.xml$", n))
            sheets_info = [(Path(sf).stem, sf) for sf in sheet_files]

        for sheet_name, sheet_path in sheets_info:
            s_root = ET.fromstring(zf.read(sheet_path))
            sheet_rows: list[list[str]] = []
            for row_el in s_root.iter():
                if _xml_local_tag(row_el.tag) != "row":
                    continue
                row_vals: dict[int, str] = {}
                next_col = 0
                for c_el in row_el:
                    if _xml_local_tag(c_el.tag) != "c":
                        continue
                    col_idx = _col_letters_to_index(c_el.attrib.get("r", ""))
                    if col_idx is None:
                        col_idx = next_col
                    next_col = col_idx + 1
                    cell_type = c_el.attrib.get("t", "")
                    val_str = ""
                    if cell_type == "inlineStr":
                        val_str = "".join(
                            t.text for t in c_el.iter() if _xml_local_tag(t.tag) == "t" and t.text
                        )
                    else:
                        v_el = next((ch for ch in c_el if _xml_local_tag(ch.tag) == "v"), None)
                        raw_v = v_el.text if v_el is not None and v_el.text is not None else ""
                        if cell_type == "s" and raw_v.isdigit():
                            s_idx = int(raw_v)
                            val_str = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                        else:
                            val_str = raw_v
                    row_vals[col_idx] = val_str
                if row_vals:
                    max_c = max(row_vals.keys())
                    sheet_rows.append([row_vals.get(i, "") for i in range(max_c + 1)])

            chunks.extend(
                _xlsx_rows_to_chunks(
                    sheet_name,
                    sheet_rows,
                    doc_id=resolved_doc_id,
                    titre=resolved_titre,
                    source_type=source_type,
                    file_hash=file_hash,
                    max_chars=max_chars,
                )
            )
    return chunks


def _decode_pdf_literal_string(raw_bytes: bytes) -> str:
    """Décode une chaîne littérale PDF `(...)` avec séquences d'échappement et octales."""
    out = bytearray()
    i = 0
    n = len(raw_bytes)
    while i < n:
        b = raw_bytes[i]
        if b == 92 and i + 1 < n:  # '\'
            nxt = raw_bytes[i + 1]
            if nxt in (110,):  # \n
                out.append(10)
                i += 2
            elif nxt in (114,):  # \r
                out.append(13)
                i += 2
            elif nxt in (116,):  # \t
                out.append(9)
                i += 2
            elif nxt in (98,):  # \b
                out.append(8)
                i += 2
            elif nxt in (102,):  # \f
                out.append(12)
                i += 2
            elif nxt in (40, 41, 92):  # \( \) \\
                out.append(nxt)
                i += 2
            elif nxt in (10, 13):  # line continuation
                i += 2
                if nxt == 13 and i < n and raw_bytes[i] == 10:
                    i += 1
            elif 48 <= nxt <= 55:  # octal \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(n, i + 4) and 48 <= raw_bytes[j] <= 55:
                    oct_digits += bytes([raw_bytes[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(b)
            i += 1

    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return out.decode(enc)
        except UnicodeDecodeError:
            continue
    return out.decode("latin-1", errors="replace")


def _extract_pdf_operators_text(stream_bytes: bytes) -> tuple[str, bool]:
    """
    Extrait le texte des opérateurs PDF `(texte) Tj` et `[...] TJ`.
    Retourne `(texte_extrait, has_text_operators)`.
    """
    text_fragments: list[str] = []
    has_text_ops = False
    n = len(stream_bytes)
    i = 0

    def _read_literal(start_idx: int) -> tuple[bytes, int]:
        depth = 1
        j = start_idx + 1
        buf = bytearray()
        while j < n and depth > 0:
            ch = stream_bytes[j]
            if ch == 92 and j + 1 < n:
                buf.append(ch)
                buf.append(stream_bytes[j + 1])
                j += 2
                continue
            if ch == 40:
                depth += 1
                buf.append(ch)
            elif ch == 41:
                depth -= 1
                if depth > 0:
                    buf.append(ch)
            else:
                buf.append(ch)
            j += 1
        return bytes(buf), j

    while i < n:
        ch = stream_bytes[i]
        if ch == 40:  # '('
            lit, next_i = _read_literal(i)
            tail = stream_bytes[next_i : next_i + 16].lstrip()
            if tail.startswith((b"Tj", b"'", b'"')):
                has_text_ops = True
                decoded = _decode_pdf_literal_string(lit)
                if decoded:
                    text_fragments.append(decoded)
                    if tail.startswith((b"'", b'"')):
                        text_fragments.append("\n")
            i = next_i
            continue

        if ch == 91:  # '['
            j = i + 1
            arr_texts: list[str] = []
            while j < n and stream_bytes[j] != 93:  # ']'
                if stream_bytes[j] == 40:
                    lit, j = _read_literal(j)
                    arr_texts.append(_decode_pdf_literal_string(lit))
                else:
                    j += 1
            if j < n and stream_bytes[j] == 93:
                j += 1
            tail = stream_bytes[j : j + 16].lstrip()
            if tail.startswith(b"TJ"):
                has_text_ops = True
                joined_arr = "".join(arr_texts)
                if joined_arr:
                    text_fragments.append(joined_arr)
            i = j
            continue

        if stream_bytes[i : i + 2] == b"T*" and (i == 0 or stream_bytes[i - 1] in b" \r\n\t"):
            text_fragments.append("\n")
            i += 2
            continue

        i += 1

    joined = "".join(text_fragments)
    joined = re.sub(r"[ \t]+\n", "\n", joined)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip(), has_text_ops


def _collapse_spaced_pdf_chars(text: str) -> str:
    """Recolle les caractères espacés lettre par lettre dans certains PDF (ex. exports Canva)."""
    out_lines: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        tokens = [t for t in re.split(r"\s+", stripped) if t]
        single_ratio = (sum(1 for t in tokens if len(t) == 1) / len(tokens)) if tokens else 0.0
        if len(tokens) >= 4 and single_ratio >= 0.75:
            parts = re.split(r"(?:\xa0| {2,})", stripped)
            rebuilt = " ".join(p.replace(" ", "") for p in parts if p.strip())
            out_lines.append(rebuilt)
        else:
            out_lines.append(line.replace("\xa0", " "))
    return "\n".join(out_lines)


def _is_readable_pdf_text(text: str) -> bool:
    """Vérifie qu'un texte extrait d'une page PDF est lisible (hors glyphes CID corrompus)."""
    clean = (text or "").strip()
    if not clean:
        return False
    total = len(clean)
    control_count = sum(
        1
        for c in clean
        if (ord(c) < 32 and c not in "\n\r\t")
        or ord(c) == 127
        or c == "\ufffd"
        or 0xE000 <= ord(c) <= 0xF8FF
    )
    printable_count = sum(
        1
        for c in clean
        if ((ord(c) >= 32 and ord(c) != 127 and c != "\ufffd" and not (0xE000 <= ord(c) <= 0xF8FF)) and c.isprintable())
        or c in "\n\r\t"
    )
    readable_count = sum(
        1
        for c in clean
        if c.isalnum() or c.isspace() or c in ".,;:!?'-–—()[]«»\"°€%/+&"
    )
    if control_count / total > 0.05:
        return False
    if printable_count / total < 0.85:
        return False
    if readable_count / total < 0.75:
        return False
    if total >= 25 and not re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]{2,}", clean):
        return False
    if total >= 40 and not re.search(r"\s", clean) and "http" not in clean.lower():
        return False
    return True


def _extract_pdf_pages_pure_python(pdf_bytes: bytes) -> list[str]:
    """Extracteur PDF minimal pur Python pour flux texte simples `(texte) Tj` / `TJ`."""
    if not pdf_bytes.lstrip().startswith(b"%PDF"):
        raise ValueError("Fichier PDF invalide (signature %PDF absente).")
    if b"/Encrypt" in pdf_bytes:
        raise ValueError("PDF chiffré non décodable sans pypdf.")

    pages_texts: list[str] = []
    undecodable_binary_streams = 0
    has_image_stream = False

    stream_pattern = re.compile(rb"(<<.*?>>)?\s*stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
    for match in stream_pattern.finditer(pdf_bytes):
        dict_bytes = match.group(1) or b""
        raw_stream = match.group(2)

        if b"/Subtype /Image" in dict_bytes or b"/Subtype/Image" in dict_bytes:
            has_image_stream = True
            continue

        stream_data = raw_stream
        if b"/FlateDecode" in dict_bytes:
            try:
                stream_data = zlib.decompress(raw_stream)
            except zlib.error:
                undecodable_binary_streams += 1
                continue
        elif b"/Filter" in dict_bytes and b"/ASCII" not in dict_bytes:
            undecodable_binary_streams += 1
            continue

        txt, has_ops = _extract_pdf_operators_text(stream_data)
        if has_ops or b"BT" in stream_data:
            pages_texts.append(txt if _is_readable_pdf_text(txt) else "")
        else:
            # Vérifie si le flux est un flux binaire opaque sans opérateur texte
            non_printable = sum(1 for b in stream_data[:512] if b < 9 or (14 <= b < 32) or b > 126)
            if stream_data and non_printable > max(8, len(stream_data[:512]) * 0.3):
                undecodable_binary_streams += 1

    if not pages_texts and undecodable_binary_streams > 0 and not has_image_stream:
        raise ValueError("Flux PDF binaire ou compressé non décodable sans pypdf.")

    if not pages_texts:
        # Cas PDF scanné (image seule ou pages vides)
        page_count = max(1, len(re.findall(rb"/Type\s*/Page\b", pdf_bytes)))
        return ["" for _ in range(page_count)]

    return pages_texts


def parse_pdf_file(
    file_path: str | Path,
    doc_id: Optional[str] = None,
    titre: Optional[str] = None,
    source_type: str = "document_reference",
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """
    Parse un fichier `.pdf` en tentant `pypdf` (ou `PyPDF2`), puis repli pur Python
    sur les opérateurs texte `(texte) Tj` / `TJ`.
    Détecte les pages scannées (`len(page_text.strip()) < 50`) avec `needs_ocr = True`.
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Fichier PDF introuvable : {path}")
    file_hash = compute_file_hash(path)
    resolved_doc_id = doc_id or path.stem
    resolved_titre = titre or resolved_doc_id.replace("_", " ")

    page_texts: list[str] = []
    pdf_lib = None
    try:
        import pypdf  # type: ignore
        pdf_lib = pypdf
    except ImportError:
        try:
            import PyPDF2  # type: ignore
            pdf_lib = PyPDF2
        except ImportError:
            pdf_lib = None

    if pdf_lib is not None:
        try:
            reader = pdf_lib.PdfReader(str(path))
            for page in reader.pages:
                extracted = _collapse_spaced_pdf_chars(page.extract_text() or "").strip()
                page_texts.append(extracted)
        except Exception:
            page_texts = _extract_pdf_pages_pure_python(path.read_bytes())
    else:
        page_texts = _extract_pdf_pages_pure_python(path.read_bytes())

    chunks: list[dict[str, Any]] = []
    for page_num, p_text in enumerate(page_texts, start=1):
        clean_p = (p_text or "").strip()
        readable = _is_readable_pdf_text(clean_p)
        needs_ocr = (not readable) or len(clean_p) < 50
        if not clean_p or not readable:
            chunks.append(
                _make_chunk(
                    doc_id=resolved_doc_id,
                    titre=resolved_titre,
                    article_ref=f"Page {page_num}",
                    source_type=source_type,
                    chunk_text=f"[OCR requis — Page {page_num}]",
                    page_num=page_num,
                    section_path=f"Page {page_num}",
                    file_hash=file_hash,
                    needs_ocr=True,
                )
            )
            continue

        page_chunks = chunk_legal_text(
            clean_p,
            doc_id=resolved_doc_id,
            titre=resolved_titre,
            source_type=source_type,
            page_num=page_num,
            file_hash=file_hash,
            max_chars=max_chars,
            needs_ocr=needs_ocr,
            default_article_ref=f"Page {page_num}",
            default_section_path=f"Page {page_num}",
        )
        chunks.extend(page_chunks)

    return chunks


def parse_document(
    file_path: str | Path,
    source_type: Optional[str] = None,
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    """
    Point d'entrée unifié de parsing documentaire multi-formats.
    Dispatch selon l'extension parmi `SUPPORTED_DOCUMENT_EXTENSIONS`.
    """
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Document introuvable : {path}")
    ext = path.suffix.lower()
    if ext not in SUPPORTED_DOCUMENT_EXTENSIONS:
        raise ValueError(f"Format documentaire non supporté ({ext}). Formats acceptés : {sorted(SUPPORTED_DOCUMENT_EXTENSIONS)}")

    effective_source = source_type or "document_reference"
    if ext in (".md", ".txt"):
        return parse_text_file(path, source_type=effective_source, max_chars=max_chars)
    if ext == ".csv":
        return parse_csv_file(path, source_type=effective_source, max_chars=max_chars)
    if ext == ".json":
        return parse_json_file(path, source_type=effective_source, max_chars=max_chars)
    if ext == ".xml":
        return parse_xml_file(path, source_type=effective_source, max_chars=max_chars)
    if ext == ".docx":
        return parse_docx_file(path, source_type=effective_source, max_chars=max_chars)
    if ext == ".xlsx":
        return parse_xlsx_file(path, source_type=effective_source, max_chars=max_chars)
    if ext == ".pdf":
        return parse_pdf_file(path, source_type=effective_source, max_chars=max_chars)
    raise ValueError(f"Format non géré : {ext}")
