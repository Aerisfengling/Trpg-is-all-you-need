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
        self._skip_counts: dict[str, int] = {"style": 0, "script": 0, "head": 0}

    @property
    def _is_skipping(self) -> bool:
        return any(v > 0 for v in self._skip_counts.values())

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = (tag or "").lower()
        if t in self._skip_counts:
            self._skip_counts[t] += 1
        elif t == "body":
            # Guard against unclosed <head>/<style> in malformed exported HTML logs swallowing the entire body
            self._skip_counts["head"] = 0
            self._skip_counts["style"] = 0
            self._flush()
        elif t in ("p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4"):
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        t = (tag or "").lower()
        if t in self._skip_counts:
            self._skip_counts[t] = max(0, self._skip_counts[t] - 1)
        elif t in ("p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self._is_skipping:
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


_HTML_NOISE_BLOCK_RE = re.compile(r"<(script|style|head)\b[^>]*>[\s\S]*?</\1\s*>", re.IGNORECASE)
_HTML_UNCLOSED_NOISE_RE = re.compile(
    r"<(style|script)\b[^>]*>(?![\s\S]*?</\1\s*>)[\s\S]*?(?=<body\b|$)",
    re.IGNORECASE,
)


def _extract_html_text(html_str: str) -> str:
    cleaned = _HTML_NOISE_BLOCK_RE.sub("\n", html_str or "")
    cleaned = _HTML_UNCLOSED_NOISE_RE.sub("\n", cleaned)
    p = _BlockHTMLParser()
    p.feed(cleaned)
    return p.get_text()


def _text_readability_score(txt: str) -> tuple[int, float]:
    """Score decoded text quality (higher is better): penalize C0 control chars & surrogates, reward common CJK/ASCII."""
    sample = txt[:4096]
    if not sample:
        return (-1000, 0.0)
    ctrl_bad = 0
    cjk_cnt = 0
    normal_cnt = 0
    weird_cnt = 0
    for ch in sample:
        o = ord(ch)
        if 0xD800 <= o <= 0xDFFF or o == 0xFFFD:
            ctrl_bad += 10
        elif (0x01 <= o <= 0x08) or (0x0E <= o <= 0x1F) or o == 0x00:
            ctrl_bad += 5
        elif 0x4E00 <= o <= 0x9FA5:
            cjk_cnt += 1
            normal_cnt += 1
        elif (0x20 <= o <= 0x7E) or ch in "\r\n\t" or (0x3000 <= o <= 0x303F) or (0xFF00 <= o <= 0xFFEF):
            normal_cnt += 1
        else:
            weird_cnt += 1
    n = len(sample)
    cjk_ratio = cjk_cnt / n
    score = int((normal_cnt / n) * 1000) + int(cjk_ratio * 350) - ctrl_bad * 120 - int((weird_cnt / n) * 600)
    return (score, cjk_ratio)


def _decode_text_bytes_auto(raw: bytes) -> str:
    """Decode text/HTML bytes cleanly across UTF-16 (LE/BE with or without BOM), UTF-8-sig, UTF-8, and GB18030."""
    if not raw:
        return ""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        for enc in ("utf-16", "utf-16-le", "utf-16-be"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
    if len(raw) >= 4 and len(raw) % 2 == 0 and b"\x00" in raw[:256]:
        head = raw[:256]
        even_nulls = sum(1 for i in range(0, len(head), 2) if head[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(head), 2) if head[i] == 0)
        order = ("utf-16-be", "utf-16-le") if even_nulls > odd_nulls else ("utf-16-le", "utf-16-be")
        for enc in order:
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue

    utf8_txt: str | None = None
    for enc in ("utf-8-sig", "utf-8"):
        try:
            utf8_txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue

    if utf8_txt is not None:
        # Guard against BOM-less pure-CJK UTF-16LE/BE accidentally decoding as valid ASCII/UTF-8 with control chars or gibberish
        if len(raw) >= 4 and len(raw) % 2 == 0:
            s_u8, cjk_u8 = _text_readability_score(utf8_txt)
            has_c0 = any((0x01 <= ord(c) <= 0x08) or (0x0E <= ord(c) <= 0x1F) for c in utf8_txt[:512])
            if has_c0 or (cjk_u8 < 0.1 and s_u8 < 820):
                best_txt = utf8_txt
                best_sc = s_u8
                for enc in ("utf-16-le", "utf-16-be"):
                    try:
                        cand = raw.decode(enc)
                    except UnicodeDecodeError:
                        continue
                    sc_c, cjk_c = _text_readability_score(cand)
                    if cjk_c >= 0.5 and sc_c > best_sc + 120:
                        best_txt = cand
                        best_sc = sc_c
                return best_txt
        return utf8_txt

    candidates: list[tuple[int, str]] = []
    for enc in ("gb18030", "utf-16-le", "utf-16-be"):
        if enc.startswith("utf-16") and (len(raw) < 4 or len(raw) % 2 != 0):
            continue
        try:
            cand = raw.decode(enc)
            sc_c, _ = _text_readability_score(cand)
            candidates.append((sc_c, cand))
        except UnicodeDecodeError:
            continue
    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]
    return raw.decode("utf-8", errors="replace")


def _looks_like_html_document(path: Path, raw: bytes) -> bool:
    if path.suffix.lower() in (".html", ".htm"):
        return True
    head_bytes = raw[:2048]
    low_b = head_bytes.lower()
    if b"<html" in low_b or b"<!doctype html" in low_b:
        return True
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in head_bytes[:128]:
        head_str = _decode_text_bytes_auto(raw[:4096]).lower()
        if "<html" in head_str or "<!doctype html" in head_str:
            return True
    return False


_MAX_OOXML_MEMBER_BYTES = 32 * 1024 * 1024
_MAX_OLE2_STREAM_BYTES = 48 * 1024 * 1024


def _read_zip_member_bounded(zf: zipfile.ZipFile, member_name: str, max_bytes: int = _MAX_OOXML_MEMBER_BYTES) -> bytes:
    """Read a zip member in bounded chunks so zip-bomb XML entries never OOM `ET.fromstring`."""
    info = zf.getinfo(member_name)
    if info.file_size > max_bytes:
        raise ValueError(f"文档内部 XML 节点超出安全解析体积上限 ({max_bytes // (1024 * 1024)}MB): {member_name}")
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as fp:
        while True:
            buf = fp.read(65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError(f"文档内部 XML 解压真实体积超出安全上限 ({max_bytes // (1024 * 1024)}MB): {member_name}")
            chunks.append(buf)
    return b"".join(chunks)


def _extract_docx(path: Path) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    with zipfile.ZipFile(path) as zf:
        xml_bytes = _read_zip_member_bounded(zf, "word/document.xml")
    root = ET.fromstring(xml_bytes)
    out: list[str] = []
    for p_el in root.iter(f"{ns}p"):
        parts: list[str] = []
        for child in p_el.iter():
            if child.tag == f"{ns}t" and child.text:
                parts.append(child.text)
            elif child.tag in (f"{ns}br", f"{ns}cr"):
                parts.append("\n")
        txt = "".join(parts).strip()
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
            sroot = ET.fromstring(_read_zip_member_bounded(zf, "xl/sharedStrings.xml"))
            for si in sroot.findall(f"{ns}si"):
                shared.append("".join(t.text for t in si.iter(f"{ns}t") if t.text))

        sheet_entries: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(_read_zip_member_bounded(zf, "xl/_rels/workbook.xml.rels"))
            rid_map = {r.attrib["Id"]: r.attrib["Target"].lstrip("/") for r in rels_root if "Id" in r.attrib and "Target" in r.attrib}
            wb_root = ET.fromstring(_read_zip_member_bounded(zf, "xl/workbook.xml"))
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
            wroot = ET.fromstring(_read_zip_member_bounded(zf, target))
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
                    # Preserve ALL non-empty cells across wide TRPG grid sheets (e.g. COC7th / DND5E sheets spanning A..BM)
                    non_empty_cells = [val for _, val in sorted(row_dict.items()) if val][:48]
                    if non_empty_cells:
                        rows_out.append(non_empty_cells)

            if not rows_out:
                continue
            md_sections.append(f"\n## 工作表：{sname}")
            max_rows = 1500
            for r in rows_out[:max_rows]:
                non_empty = [f"{cell}" for cell in r if cell]
                if non_empty:
                    md_sections.append("- " + " ｜ ".join(non_empty))
            if len(rows_out) > max_rows:
                md_sections.append(f"> … [本工作表共 {len(rows_out)} 行，已截取前 {max_rows} 行]")
        return "\n".join(md_sections)


def _extract_ole2_doc(raw: bytes) -> str:
    if len(raw) < 512 or raw[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return ""
    sector_shift = struct.unpack_from("<H", raw, 30)[0]
    if sector_shift not in (9, 12):
        return ""
    sec_size = 1 << sector_shift
    first_dir_sec = struct.unpack_from("<I", raw, 48)[0]
    difat = list(struct.unpack_from("<109I", raw, 76))
    fat_secs = [s for s in difat if s < 0xFFFFFFFE]
    fat: list[int] = []
    for s in fat_secs:
        off = (s + 1) * sec_size
        if 0 <= off and off + sec_size <= len(raw):
            fat.extend(struct.unpack_from(f"<{sec_size // 4}I", raw, off))

    def read_chain(start_sec: int, max_len: int = _MAX_OLE2_STREAM_BYTES) -> bytes:
        buf = bytearray()
        sec = start_sec
        visited: set[int] = set()
        while sec < 0xFFFFFFFE and sec not in visited and len(buf) < max_len:
            visited.add(sec)
            off = (sec + 1) * sec_size
            if off < 0 or off >= len(raw):
                break
            buf.extend(raw[off : min(len(raw), off + sec_size)])
            sec = fat[sec] if sec < len(fat) else 0xFFFFFFFF
        return bytes(buf[:max_len])

    dir_bytes = read_chain(first_dir_sec, max_len=4 * 1024 * 1024)
    streams: dict[str, bytes] = {}
    for i in range(0, len(dir_bytes), 128):
        entry = dir_bytes[i : i + 128]
        if len(entry) < 128:
            break
        name_len = struct.unpack_from("<H", entry, 64)[0]
        if name_len <= 2 or name_len > 64:
            continue
        name = entry[: name_len - 2].decode("utf-16le", errors="ignore")
        start_s = struct.unpack_from("<I", entry, 116)[0]
        size = min(_MAX_OLE2_STREAM_BYTES, struct.unpack_from("<I", entry, 120)[0])
        if size > 0 and start_s < 0xFFFFFFFE:
            streams[name] = read_chain(start_s, max_len=size)[:size]

    wd = streams.get("WordDocument")
    if not wd or len(wd) < 0x01AA:
        return ""
    flags = struct.unpack_from("<H", wd, 10)[0]
    tbl = streams.get("1Table" if (flags & 0x0200) else "0Table", b"")
    fc_clx = struct.unpack_from("<I", wd, 0x01A2)[0]
    lcb_clx = struct.unpack_from("<I", wd, 0x01A6)[0]
    if fc_clx >= len(tbl) or lcb_clx == 0 or lcb_clx > _MAX_OLE2_STREAM_BYTES:
        return ""
    clx = tbl[fc_clx : min(len(tbl), fc_clx + lcb_clx)]
    pos = 0
    while pos + 3 <= len(clx) and clx[pos] == 1:
        cb = struct.unpack_from("<H", clx, pos + 1)[0]
        pos += 3 + cb
    if pos + 5 <= len(clx) and clx[pos] == 2:
        lcb = struct.unpack_from("<I", clx, pos + 1)[0]
        if lcb < 4 or pos + 5 + lcb > len(clx):
            return ""
        plc = clx[pos + 5 : pos + 5 + lcb]
        n = (lcb - 4) // 12
        if n <= 0 or n > 200_000 or 4 * (n + 1) + n * 8 > len(plc):
            return ""
        cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
        pieces: list[str] = []
        pcd_base = 4 * (n + 1)
        for k in range(n):
            if cps[k + 1] <= cps[k]:
                continue
            fc_val = struct.unpack_from("<I", plc, pcd_base + k * 8 + 2)[0]
            cp_len = min(cps[k + 1] - cps[k], _MAX_OLE2_STREAM_BYTES)
            if fc_val & 0x40000000:
                fc_off = (fc_val & ~0x40000000) // 2
                if fc_off < len(wd):
                    pieces.append(wd[fc_off : min(len(wd), fc_off + cp_len)].decode("cp1252", errors="replace"))
            else:
                fc_off = fc_val
                if fc_off < len(wd):
                    pieces.append(wd[fc_off : min(len(wd), fc_off + cp_len * 2)].decode("utf-16le", errors="replace"))
        return "\n".join(l.strip() for l in "".join(pieces).replace("\r", "\n").splitlines() if l.strip())
    return ""


def _extract_pdf(path: Path) -> tuple[str, int]:
    """Extract PDF rulebook text with `[第 N 页]` markers so rule searches locate exact pages."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return f"[PDF 文件: {path.name} — 正在等待 pypdf 解析组件加载]", 0

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        return f"[PDF 文件解析失败: {path.name} — 文件可能已损坏或截断 ({type(exc).__name__})]", 0

    try:
        if getattr(reader, "is_encrypted", False):
            dec = 0
            try:
                dec = reader.decrypt("")
            except Exception:
                dec = 0
            if not dec:
                return f"[PDF 文件已加密: {path.name} — 该 PDF 受密码保护，请先解除密码后再导入]", 0
    except Exception:
        return f"[PDF 文件已加密或受保护: {path.name} — 请先解除密码后再导入]", 0

    try:
        pages = list(reader.pages)
    except Exception as exc:
        return f"[PDF 页面结构读取失败: {path.name} — 文件可能已损坏或截断 ({type(exc).__name__})]", 0

    total_pages = len(pages)
    extracted_pages = 0
    pages_txt: list[str] = [f"# PDF 规则/设定文档：{path.name}（共 {total_pages} 页）"]
    for idx, page in enumerate(pages, 1):
        try:
            pt = (page.extract_text() or "").strip()
        except Exception:
            pt = ""
        if pt:
            extracted_pages += 1
            pages_txt.append(f"\n## [第 {idx} 页]\n{pt}")
    if total_pages > 0 and extracted_pages == 0:
        pages_txt.append("\n> ⚠️ 提示：未能提取到任何文字层内容，疑似纯扫描图片版 PDF，请先 OCR 识别后再导入。")
    return "\n".join(pages_txt), total_pages


def ingest_file(path: Path) -> dict[str, Any]:
    """Parse any uploaded TRPG document (.doc/.mht/.docx/.xlsx/.pdf/.txt/.md) into clean UTF-8 Markdown/text."""
    ext = path.suffix.lower()
    with path.open("rb") as fp:
        head = fp.read(2048)
    doc_kind = "text"
    page_count = 0

    if ext == ".pdf" or head[:4] == b"%PDF":
        doc_kind = "pdf_rulebook"
        text, page_count = _extract_pdf(path)
    elif head[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(path) as zf:
                znames = set(zf.namelist())
        except (zipfile.BadZipFile, OSError) as exc:
            doc_kind = "zip_archive"
            text = f"[压缩/Office 文件解析失败: {path.name} — 文件可能已损坏 ({type(exc).__name__})]"
        else:
            if "xl/workbook.xml" in znames:
                doc_kind = "xlsx_sheet"
                text = _extract_xlsx_to_markdown(path)
            elif "word/document.xml" in znames:
                doc_kind = "docx"
                text = _extract_docx(path)
            else:
                doc_kind = "zip_archive"
                text = f"[压缩包文件 {path.name}，内含 {len(znames)} 个文件]"
    else:
        raw = path.read_bytes()
        if raw[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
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
                    parts.append(_extract_html_text(payload.decode(charset, errors="replace")))
            text = "\n".join(parts)
        elif _looks_like_html_document(path, raw):
            doc_kind = "html_log"
            h_str = _decode_text_bytes_auto(raw)
            text = _extract_html_text(h_str)
        else:
            doc_kind = "markdown_or_txt"
            text = _decode_text_bytes_auto(raw)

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


_CN_STOPWORD_SPLIT_RE = re.compile(
    r"[的了着过吗呢吧啊呀么是在有和与及或把被让给对从向到里中上下多少什么怎么如何哪些哪个为什么请问关于是否能否可以需要会要]+"
)


def _extract_weighted_query_tokens(query: str) -> list[tuple[str, int]]:
    """Zero-dependency Chinese phrase + 2/3-gram + ASCII keyword extractor so natural Chinese questions match rulebooks accurately."""
    q = (query or "").strip()
    if not q:
        return []
    weights: dict[str, int] = {}

    def _add(tok: str, w: int) -> None:
        t = tok.strip().lower()
        if len(t) >= 2 and w > weights.get(t, 0):
            weights[t] = w

    # 1. ASCII / numeric tokens (e.g. DND5e, 3d6, SAN, HP)
    for tok in re.findall(r"[A-Za-z0-9_]{2,}", q):
        _add(tok, 4 if len(tok) >= 3 else 2)

    # 2. Chinese content phrases split by common function/question words + sliding 2-gram / 3-gram
    for cjk_run in re.findall(r"[\u4e00-\u9fff]{2,}", q):
        phrases = [p for p in _CN_STOPWORD_SPLIT_RE.split(cjk_run) if len(p) >= 2]
        if not phrases:
            phrases = [cjk_run]
        for ph in phrases:
            if 2 <= len(ph) <= 8:
                _add(ph, 5 if len(ph) >= 3 else 3)
            if len(ph) >= 3:
                for n, w in ((3, 3), (2, 1)):
                    for i in range(0, len(ph) - n + 1):
                        _add(ph[i : i + n], w)

    return list(weights.items())


def _split_into_bounded_chunks(full_text: str, max_chunk_chars: int = 1600) -> list[str]:
    """Split huge documents (even headerless `.docx`/`.txt`) into bounded <=1800-char chunks."""
    paras = re.split(r"\n(?=#{1,3} |\d{2}:\d{2}:\d{2}|\[20\d{2}-)", full_text)
    fine_parts: list[str] = []
    for p in paras:
        if len(p) <= max_chunk_chars:
            fine_parts.append(p)
            continue
        # Sub-split long headerless blocks by blank lines -> newlines -> fixed window
        sub_blocks = p.split("\n\n")
        for sb in sub_blocks:
            if len(sb) <= max_chunk_chars:
                fine_parts.append(sb)
                continue
            lines_b = sb.split("\n")
            acc: list[str] = []
            acc_len = 0
            for ln in lines_b:
                if len(ln) > max_chunk_chars:
                    if acc:
                        fine_parts.append("\n".join(acc))
                        acc = []
                        acc_len = 0
                    for start in range(0, len(ln), max_chunk_chars):
                        fine_parts.append(ln[start : start + max_chunk_chars])
                elif acc_len + len(ln) + 1 > max_chunk_chars and acc:
                    fine_parts.append("\n".join(acc))
                    acc = [ln]
                    acc_len = len(ln)
                else:
                    acc.append(ln)
                    acc_len += len(ln) + 1
            if acc:
                fine_parts.append("\n".join(acc))

    chunks: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for p in fine_parts:
        if not p:
            continue
        if cur_len + len(p) > 1800 and cur:
            chunks.append("\n".join(cur))
            cur = [p]
            cur_len = len(p)
        else:
            cur.append(p)
            cur_len += len(p)
    if cur:
        chunks.append("\n".join(cur))
    return chunks


def slice_relevant_chunks(full_text: str, query: str, max_chars: int = 18000) -> str:
    """Smart context window slicer for huge rulebooks/logs: returns full text if short, or top matching sections for huge files."""
    if len(full_text) <= max_chars:
        return full_text
    weighted_tokens = _extract_weighted_query_tokens(query)
    if not weighted_tokens:
        half = max_chars // 2
        return full_text[:half] + f"\n\n... [中间省略 {len(full_text) - max_chars} 字，可在提问时指明具体章节或关键词精准检索] ...\n\n" + full_text[-half:]

    chunks = _split_into_bounded_chunks(full_text, max_chunk_chars=1600)

    scored: list[tuple[int, int, str]] = []
    for idx, ch in enumerate(chunks):
        chl = ch.lower()
        score = 0
        distinct_hits = 0
        for tok, w in weighted_tokens:
            cnt = chl.count(tok)
            if cnt > 0:
                distinct_hits += 1
                score += min(cnt, 5) * w
        if score > 0:
            # Bonus for hitting multiple distinct query concepts in the same chunk
            score += distinct_hits * 2
            scored.append((score, -idx, ch))

    if not scored:
        return full_text[:max_chars] + f"\n\n... [文档共 {len(full_text)} 字，当前截取前 {max_chars} 字] ..."

    scored.sort(reverse=True)
    picked_indices: list[int] = []
    budget = max_chars
    for _sc, neg_idx, ch in scored:
        if budget <= 0:
            break
        if len(ch) > budget and picked_indices:
            continue
        picked_indices.append(-neg_idx)
        budget -= len(ch)
    if not picked_indices:
        picked_indices.append(-scored[0][1])
    picked_indices.sort()
    body = "\n\n---\n\n".join(chunks[i] for i in picked_indices)
    if len(body) > max_chars + 400:
        body = body[:max_chars] + "\n…"
    return f"[已从 {len(full_text)} 字长文档中按提问关键词精准检索出最相关的 {len(picked_indices)} 个片段]\n\n{body}"
