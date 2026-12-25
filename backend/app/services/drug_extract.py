"""Extract only recognized Word table cells and section bodies. No document persistence."""

from __future__ import annotations

import io
import re
import unicodedata
from collections import defaultdict
from zipfile import BadZipFile, ZipFile

from lxml import etree as ET

LIMIT = 40 * 1024 * 1024
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TEXT_PATH = "{urn:schemas-microsoft-com:vml}textpath"
DRAFT = re.compile(r"草稿|评审候选稿|非临床交付|仅供评审|未审核初稿|(?<![a-z])draft(?![a-z])", re.I)
WORD_NOTICES = re.compile(r"word/(?:header[^/]*|footer[^/]*|footnotes|endnotes)\.xml", re.I)
GENE = r"[A-Z][A-Z0-9.-]{0,39}"
C = r"c\.[*+0-9_-]+[a-zA-Z0-9_*+>\-]*"
P = r"p\.(?:\([a-zA-Z0-9_*?=\-]+\)|[a-zA-Z0-9_*?=\-]+)"
SITE = re.compile(rf"({C})[,;/]({P})")
HEADER = re.compile(rf"({GENE}):({C})[,;/]({P})")
TRANSCRIPT = re.compile(r"(?:NM|NR|XM|ENST)_?\d+(?:\.\d+)?")
SENSITIVE = re.compile(
    r"姓名|样本编?号|送检编?号|病例号|住院号|身份证|报告编?号|病历|床号|联系方式|手机号|出生日期|"
    r"患者[：:]|[\u4e00-\u9fff]{2,4}(?:女士|先生)|[\w.-]+@[\w.-]+|"
    r"(?:LZ|MLJY|SAMPLE|CASE)[-_]?\d{4,}|(?<!\d)1[3-9]\d{9}(?!\d)|\d{15,}|"
    r"(?:送检|采样|收样|检测|报告|入院)日期|(?:该样本|本例|受检者|该患者).{0,10}(?:频率|丰度)[为：:]?\s*\d+(?:\.\d+)?%",
    re.I,
)
DIAGNOSES = {
    "lung": ("肺腺癌", "肺鳞癌", "非小细胞肺癌", "小细胞肺癌", "肺癌"),
    "crc": ("结直肠癌", "结肠癌", "直肠癌", "结肠腺癌", "直肠腺癌", "结直肠腺癌"),
    "gastric": ("胃癌", "胃腺癌"),
    "ovarian": ("卵巢癌",),
    "endometrial": ("子宫内膜癌",),
    "solid": ("乳腺癌", "肝癌", "甲状腺癌", "胰腺癌", "前列腺癌", "食管癌", "胆管癌", "黑色素瘤"),
}


def diagnoses(panel_id):
    family = panel_id.split("_")[0]
    if family == "solid":
        return [d for values in DIAGNOSES.values() for d in values]
    return list(DIAGNOSES.get(family, ()))


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def _text(node):
    # A run boundary may only change the font. Only explicit Word breaks separate drugs.
    return "".join(
        (part.text or "") if part.tag == W + "t" else " " if part.tag == W + "tab" else "\n"
        for part in node.iter(W + "t", W + "br", W + "cr", W + "tab")
    ).strip()


def reject_draft(text):
    value = unicodedata.normalize("NFKC", text)
    if DRAFT.search(value) or DRAFT.search(re.sub(r"[\s\u200b\ufeff]+", "", value)):
        raise ValueError("检测到草稿或评审标识，请上传已定稿的脱敏报告")


def _read_part(doc, member):
    if member.flag_bits & 1:
        raise ValueError("不支持加密报告")
    root = ET.fromstring(
        doc.read(member),
        parser=ET.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
    )
    if root.getroottree().docinfo.doctype:
        raise ValueError("不支持含 DTD 的报告")
    reject_draft(_text(root))
    for watermark in root.iter(TEXT_PATH):
        reject_draft(watermark.get("string", ""))
    return root


def _word(raw):
    try:
        with ZipFile(io.BytesIO(raw)) as doc:
            if len(doc.infolist()) > 3000 or doc.namelist().count("word/document.xml") != 1:
                raise ValueError("不是可识别的 Word 报告")
            member = doc.getinfo("word/document.xml")
            if member.file_size > 12 * 1024 * 1024:
                raise ValueError("报告正文过大")
            root = _read_part(doc, member)
            body = root.find(W + "body")
            if body is None or len(body) > 20000:
                raise ValueError("无法解析正文")
            notices = [p for p in doc.infolist() if WORD_NOTICES.fullmatch(p.filename)]
            if sum(p.file_size for p in notices) > 12 * 1024 * 1024:
                raise ValueError("报告页眉、页脚或注释过大")
            for part in notices:
                _read_part(doc, part)
            return body
    except (BadZipFile, RuntimeError, ET.XMLSyntaxError, OSError, NotImplementedError) as exc:
        raise ValueError("文件损坏或格式不支持，请另存为 .docx") from exc


def _rows(table):
    previous = {}
    for row in table.findall(W + "tr"):
        cells, merged = [], set()
        for i, cell in enumerate(row.findall(W + "tc")):
            merge = cell.find(W + "tcPr/" + W + "vMerge")
            text = "\n".join(filter(None, (_text(p) for p in cell.findall(W + "p"))))
            if merge is not None and merge.get(W + "val") != "restart":
                text = previous.get(i, "")
                merged.add(i)
            cells.append(text)
        previous = dict(enumerate(cells))
        yield cells, merged


def _drug_rows(rows, table_no):
    """Prefer the detailed table. Never infer a drug from a blank unmerged cell."""
    for offset, (head, _) in enumerate(rows[:2]):

        def col(*keys):
            return next((i for i, h in enumerate(head) if any(k in compact(h) for k in keys)), None)

        site, tr = col("位点", "HGVS"), col("转录本")
        benefit, caution = col("潜在获益", "敏感药物"), col("耐药", "慎重药物", "慎用")
        gene_col = col("基因名称", "基因名", "基因")
        if gene_col is None:
            gene_col = 0
        c_col, p_col = (
            col("核苷酸变化", "cHGVS", "c.HGVS"),
            col("氨基酸变化", "蛋白变化", "pHGVS", "p.HGVS"),
        )
        split_site = c_col is not None and p_col is not None and c_col != p_col
        if (site is None and not split_site) or benefit is None or benefit == site:
            continue
        groups, skipped = [], 0
        previous = None
        for index, (cells, merged) in enumerate(rows[offset + 1 :], offset + 2):
            if len(cells) != len(head):
                previous = None
                continue

            def drug(i):
                if i is None or compact(cells[i]) in {"--", "-", "无", "未见", "无相关药物", "/"}:
                    return ""
                return cells[i]

            good, bad = drug(benefit), drug(caution)
            if not (good or bad):
                previous = None
                continue
            gene = compact(cells[gene_col]).upper()
            joined = cells[c_col] + "," + cells[p_col] if split_site else cells[site]
            loc = SITE.fullmatch(compact(joined))
            continuation = bool((benefit in merged and good) or (caution in merged and bad))
            transcript = compact(cells[tr]) if tr is not None else ""
            if (
                not re.fullmatch(GENE, gene)
                or not loc
                or "?" in loc[2]
                or re.search("待报告组审|待复核|临床信息未核实|伴随诊断状态未明确", good + bad)
                or (transcript and not TRANSCRIPT.fullmatch(transcript))
            ):
                # Never leave the first half of a merged group as a single-site match.
                if continuation and previous:
                    groups.remove(previous)
                skipped += 1
                previous = None
                continue
            locus = {"c": loc[1], "p": loc[2], "transcript": transcript}
            if continuation:
                if (
                    not previous
                    or previous["gene"] != gene
                    or previous["benefit"] != good
                    or previous["caution"] != bad
                ):
                    if previous:
                        groups.remove(previous)
                    previous = None
                    skipped += 1
                    continue
                previous["loci"].append(locus)
            else:
                previous = dict(
                    gene=gene,
                    loci=[locus],
                    benefit=good,
                    caution=bad,
                    location=f"T{table_no}/R{index}",
                )
                groups.append(previous)
        return tr is not None, groups, skipped
    return None


def _key(gene, loci):
    return tuple(sorted((gene, x["c"], x["p"]) for x in loci))


def _narratives(body):
    """Bind paragraphs only inside explicitly delimited gene/therapy sections."""
    variants, drugs = {}, defaultdict(list)
    key = None
    mode = ""
    for n, node in enumerate(body, 1):
        if node.tag != W + "p":
            key = None
            continue
        text = _text(node)
        if not text:
            continue
        s = compact(text)
        if (
            re.search(r"阅读说明|参考文献|负相关靶向|第四部分|^附录|^\d+\.\d+[^0-9]", s)
            and len(s) < 65
        ):
            key = None
            continue
        hits = HEADER.findall(s)
        if hits and len(s) < 280 and ("相应" in s or "突变相关" in s) and "药物" in s:
            key = tuple(sorted(hits))
            mode = "name"
            continue
        if len(hits) == 1 and len(s) < 100 and ("%" in s or s.rstrip().endswith(hits[0][2])):
            key = tuple(hits)
            mode = "gene"
            continue
        if not key:
            continue
        if s in {"基因简介:", "基因变异说明:", "基因变异解析:"}:
            mode = "analysis" if s == "基因变异解析:" else "gene"
        elif s in {"基因变异与药物关联分析:", "变异与药物关联分析:"}:
            mode = "relation"
        elif s == "药物疗效临床解析:":
            mode = "clinical"
        elif s.endswith(":") or "用药提示解析" in s or "靶向/免疫药物解析" in s:
            key = None
        elif mode == "analysis":
            variants.setdefault(key, []).append(text)
        elif mode == "name" or (
            mode == "clinical"
            and n < len(body)
            and compact(_text(body[n])) == "基因变异与药物关联分析:"
        ):
            drugs[key].append(dict(drug=text, relation=[], clinical=[]))
            mode = ""
        elif mode in {"relation", "clinical"} and drugs[key]:
            drugs[key][-1][mode].append(text)
    return variants, drugs


def extract(raw: bytes, panel_id: str, diagnosis: str):
    if len(raw) > LIMIT or diagnosis not in diagnoses(panel_id):
        raise ValueError("文件过大或诊断与项目不符")
    body = _word(raw)
    tables, source_dx, identifiers = [], set(), set()
    found_panels = set()
    families = {"肺癌": "lung", "结直肠癌": "crc", "胃癌": "gastric", "泛实体瘤": "solid"}
    for cancer, count in re.findall(
        r"(肺癌|结直肠癌|胃癌|泛实体瘤)(\d{1,4})基因", compact(_text(body))
    ):
        if not panel_id.startswith(families[cancer] + "_"):
            raise ValueError("原报告与所选项目癌种不符")
        found_panels.add(count)
    size = re.search(r"_(\d+)(?:_|$)", panel_id)
    if found_panels and size and found_panels != {size[1]}:
        raise ValueError("原报告项目与所选基因数不一致")
    for i, table in enumerate(body.findall(W + "tbl"), 1):
        rows = list(_rows(table))
        for cells, _ in rows[:8]:
            for j, v in enumerate(cells[:-1]):
                if compact(v).rstrip(":") in {
                    "姓名",
                    "送检编号",
                    "样本编号",
                    "报告编号",
                    "住院号",
                    "患者姓名",
                    "样本号",
                    "病理号",
                }:
                    identifier = compact(cells[j + 1])
                    if len(identifier) >= 2 and identifier not in {"--", "未知", "未提供"}:
                        identifiers.add(identifier)
                if compact(v).rstrip(":") in {"临床诊断", "病理诊断"} and compact(
                    cells[j + 1]
                ) not in {"", "-", "--"}:
                    source_dx.add(compact(cells[j + 1]))
        found = _drug_rows(rows, i)
        if found:
            tables.append(found)
    if source_dx and source_dx != {diagnosis}:
        raise ValueError("原报告诊断与所选范围不一致，请单独核对")
    variants, drugs = _narratives(body)
    picked = [t for t in tables if t[0]] or tables
    skipped = sum(t[2] for t in picked)
    results = []
    for _, groups, _ in picked:
        for row in groups:
            key = _key(row["gene"], row["loci"])
            row["analysis"] = "\n".join(line for hit in key for line in variants.get((hit,), []))
            row["blocks"] = [
                dict(
                    drug=d["drug"],
                    relation="\n".join(d["relation"]),
                    clinical="\n".join(d["clinical"]),
                )
                for d in drugs.get(key, [])
                if d["relation"] or d["clinical"]
            ]
            row["dx_verified"] = bool(source_dx)
            payload = str(row)
            # A manual break must not hide a patient identifier from the privacy filter.
            joined = payload.replace("\\n", "").replace("\\r", "")
            if (
                any(token in compact(joined) for token in identifiers)
                or any(
                    term in joined for term in ("【待报告组审】", "__PART3_MARKER__", "{{", "{%")
                )
                or SENSITIVE.search(payload)
                or SENSITIVE.search(joined)
                or len(payload) > 70000
                or len(results) >= 250
            ):
                skipped += 1
                continue
            results.append(row)
    return results, skipped
