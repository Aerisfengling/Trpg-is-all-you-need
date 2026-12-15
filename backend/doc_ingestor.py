"""Universal TRPG document & log ingestor for Block 4 (Uploaded Logs, PDF Rulebooks, XLSX Character Sheets, DOC/MHT/DOCX)."""

from __future__ import annotations

import email
import html
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


class _BlockHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self.cur: list[str] = []
        self.skip = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("style", "script", "head"):
            self.skip = True
        elif tag in ("p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4"):
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script", "head"):
            self.skip = False
        elif tag in ("p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.cur.append(data)

    def _flush(self) -> None:
        if self.cur:
            s = re.sub(r"[ \t]+", " ", "".join(self.cur)).strip()
            if s:
                self.lines.append(s)
            self.cur = []

    def get_text(self) -> str:
        self._flush()
        time_re = re.compile(r"^\d{2}:\d{2}:\d{2}$")
        merged: list[str] = []
        i = 0
        while i < len(self.lines):
            if time_re.match(self.lines[i]) and i + 1 < len(self.lines) and self.lines[i + 1].startswith("<"):
                merged.append(f"{self.lines[i]} {self.lines[i + 1]}")
                i += 2
            else:
                merged.append(self.lines[i])
                i += 1
        return "\n".join(merged)


def _extract_docx(path: Path) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    out: list[str] = []
    for elem in root.iter():
        if elem.tag == f"{ns}p":
            txt = "".join(t.text for t in elem.iter(f"{ns}t") if t.text).strip()
            if txt:
                out.append(txt)
    return "\n".join(out)


def _col_letters_to_idx(col_str: str) -> int:
    idx = 0
    for ch in col_str:
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _extract_xlsx_to_markdown(path: Path) -> str:
    """Convert all non-empty worksheets of a TRPG character sheet (.xlsx) into clean Markdown tables."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.findall(f"{ns}si"):
                shared.append("".join(t.text for t in si.iter(f"{ns}t") if t.text))

        sheet_entries: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            rid_map = {r.attrib["Id"]: r.attrib["Target"].lstrip("/") for r in rels_root if "Id" in r.attrib and "Target" in r.attrib}
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for sh in wb_root.iter(f"{ns}sheet"):
                sname = sh.attrib.get("name", "Sheet")
                rid = sh.attrib.get(f"{rel_ns}id", "")
                target = rid_map.get(rid, "")
                if target and not target.startswith("xl/"):
                    target = f"xl/{target}"
                if target in names:
                    sheet_entries.append((sname, target))

        if not sheet_entries:
            for nm in sorted(names):
                if nm.startswith("xl/worksheets/sheet") and nm.endswith(".xml"):
                    sheet_entries.append((Path(nm).stem, nm))

        md_sections: list[str] = [f"# Excel 角色卡/表格：{path.name}"]
        for sname, target in sheet_entries:
            wroot = ET.fromstring(zf.read(target))
            rows_out: list[list[str]] = []
            for row_el in wroot.iter(f"{ns}row"):
                row_dict: dict[int, str] = {}
                max_c = -1
                for c_el in row_el.findall(f"{ns}c"):
                    ref = c_el.attrib.get("r", "")
                    m_col = re.match(r"([A-Z]+)", ref)
                    c_idx = _col_letters_to_idx(m_col.group(1)) if m_col else (max_c + 1)
                    ctype = c_el.attrib.get("t", "")
                    v_el = c_el.find(f"{ns}v")
                    is_el = c_el.find(f"{ns}is")
                    val = ""
                    if ctype == "s" and v_el is not None and v_el.text and v_el.text.isdigit():
                        si_idx = int(v_el.text)
                        val = shared[si_idx] if 0 <= si_idx < len(shared) else ""
                    elif ctype == "inlineStr" and is_el is not None:
                        val = "".join(t.text for t in is_el.iter(f"{ns}t") if t.text)
                    elif v_el is not None and v_el.text is not None:
                        val = v_el.text
                    val = re.sub(r"\s+", " ", val).strip()
                    if val:
                        row_dict[c_idx] = val
                        if c_idx > max_c:
                            max_c = c_idx
                if row_dict and max_c >= 0:
                    # Compress sparse wide Excel rows into compact key/value pairs if very wide
                    dense = [row_dict.get(i, "") for i in range(min(max_c + 1, 24))]
                    while dense and not dense[-1]:
                        dense.pop()
                    if dense:
                        rows_out.append(dense)

            if not rows_out:
                continue
            md_sections.append(f"\n## 工作表：{sname}")
            for r in rows_out[:250]:
                non_empty = [f"{cell}" for cell in r if cell]
                if non_empty:
                    md_sections.append("- " + " ｜ ".join(non_empty))
        return "\n".join(md_sections)


def _extract_ole2_doc(raw: bytes) -> str:
    if raw[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return ""
    sector_shift = struct.unpack_from("<H", raw, 30)[0]
    sec_size = 1 << sector_shift
    first_dir_sec = struct.unpack_from("<I", raw, 48)[0]
    difat = list(struct.unpack_from("<109I", raw, 76))
    fat_secs = [s for s in difat if s < 0xFFFFFFFE]
    fat: list[int] = []
    for s in fat_secs:
        off = (s + 1) * sec_size
        if off + sec_size <= len(raw):
            fat.extend(struct.unpack_from(f"<{sec_size // 4}I", raw, off))

    def read_chain(start_sec: int) -> bytes:
        buf = bytearray()
        sec = start_sec
        visited: set[int] = set()
        while sec < 0xFFFFFFFE and sec not in visited:
            visited.add(sec)
            off = (sec + 1) * sec_size
            buf.extend(raw[off : off + sec_size])
            sec = fat[sec] if sec < len(fat) else 0xFFFFFFFF
        return bytes(buf)

    dir_bytes = read_chain(first_dir_sec)
    streams: dict[str, bytes] = {}
    for i in range(0, len(dir_bytes), 128):
        entry = dir_bytes[i : i + 128]
        if len(entry) < 128:
            break
        name_len = struct.unpack_from("<H", entry, 64)[0]
        if name_len <= 2:
            continue
        name = entry[: name_len - 2].decode("utf-16le", errors="ignore")
        start_s = struct.unpack_from("<I", entry, 116)[0]
        size = struct.unpack_from("<I", entry, 120)[0]
        if size > 0 and start_s < 0xFFFFFFFE:
            streams[name] = read_chain(start_s)[:size]

    wd = streams.get("WordDocument")
    if not wd or len(wd) < 0x01AA:
        return ""
    flags = struct.unpack_from("<H", wd, 10)[0]
    tbl = streams.get("1Table" if (flags & 0x0200) else "0Table", b"")
    fc_clx = struct.unpack_from("<I", wd, 0x01A2)[0]
    lcb_clx = struct.unpack_from("<I", wd, 0x01A6)[0]
    clx = tbl[fc_clx : fc_clx + lcb_clx]
    pos = 0
    while pos < len(clx) and clx[pos] == 1:
        cb = struct.unpack_from("<H", clx, pos + 1)[0]
        pos += 3 + cb
    if pos < len(clx) and clx[pos] == 2:
        lcb = struct.unpack_from("<I", clx, pos + 1)[0]
        plc = clx[pos + 5 : pos + 5 + lcb]
        n = (lcb - 4) // 12
        cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
        pieces: list[str] = []
        pcd_base = 4 * (n + 1)
        for k in range(n):
            fc_val = struct.unpack_from("<I", plc, pcd_base + k * 8 + 2)[0]
            cp_len = cps[k + 1] - cps[k]
            if fc_val & 0x40000000:
                fc_off = (fc_val & ~0x40000000) // 2
                pieces.append(wd[fc_off : fc_off + cp_len].decode("cp1252", errors="replace"))
            else:
                fc_off = fc_val
                pieces.append(wd[fc_off : fc_off + cp_len * 2].decode("utf-16le", errors="replace"))
        return "\n".join(l.strip() for l in "".join(pieces).replace("\r", "\n").splitlines() if l.strip())
    return ""


def _extract_pdf(path: Path) -> tuple[str, int]:
    """Extract PDF rulebook text with `[第 N 页]` markers so rule searches locate exact pages."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return f"[PDF 文件: {path.name} — 正在等待 pypdf 解析组件加载]", 0

    reader = PdfReader(str(path))
    pages_txt: list[str] = [f"# PDF 规则/设定文档：{path.name}（共 {len(reader.pages)} 页）"]
    for idx, page in enumerate(reader.pages, 1):
        try:
            pt = (page.extract_text() or "").strip()
        except Exception:
            pt = ""
        if pt:
            pages_txt.append(f"\n## [第 {idx} 页]\n{pt}")
    return "\n".join(pages_txt), len(reader.pages)


def ingest_file(path: Path) -> dict[str, Any]:
    """Parse any uploaded TRPG document (.doc/.mht/.docx/.xlsx/.pdf/.txt/.md) into clean UTF-8 Markdown/text."""
    ext = path.suffix.lower()
    raw = path.read_bytes()
    doc_kind = "text"
    page_count = 0

    if ext == ".pdf" or raw[:4] == b"%PDF":
        doc_kind = "pdf_rulebook"
        text, page_count = _extract_pdf(path)
    elif raw[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(path) as zf:
            znames = set(zf.namelist())
        if "xl/workbook.xml" in znames:
            doc_kind = "xlsx_sheet"
            text = _extract_xlsx_to_markdown(path)
        elif "word/document.xml" in znames:
            doc_kind = "docx"
            text = _extract_docx(path)
        else:
            doc_kind = "zip_archive"
            text = f"[压缩包文件 {path.name}，内含 {len(znames)} 个文件]"
    elif raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        doc_kind = "word_ole2_doc"
        text = _extract_ole2_doc(raw)
    elif b"Mime-Version:" in raw[:1024] or b"MIME-Version:" in raw[:1024]:
        doc_kind = "sealdice_mht_log"
        msg = email.message_from_bytes(raw)
        parts: list[str] = []
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                p = _BlockHTMLParser()
                p.feed(payload.decode(charset, errors="replace"))
                parts.append(p.get_text())
        text = "\n".join(parts)
    elif b"<html" in raw[:2048].lower() or b"<!doctype html" in raw[:2048].lower():
        doc_kind = "html_log"
        for enc in ("utf-8", "gb18030"):
            try:
                h_str = raw.decode(enc)
                break
            except Exception:
                h_str = raw.decode("utf-8", errors="replace")
        p = _BlockHTMLParser()
        p.feed(h_str)
        text = p.get_text()
    else:
        doc_kind = "markdown_or_txt"
        text = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        if not text:
            text = raw.decode("utf-8", errors="replace")

    lines = [l for l in text.splitlines() if l.strip()]
    return {
        "file_name": path.name,
        "doc_kind": doc_kind,
        "page_count": page_count,
        "char_count": len(text),
        "line_count": len(lines),
        "preview": "\n".join(lines[:20])[:800],
        "text": text,
    }


def slice_relevant_chunks(full_text: str, query: str, max_chars: int = 18000) -> str:
    """Smart context window slicer for huge rulebooks/logs: returns full text if short, or top matching sections for huge files."""
    if len(full_text) <= max_chars:
        return full_text
    tokens = [tok.lower() for tok in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9_]{2,}", query or "") if len(tok) >= 2]
    if not tokens:
        half = max_chars // 2
        return full_text[:half] + f"\n\n... [中间省略 {len(full_text) - max_chars} 字，可在提问时指明具体章节或关键词精准检索] ...\n\n" + full_text[-half:]

    # Split into ~1800-char paragraphs/page chunks and rank by keyword hit density
    paras = re.split(r"\n(?=#{1,3} |\d{2}:\d{2}:\d{2}|\[20\d{2}-)", full_text)
    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for p in paras:
        if cur_len + len(p) > 1800 and cur:
            chunks.append("\n".join(cur))
            cur = [p]
            cur_len = len(p)
        else:
            cur.append(p)
            cur_len += len(p)
    if cur:
        chunks.append("\n".join(cur))

    scored: list[tuple[int, int, str]] = []
    for idx, ch in enumerate(chunks):
        chl = ch.lower()
        score = sum(chl.count(t) * (3 if len(t) >= 3 else 1) for t in tokens)
        if score > 0:
            scored.append((score, -idx, ch))

    if not scored:
        return full_text[:max_chars] + f"\n\n... [文档共 {len(full_text)} 字，当前截取前 {max_chars} 字] ..."

    scored.sort(reverse=True)
    picked_indices: list[int] = []
    budget = max_chars
    for _sc, neg_idx, ch in scored:
        if budget <= 0:
            break
        picked_indices.append(-neg_idx)
        budget -= len(ch)
    picked_indices.sort()
    body = "\n\n---\n\n".join(chunks[i] for i in picked_indices)
    return f"[已从 {len(full_text)} 字长文档中按提问关键词精准检索出最相关的 {len(picked_indices)} 个片段]\n\n{body}"
