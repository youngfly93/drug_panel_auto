"""
模板渲染器

负责使用docxtpl渲染Docx模板。
"""

import os
import tempfile
from pathlib import Path
from typing import Any, Optional, Sequence

from docx import Document

from reportgen.core.processors import (
    CRITICAL_DOCX_PROCESSOR_NAMES,
    ProcessorContext,
    build_docx_processors,
    run_processors,
)
from reportgen.core.template_contract import (
    declared_validation_to_dict,
    extract_template_contract,
    validate_contract,
    validate_declared_contract,
)
from reportgen.docx_sections import (
    find_reference_section_bounds,
    inspect_structural_marker,
)
from reportgen.models.report_data import ReportData
from reportgen.utils.libreoffice_profile import (
    initialize_libreoffice_profile,
    stabilize_docx_fonts_for_libreoffice_render,
)
from reportgen.utils.logger import get_logger
from reportgen.utils.process_lock import exclusive_file_lock
from reportgen.utils.validators import validate_docx_file


class TemplateRenderer:
    """
    模板渲染器

    使用docxtpl将报告数据填充到Docx模板。
    """

    WORD_REFRESH_TIMEOUT_SECONDS = 20

    def __init__(self, log_file: Optional[str] = None, log_level: str = "INFO"):
        """
        初始化模板渲染器

        Args:
            log_file: 日志文件路径
            log_level: 日志级别
        """
        self.logger = get_logger(log_file=log_file, level=log_level)
        self.last_processor_report: list[dict[str, Any]] = []

    def render(
        self,
        template_path: str,
        report_data: ReportData,
        output_path: str,
        post_processor_names: Optional[Sequence[str]] = None,
        critical_processor_names: Optional[Sequence[str]] = None,
        template_context: Optional[dict[str, Any]] = None,
    ) -> str:
        """
        渲染模板并保存

        Args:
            template_path: 模板文件路径
            report_data: 报告数据
            output_path: 输出文件路径

        Returns:
            输出文件路径

        Raises:
            FileNotFoundError: 模板文件不存在
            ValueError: 渲染失败
        """
        # 验证模板文件
        is_valid, error = validate_docx_file(template_path, must_exist=True)
        if not is_valid:
            self.logger.error("模板文件验证失败", template=template_path, error=error)
            raise FileNotFoundError(error)

        # 验证输出路径
        output_path_obj = Path(output_path)
        output_path_obj.parent.mkdir(parents=True, exist_ok=True)

        self.logger.info("开始渲染模板", template=template_path, output=output_path)
        self.last_processor_report = []
        temporary_output: Optional[Path] = None

        try:
            try:
                from docxtpl import DocxTemplate
            except ModuleNotFoundError as e:
                raise ModuleNotFoundError(
                    "缺少依赖 'docxtpl'，无法渲染docx模板；请先安装 requirements.txt 中的依赖"
                ) from e

            # 加载模板
            doc = DocxTemplate(template_path)

            # Reuse the exact context that passed the generator's template
            # contract when supplied. Rebuilding here used to drop private
            # release-gate fields such as ``_require_deterministic_layout`` and
            # silently let production CRC reports bypass the TOC gate.
            context = (
                self._normalize_template_context(template_context)
                if template_context is not None
                else self.build_context(report_data)
            )

            self.logger.debug(
                "模板上下文",
                fields=len([k for k, v in context.items() if not isinstance(v, list)]),
                tables=len([k for k, v in context.items() if isinstance(v, list)]),
            )

            # 渲染
            review_only = (getattr(report_data, "metadata", None) or {}).get("review_only")
            if review_only:
                context["_review_pageref"] = True
            render_context = context
            if "targeted_summary_rows" in context:
                from reportgen.core.processors.lung_final import drug_table_context

                # Render a copy. Preview, matching and QA keep the complete clinical notices.
                render_context = drug_table_context(context)
            if review_only:
                doc.render(render_context, autoescape=True)
            else:
                doc.render(render_context)

            # Render and post-process atomically in the destination directory.
            # A critical processor failure must never leave a half-built report
            # at the final output path.
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{output_path_obj.stem}.",
                suffix=".docx",
                dir=str(output_path_obj.parent),
            )
            os.close(fd)
            temporary_output = Path(temporary_name)
            doc.save(str(temporary_output))

            self._run_post_render_processors(
                str(temporary_output),
                context,
                template_path,
                processor_names=post_processor_names,
                critical_processor_names=critical_processor_names,
            )

            # 验证生成的文件可以被正常打开
            try:
                Document(str(temporary_output))
            except Exception as verify_err:
                self.logger.error(
                    "生成的docx文件无法打开，可能已损坏",
                    output=output_path,
                    error=str(verify_err),
                )
                raise ValueError(f"生成的docx文件无法打开: {verify_err}")

            os.replace(temporary_output, output_path_obj)
            temporary_output = None

            self.logger.info("模板渲染成功", output=output_path)

            return output_path

        except Exception as e:
            if temporary_output is not None:
                try:
                    temporary_output.unlink(missing_ok=True)
                except OSError:
                    pass
            self.logger.error(
                "模板渲染失败", template=template_path, output=output_path, error=str(e)
            )
            raise ValueError(f"模板渲染失败: {e}")

    def build_post_render_processors(
        self, processor_names: Optional[Sequence[str]] = None
    ):
        """Build the ordered DOCX post-render processor chain."""
        return build_docx_processors(processor_names)

    def _run_post_render_processors(
        self,
        output_path: str,
        context: dict,
        template_path: str,
        processor_names: Optional[Sequence[str]] = None,
        critical_processor_names: Optional[Sequence[str]] = None,
    ) -> None:
        """Run post-render processors and keep an execution report."""
        processor_context = ProcessorContext(
            renderer=self,
            output_path=output_path,
            template_path=template_path,
            template_context=context,
            logger=self.logger,
        )
        results = run_processors(
            self.build_post_render_processors(processor_names), processor_context
        )
        self.last_processor_report = [result.to_dict() for result in results]

        errors = [r for r in self.last_processor_report if r.get("status") == "ERROR"]
        self.logger.info(
            "DOCX后处理完成",
            processors=len(self.last_processor_report),
            errors=len(errors),
        )
        critical_names = frozenset(
            CRITICAL_DOCX_PROCESSOR_NAMES
            if critical_processor_names is None
            else critical_processor_names
        )
        critical_errors = [row for row in errors if row.get("name") in critical_names]
        if critical_errors:
            summary = "; ".join(
                f"{row.get('name')}: {row.get('error') or row.get('warning_message') or 'failed'}"
                for row in critical_errors
            )
            raise RuntimeError(
                "Critical DOCX post-processing failed; report generation was blocked: "
                + summary
            )

    def _normalize_template_context(self, obj):
        """Normalize template context.

        docxtpl/Jinja2 will render None as the string 'None' when used as `{{ var }}`.
        For medical reports this is almost always undesired; normalize missing values
        to empty strings before rendering.
        """
        import math

        if obj is None:
            return ""

        # Handle NaN (float) without importing pandas/numpy
        if isinstance(obj, float):
            try:
                if math.isnan(obj):
                    return ""
            except Exception:
                pass
            return obj

        if isinstance(obj, dict):
            return {k: self._normalize_template_context(v) for k, v in obj.items()}

        if isinstance(obj, list):
            return [self._normalize_template_context(v) for v in obj]

        if isinstance(obj, tuple):
            return tuple(self._normalize_template_context(v) for v in obj)

        return obj

    def _render_pdl1_case_image(self, file_path: str, context: dict) -> None:
        """Replace the lung-panel marker with an image or review-draft notice."""

        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Emu
        from PIL import Image

        marker = "__PDL1_CASE_IMAGE__"
        drawing_name = "ReportGenPDL1CaseImage"
        image_path = str(context.get("pdl1_image_path") or "").strip()
        missing_notice = str(
            context.get("pdl1_image_missing_notice")
            or "未提供本病例PD-L1免疫组化图片；当前报告为待审核草稿。"
        ).strip()
        missing_value_display = str(
            context.get("pdl1_missing_value_display") or "待补充"
        ).strip()
        doc = Document(file_path)
        draft_fields = (
            (2, "pdl1_tps"),
            (3, "pdl1_cps"),
            (4, "pdl1_result"),
        )
        for table in doc.tables:
            for row in table.rows:
                cells = row.cells
                if len(cells) < 5 or "PD-L1蛋白表达" not in (cells[0].text or ""):
                    continue
                for cell_index, field_name in draft_fields:
                    if str(context.get(field_name) or "").strip():
                        continue
                    paragraph = cells[cell_index].paragraphs[0]
                    if paragraph.runs:
                        paragraph.runs[0].text = missing_value_display
                        for extra_run in paragraph.runs[1:]:
                            extra_run.text = ""
                    else:
                        paragraph.add_run(missing_value_display)
        matches = [p for p in doc.paragraphs if (p.text or "").strip() == marker]
        notice_matches = [
            p for p in doc.paragraphs if (p.text or "").strip() == missing_notice
        ]
        existing = doc._element.xpath(f'.//wp:docPr[@name="{drawing_name}"]')
        if not image_path and not matches and len(notice_matches) == 1 and not existing:
            # A missing-image review notice is also a completed processor state.
            return
        if not matches and len(existing) == 1:
            # The same processor chain may be replayed by QA/idempotency gates.
            # A tagged case image is the completed state, so leave the package
            # byte-for-byte unchanged instead of appending a duplicate drawing.
            return
        if len(matches) != 1:
            raise ValueError(f"PD-L1图片标记数量异常：期望1个，实际{len(matches)}个")
        if existing:
            raise ValueError(f"PD-L1病例图片数量异常：期望0个，实际{len(existing)}个")
        paragraph = matches[0]
        for child in list(paragraph._element):
            if child.tag.endswith("}pPr"):
                continue
            paragraph._element.remove(child)

        if not image_path:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            paragraph.paragraph_format.keep_with_next = True
            paragraph.paragraph_format.space_before = 0
            paragraph.paragraph_format.space_after = 0
            paragraph.add_run(missing_notice)
            doc.save(file_path)
            self.logger.warning("未提供病例专属PD-L1图片，已渲染草稿提示")
            return

        image = Path(image_path).expanduser().resolve()
        if not image.is_file():
            raise ValueError("病例专属PD-L1图片不存在")

        with Image.open(image) as source:
            width_px, height_px = source.size
        if width_px <= 0 or height_px <= 0:
            raise ValueError("PD-L1图片尺寸无效")
        max_width = 4_600_000
        max_height = 3_200_000
        ratio = width_px / height_px
        width = min(max_width, int(max_height * ratio))
        height = int(width / ratio)
        if height > max_height:
            height = max_height
            width = int(height * ratio)

        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.keep_with_next = True
        paragraph.paragraph_format.space_before = 0
        paragraph.paragraph_format.space_after = 0
        shape = paragraph.add_run().add_picture(
            str(image),
            width=Emu(width),
            height=Emu(height),
        )
        shape._inline.docPr.set("name", drawing_name)
        shape._inline.docPr.set("descr", "Case-specific PD-L1 image")
        doc.save(file_path)
        self.logger.debug(
            "已渲染病例专属PD-L1图片",
            width_px=width_px,
            height_px=height_px,
        )

    @staticmethod
    def _truthy(value) -> bool:
        if isinstance(value, bool):
            return value
        return str(value or "").strip().lower() in {"1", "true", "yes", "y", "on"}

    @staticmethod
    def _report_content_config(context: dict | None) -> dict:
        if not isinstance(context, dict):
            return {}
        cfg = context.get("report_content")
        return cfg if isinstance(cfg, dict) else {}

    @staticmethod
    def _panel_style_config(context: dict | None, table_name: str) -> dict:
        if not isinstance(context, dict):
            return {}
        root = context.get("panel_style")
        if not isinstance(root, dict):
            return {}
        table_cfg = root.get(table_name)
        defaults = root.get("defaults")
        merged = dict(defaults) if isinstance(defaults, dict) else {}
        if isinstance(table_cfg, dict):
            merged.update(table_cfg)
        return merged

    @staticmethod
    def _bool_config(value: Any, default: bool) -> bool:
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "on"}:
            return True
        if text in {"0", "false", "no", "n", "off"}:
            return False
        return default

    @staticmethod
    def _hex_color_config(value: Any, default: str) -> str:
        text = str(value or default).strip().lstrip("#").upper()
        if len(text) != 6 or not all(ch in "0123456789ABCDEF" for ch in text):
            return default.upper()
        return text

    @staticmethod
    def _float_config(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _int_text_config(value: Any, default: str) -> str:
        try:
            return str(int(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _set_run_font_name(run, font_name: str) -> None:
        if not font_name:
            return
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        run.font.name = font_name
        r_pr = run._element.get_or_add_rPr()
        r_fonts = r_pr.rFonts
        if r_fonts is None:
            r_fonts = OxmlElement("w:rFonts")
            r_pr.append(r_fonts)
        r_fonts.set(qn("w:ascii"), font_name)
        r_fonts.set(qn("w:hAnsi"), font_name)
        r_fonts.set(qn("w:eastAsia"), font_name)

    @staticmethod
    def _format_static_text(text: str, values: dict[str, Any]) -> str:
        try:
            return text.format(**values)
        except Exception:
            return text

    @staticmethod
    def _paragraph_specs(raw: Any) -> list[tuple[str, dict[str, Any]]]:
        specs: list[tuple[str, dict[str, Any]]] = []
        if not isinstance(raw, list):
            return specs

        allowed = {
            "bold",
            "size",
            "color",
            "page_break_before",
            "space_before_pt",
            "space_after_pt",
            "first_line_indent_cm",
            "line_spacing_multiple",
        }
        for item in raw:
            if isinstance(item, str):
                text = item
                options: dict[str, Any] = {}
            elif isinstance(item, dict):
                text = str(item.get("text") or "")
                options = {k: item[k] for k in allowed if k in item}
            else:
                continue
            specs.append((text, options))
        return specs

    def build_context(self, report_data: ReportData) -> dict:
        """Build a normalized template context from ReportData."""
        context = self._normalize_template_context(report_data.get_template_context())
        # The final template keeps its original loop/field names. The structured
        # case retains the matched-only set and the specimen wording as received.
        if "targeted_summary_rows" in context:
            context["targeted_drug_tips"] = context["targeted_summary_rows"]
        if context.get("sample_type_display"):
            context["sample_type"] = context["sample_type_display"]
        if context.get("clinical_diagnosis_display"):
            context["clinical_diagnosis"] = context["clinical_diagnosis_display"]
        return context

    def _remove_template_underlines(self, file_path: str) -> None:
        """Remove explicit run underlines inherited from template placeholders."""
        from docx.oxml.ns import qn

        doc = Document(file_path)
        changed = False

        def remove_underlines(element) -> None:
            nonlocal changed
            for underline in list(element.xpath(".//w:u")):
                if underline.get(qn("w:val")) in {"none", "false", "0"}:
                    continue
                parent = underline.getparent()
                if parent is not None:
                    parent.remove(underline)
                    changed = True

        containers = [doc.element]
        for section in doc.sections:
            containers.extend(
                [
                    section.header._element,
                    section.first_page_header._element,
                    section.even_page_header._element,
                    section.footer._element,
                    section.first_page_footer._element,
                    section.even_page_footer._element,
                ]
            )

        for element in containers:
            remove_underlines(element)

        if changed:
            doc.save(file_path)

    def _normalize_multiline_bullet_paragraphs(self, file_path: str) -> None:
        """Split newline-packed bullet text into separate bullet paragraphs.

        docxtpl renders newline characters inside a placeholder as line breaks in
        the same paragraph. Some reviewed templates reserve blank bullet
        paragraphs after that placeholder, which otherwise become visible empty
        bullet dots after rendering.
        """
        from copy import deepcopy

        from docx.oxml import OxmlElement
        from docx.text.paragraph import Paragraph

        doc = Document(file_path)
        changed = False

        def has_numbering(paragraph) -> bool:
            ppr = paragraph._p.pPr
            return ppr is not None and ppr.numPr is not None

        def has_embedded_object(paragraph) -> bool:
            xml = paragraph._p.xml
            return "<w:drawing" in xml or "<w:pict" in xml

        def non_empty_lines(paragraph) -> list[str]:
            return [
                line.strip()
                for line in (paragraph.text or "").splitlines()
                if line.strip()
            ]

        def is_empty_numbered_placeholder(paragraph) -> bool:
            return (
                has_numbering(paragraph)
                and not (paragraph.text or "").strip()
                and not has_embedded_object(paragraph)
            )

        def set_text(paragraph, text: str) -> None:
            if paragraph.runs:
                paragraph.runs[0].text = text
                for run in paragraph.runs[1:]:
                    run.text = ""
            else:
                paragraph.add_run(text)

        def remove_paragraph(paragraph) -> None:
            element = paragraph._element
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)

        def insert_numbered_after(paragraph, text: str) -> Paragraph:
            new_p = OxmlElement("w:p")
            ppr = paragraph._p.pPr
            if ppr is not None:
                new_p.append(deepcopy(ppr))
            paragraph._p.addnext(new_p)
            inserted = Paragraph(new_p, paragraph._parent)
            inserted.add_run(text)
            return inserted

        paragraphs = list(doc.paragraphs)
        idx = 0
        while idx < len(paragraphs):
            paragraph = paragraphs[idx]
            lines = non_empty_lines(paragraph)
            if not has_numbering(paragraph) or len(lines) <= 1:
                idx += 1
                continue

            set_text(paragraph, lines[0])
            cursor = paragraph
            next_idx = idx + 1

            for line in lines[1:]:
                if next_idx < len(paragraphs) and is_empty_numbered_placeholder(
                    paragraphs[next_idx]
                ):
                    cursor = paragraphs[next_idx]
                    set_text(cursor, line)
                    next_idx += 1
                else:
                    cursor = insert_numbered_after(cursor, line)

            while next_idx < len(paragraphs) and is_empty_numbered_placeholder(
                paragraphs[next_idx]
            ):
                remove_paragraph(paragraphs[next_idx])
                next_idx += 1

            changed = True
            paragraphs = list(doc.paragraphs)
            idx += len(lines)

        if changed:
            doc.save(file_path)

    def _remove_empty_numbered_paragraphs(self, file_path: str) -> None:
        """Remove visible empty bullet/numbered paragraphs left by templates."""
        doc = Document(file_path)
        changed = False

        def has_numbering(paragraph) -> bool:
            ppr = paragraph._p.pPr
            return bool(ppr is not None and ppr.numPr is not None)

        def has_embedded_object(paragraph) -> bool:
            xml = paragraph._p.xml
            return "<w:drawing" in xml or "<w:pict" in xml

        def clear_numbering(paragraph) -> bool:
            ppr = paragraph._p.pPr
            if ppr is None or ppr.numPr is None:
                return False
            ppr.remove(ppr.numPr)
            return True

        for paragraph in list(doc.paragraphs):
            if not has_numbering(paragraph):
                continue
            if (paragraph.text or "").strip():
                continue
            if has_embedded_object(paragraph):
                continue
            parent = paragraph._element.getparent()
            if parent is None:
                continue
            parent.remove(paragraph._element)
            changed = True

        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        if (paragraph.text or "").strip():
                            continue
                        if clear_numbering(paragraph):
                            changed = True

        if changed:
            doc.save(file_path)

    def _restore_detection_content_underlines(self, file_path: str) -> None:
        """Restore intentional fill-in underlines in the detection-content sentence."""
        doc = Document(file_path)
        changed = False

        for paragraph in doc.paragraphs:
            text = paragraph.text or ""
            if (
                "对委托人" not in text
                or "DNA" not in text
                or "基因进行检测" not in text
            ):
                continue

            in_fill = False
            for run in paragraph.runs:
                run_text = run.text or ""
                if "对委托人" in run_text:
                    in_fill = True
                    if run.font.underline is not None:
                        run.font.underline = None
                        changed = True
                    continue
                if in_fill and run_text.strip().startswith("的"):
                    in_fill = False
                    if run.font.underline is not None:
                        run.font.underline = None
                        changed = True
                    continue
                if in_fill:
                    if run.font.underline is not True:
                        run.font.underline = True
                        changed = True
                elif run.font.underline is not None:
                    run.font.underline = None
                    changed = True

        if changed:
            doc.save(file_path)

    def _restore_patient_letter_fill_underlines(self, file_path: str) -> None:
        """Restore reviewed fill-in underlines in the patient letter.

        The global template-underline cleanup removes placeholder underlines
        from tables as intended, but the reviewed front letter intentionally
        underlines the patient-name and project-name fill-in spans. Restore
        only those sentence-bounded spans so table/body cleanup stays intact.
        """
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        changed = False

        def run_text(run) -> str:
            return "".join(node.text or "" for node in run.xpath(".//w:t"))

        def set_underline(run, enabled: bool) -> None:
            nonlocal changed
            r_pr = run.find(qn("w:rPr"))
            if r_pr is None:
                if not enabled:
                    return
                r_pr = OxmlElement("w:rPr")
                run.insert(0, r_pr)
            underlines = list(r_pr.findall(qn("w:u")))
            if enabled:
                if underlines:
                    return
                underline = OxmlElement("w:u")
                underline.set(qn("w:val"), "single")
                r_pr.append(underline)
                changed = True
                return
            for underline in underlines:
                r_pr.remove(underline)
                changed = True

        for paragraph in doc.element.xpath(".//w:p"):
            paragraph_text = "".join(
                node.text or "" for node in paragraph.xpath(".//w:t")
            )
            if not (
                (
                    "尊敬的" in paragraph_text
                    and ("先生" in paragraph_text or "女士" in paragraph_text)
                )
                or (
                    "感谢您选择本机构" in paragraph_text
                    and "检测项目" in paragraph_text
                )
            ):
                continue

            in_name_fill = False
            project_fill_armed = False
            in_project_fill = False

            for run in paragraph.xpath(".//w:r"):
                text = run_text(run)
                if not text:
                    continue

                # Some Word text boxes contain a non-visible fallback run with
                # the whole paragraph duplicated. Do not style that aggregate.
                if len(text) > 120:
                    continue

                if "尊敬的" in text:
                    in_name_fill = True
                    set_underline(run, False)
                    continue
                if ("先生" in text or "女士" in text) and in_name_fill:
                    in_name_fill = False
                    set_underline(run, False)
                    continue
                if in_name_fill:
                    set_underline(run, True)
                    continue

                if "感谢您选择本机构" in text and "精心定" in text:
                    project_fill_armed = True
                    set_underline(run, False)
                    continue
                if project_fill_armed and text.strip() == "的":
                    project_fill_armed = False
                    in_project_fill = True
                    set_underline(run, False)
                    continue
                if "检测项目" in text and in_project_fill:
                    in_project_fill = False
                    set_underline(run, False)
                    continue
                if in_project_fill:
                    set_underline(run, True)

        if changed:
            doc.save(file_path)

    def _render_patient_salutation(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Render the patient-letter honorific from mapped report data.

        The active CRC golden template still contains a legacy literal
        honorific in visible and fallback text-box paragraphs. Replace only the
        greeting paragraphs after template rendering, keeping the operation
        data-driven and independent of any patient identifier.
        """
        context = context or {}
        salutation = str(context.get("patient_salutation") or "").strip()
        if salutation not in {"先生", "女士"}:
            gender = str(context.get("gender") or "").strip()
            if not gender:
                return
            salutation = "女士" if "女" in gender else "先生"

        doc = Document(file_path)
        changed = False
        for paragraph in doc.element.xpath(".//w:p"):
            paragraph_text = "".join(
                node.text or "" for node in paragraph.xpath(".//w:t")
            )
            if "尊敬的" not in paragraph_text or not (
                "先生" in paragraph_text or "女士" in paragraph_text
            ):
                continue
            for text_node in paragraph.xpath(".//w:t"):
                current = text_node.text or ""
                rendered = current.replace("先生", salutation).replace(
                    "女士", salutation
                )
                if rendered != current:
                    text_node.text = rendered
                    changed = True

        if changed:
            doc.save(file_path)
            self.logger.debug("已按性别渲染患者称呼", salutation=salutation)

    def _normalize_repeated_terminal_punctuation(self, file_path: str) -> None:
        """Remove accidental duplicated full stops inherited from templates."""
        doc = Document(file_path)
        changed = False
        for text_node in doc.element.xpath(".//w:t"):
            current = text_node.text or ""
            rendered = current
            while "。。" in rendered:
                rendered = rendered.replace("。。", "。")
            while "．．" in rendered:
                rendered = rendered.replace("．．", "．")
            if rendered != current:
                text_node.text = rendered
                changed = True
        if changed:
            doc.save(file_path)
            self.logger.debug("已清理重复句号")

    def _restore_msi_result_emphasis(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Restore reviewed emphasis in the MSI result section.

        The global underline cleanup intentionally removes template placeholder
        underlines from tables, but the reviewed CRC reports emphasize the
        result-specific MSI conclusion and the interpretation bullet matching
        the current MSI status. Apply that emphasis from the generated context
        instead of preserving a source-case hardcoded run layout.
        """
        from docx.oxml.ns import qn

        doc = Document(file_path)
        changed = False
        context = context or {}

        def normalized_status() -> str:
            raw = str(
                context.get("msi_status")
                or context.get("MSI状态")
                or context.get("msi_summary")
                or ""
            ).upper()
            raw = raw.replace(" ", "").replace("_", "-")
            if "MSI-H" in raw or "MSIH" in raw or "高度不稳定" in raw:
                return "MSI-H"
            if "MSI-L" in raw or "MSIL" in raw or "低度不稳定" in raw:
                return "MSI-L"
            if "MSS" in raw or "稳定" in raw:
                return "MSS"
            return ""

        def set_font(run, *, bold: bool = False, underline: bool = False) -> None:
            run.bold = bold
            run.underline = underline
            font_name = "微软雅黑"
            run.font.name = font_name
            run._element.rPr.rFonts.set(qn("w:eastAsia"), font_name)

        def rewrite_conclusion(paragraph) -> bool:
            text = paragraph.text or ""
            prefix = "依据本次检测结果，"
            marker = "该肿瘤样本为"
            if marker not in text:
                return False
            before, after_marker = text.split(marker, 1)
            if prefix in before:
                before = prefix
            if not after_marker.strip():
                return False

            paragraph.clear()
            normal = paragraph.add_run(before)
            set_font(normal)
            label = paragraph.add_run(marker)
            set_font(label, bold=True)
            result = paragraph.add_run(after_marker)
            set_font(result, bold=True, underline=True)
            return True

        def should_underline_interpretation(text: str, status: str) -> bool:
            compact = "".join((text or "").split())
            if status in {"MSS", "MSI-L"}:
                return "肿瘤组织为MSS" in compact and "MSI-L" in compact
            if status == "MSI-H":
                return "肿瘤组织为MSI-H" in compact
            return False

        status = normalized_status()
        for paragraph in doc.paragraphs:
            text = paragraph.text or ""
            if rewrite_conclusion(paragraph):
                changed = True
                continue
            if should_underline_interpretation(text, status):
                for run in paragraph.runs:
                    if run.text:
                        set_font(run, underline=True)
                        changed = True

        if changed:
            doc.save(file_path)

    def _restore_part3_dynamic_styles(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Restore reviewed Part 3 paragraph/run styles after underline cleanup.

        The golden Part 3 body is rendered dynamically from structured context.
        Later global cleanup removes template-inherited underlines, so the
        intentional reviewed styles for Part 3 need to be restored by semantic
        paragraph role rather than by case-specific text.
        """
        import re
        import xml.etree.ElementTree as ET
        from zipfile import ZipFile

        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        context = context or {}
        doc = Document(file_path)
        paragraphs = list(doc.paragraphs)
        changed = False

        start = None
        end = len(paragraphs)
        for idx, paragraph in enumerate(paragraphs):
            text = (paragraph.text or "").strip()
            if text.startswith("第三部分：基因变异及相应靶向/免疫药物解析"):
                start = idx
                continue
            if start is not None and (
                text.startswith("3. 阅读说明")
                or text.startswith("第四部分：")
                or text.startswith("4. 附录")
            ):
                end = idx
                break
        if start is None:
            return

        label_texts = {
            "基因简介：",
            "基因变异说明：",
            "基因变异解析：",
            "基因结构域：",
            "基因变异与药物关联分析：",
            "药物疗效临床解析：",
            "基因变异与研究方案关联：",
            "临床试验/研究证据：",
        }
        drug_analysis_labels = {
            "基因变异与药物关联分析：",
            "药物疗效临床解析：",
            "基因变异与研究方案关联：",
            "临床试验/研究证据：",
        }
        main_headings = {
            "基因变异解析",
            "靶向药物/免疫用药提示解析",
        }
        sub_headings = {
            "潜在获益靶向/免疫药物解析",
            "潜在负相关靶向/免疫药物解析",
            "临床试验/研究性方案解析",
        }
        variant_header_re = re.compile(r"^u\s+[^：]{1,20}：.+[；;]\s*\d")
        drug_variant_re = re.compile(r"^[A-Za-z0-9_-]+：.+突变相应.*(?:药物|方案)$")
        summary_prefix = "在本次检测范围内，检出体细胞变异"
        context_drug_names = {
            line.strip()
            for section_key in (
                "drug_benefit_sections",
                "drug_caution_sections",
                "drug_research_sections",
            )
            for item in (context.get(section_key) or [])
            for line in str((item or {}).get("drug_name") or "").splitlines()
            if line.strip()
        }

        def decimal_outline_num_id() -> int:
            """Find the template's own 1 / 2 / 2.1 numbering id.

            Word ``numId`` values are local to each DOCX. The reviewed source
            uses one id, while the variableized template may assign another
            one after cleanup. Match the numbering definition instead of
            hardcoding a source-document id. Prefer a numbering instance that
            has not already been used in the document, otherwise Word/LibreOffice
            may continue a previous list and render "3. 基因变异解析" instead of
            the reviewed "1. 基因变异解析".
            """

            def paragraph_num_id(paragraph) -> str | None:
                p_pr = paragraph._p.pPr
                if p_pr is None:
                    return None
                num_pr = p_pr.find(qn("w:numPr"))
                if num_pr is None:
                    return None
                num_id_elem = num_pr.find(qn("w:numId"))
                return num_id_elem.get(qn("w:val")) if num_id_elem is not None else None

            used_all = {
                num_id
                for paragraph in paragraphs
                for num_id in [paragraph_num_id(paragraph)]
                if num_id
            }
            used_before_part3 = {
                num_id
                for paragraph in paragraphs[:start]
                for num_id in [paragraph_num_id(paragraph)]
                if num_id
            }

            try:
                with ZipFile(file_path, "r") as zf:
                    numbering_xml = zf.read("word/numbering.xml")
                nroot = ET.fromstring(numbering_xml)
            except Exception:
                return 9

            ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            w_num = f"{{{ns_w}}}num"
            w_abstract_num = f"{{{ns_w}}}abstractNum"
            w_abstract_num_id = f"{{{ns_w}}}abstractNumId"
            w_num_id = f"{{{ns_w}}}numId"
            w_val = f"{{{ns_w}}}val"
            w_lvl = f"{{{ns_w}}}lvl"
            w_ilvl = f"{{{ns_w}}}ilvl"
            w_num_fmt = f"{{{ns_w}}}numFmt"
            w_lvl_text = f"{{{ns_w}}}lvlText"

            abstract_by_id = {
                elem.get(w_abstract_num_id): elem
                for elem in nroot.findall(w_abstract_num)
            }
            candidates: list[int] = []
            for num in nroot.findall(w_num):
                num_id = num.get(w_num_id)
                abstract_ref = num.find(w_abstract_num_id)
                abstract_id = (
                    abstract_ref.get(w_val) if abstract_ref is not None else None
                )
                abstract = abstract_by_id.get(abstract_id)
                if not num_id or abstract is None:
                    continue
                levels = {lvl.get(w_ilvl): lvl for lvl in abstract.findall(w_lvl)}
                level0 = levels.get("0")
                level1 = levels.get("1")
                if level0 is None:
                    continue
                fmt0 = level0.find(w_num_fmt)
                text0 = level0.find(w_lvl_text)
                fmt1 = level1.find(w_num_fmt) if level1 is not None else None
                text1 = level1.find(w_lvl_text) if level1 is not None else None
                if (
                    fmt0 is not None
                    and fmt0.get(w_val) == "decimal"
                    and text0 is not None
                    and (text0.get(w_val) or "").strip() in {"%1.", "%1．"}
                    and level1 is not None
                    and fmt1 is not None
                    and fmt1.get(w_val) == "decimal"
                    and text1 is not None
                    and (text1.get(w_val) or "").strip()
                    in {"%1.%2", "%1.%2.", "%1．%2"}
                ):
                    try:
                        candidates.append(int(num_id))
                    except ValueError:
                        continue
            if not candidates:
                return 9
            for candidate in sorted(candidates):
                if str(candidate) not in used_all:
                    return candidate
            for candidate in sorted(candidates):
                if str(candidate) not in used_before_part3:
                    return candidate
            return min(candidates)

        heading_num_id = decimal_outline_num_id()

        def ensure_num_pr(paragraph, num_id: int, ilvl_value: int = 0) -> None:
            p_pr = paragraph._p.get_or_add_pPr()
            existing = p_pr.find(qn("w:numPr"))
            if existing is not None:
                p_pr.remove(existing)
            num_pr = OxmlElement("w:numPr")
            ilvl = OxmlElement("w:ilvl")
            ilvl.set(qn("w:val"), str(ilvl_value))
            num_id_elem = OxmlElement("w:numId")
            num_id_elem.set(qn("w:val"), str(num_id))
            num_pr.append(ilvl)
            num_pr.append(num_id_elem)
            p_pr.insert(0, num_pr)

        def set_ind_xml(
            paragraph,
            *,
            first_line: int | None = None,
            first_line_chars: int | None = None,
            left: int | None = None,
            hanging: int | None = None,
        ) -> None:
            p_pr = paragraph._p.get_or_add_pPr()
            ind = p_pr.find(qn("w:ind"))
            if ind is None:
                ind = OxmlElement("w:ind")
                p_pr.append(ind)
            for attr in ("firstLine", "firstLineChars", "left", "start", "hanging"):
                q_attr = qn(f"w:{attr}")
                if q_attr in ind.attrib:
                    del ind.attrib[q_attr]
            if first_line is not None:
                ind.set(qn("w:firstLine"), str(first_line))
            if first_line_chars is not None:
                ind.set(qn("w:firstLineChars"), str(first_line_chars))
            if left is not None:
                ind.set(qn("w:left"), str(left))
            if hanging is not None:
                ind.set(qn("w:hanging"), str(hanging))

        def set_outline_level(paragraph, level: int | None) -> None:
            p_pr = paragraph._p.get_or_add_pPr()
            existing = p_pr.find(qn("w:outlineLvl"))
            if existing is not None:
                p_pr.remove(existing)
            if level is None:
                return
            outline = OxmlElement("w:outlineLvl")
            outline.set(qn("w:val"), str(level))
            p_pr.append(outline)

        def set_keep_next(paragraph, enabled: bool) -> None:
            p_pr = paragraph._p.get_or_add_pPr()
            existing = p_pr.find(qn("w:keepNext"))
            if enabled and existing is None:
                p_pr.append(OxmlElement("w:keepNext"))
            elif not enabled and existing is not None:
                p_pr.remove(existing)

        def set_spacing(paragraph, before: int | None = None, after: int | None = 0):
            paragraph.paragraph_format.space_before = (
                Pt(before / 20) if before is not None else None
            )
            paragraph.paragraph_format.space_after = (
                Pt(after / 20) if after is not None else None
            )

        def style_runs(
            paragraph,
            *,
            bold: bool,
            underline: bool,
            size: float,
            color: str | None = None,
            skip_prefix: bool = False,
        ) -> None:
            for run in paragraph.runs:
                if not (run.text or ""):
                    continue
                self._set_run_font_name(run, "微软雅黑")
                if skip_prefix and run.text.strip() == "u":
                    self._set_run_font_name(run, "Wingdings")
                    run.font.bold = False
                    run.font.underline = False
                    run.font.size = Pt(size)
                    continue
                run.font.bold = bold
                run.font.underline = underline
                run.font.size = Pt(size)
                if color:
                    run.font.color.rgb = RGBColor.from_string(color)

        in_drug_section = False
        awaiting_drug_names = False
        for paragraph in paragraphs[start + 1 : end]:
            text = (paragraph.text or "").strip()
            if not text:
                continue

            if text in main_headings:
                in_drug_section = text == "靶向药物/免疫用药提示解析"
                paragraph.alignment = (
                    WD_ALIGN_PARAGRAPH.JUSTIFY
                    if text == "靶向药物/免疫用药提示解析"
                    else None
                )
                ensure_num_pr(paragraph, heading_num_id, ilvl_value=0)
                set_ind_xml(paragraph)
                set_outline_level(paragraph, 0)
                set_spacing(paragraph, before=0, after=0)
                set_keep_next(paragraph, True)
                style_runs(paragraph, bold=True, underline=False, size=12)
                changed = True
                continue

            if text in sub_headings:
                in_drug_section = True
                paragraph.alignment = None
                ensure_num_pr(paragraph, heading_num_id, ilvl_value=1)
                set_ind_xml(paragraph)
                set_spacing(paragraph, before=200, after=0)
                set_keep_next(paragraph, True)
                style_runs(paragraph, bold=True, underline=False, size=12)
                changed = True
                continue

            if text.startswith(summary_prefix):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                ensure_num_pr(paragraph, 10, ilvl_value=0)
                set_ind_xml(paragraph)
                set_spacing(paragraph, after=0)
                set_keep_next(paragraph, False)
                style_runs(paragraph, bold=False, underline=False, size=10.5)
                changed = True
                continue

            if variant_header_re.match(text):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                set_spacing(paragraph, before=200, after=200)
                # A variant heading must travel with at least the following
                # "基因简介" label. Otherwise Word/LibreOffice can leave the
                # heading alone at the bottom of a page.
                set_keep_next(paragraph, True)
                style_runs(
                    paragraph,
                    bold=True,
                    underline=True,
                    size=12,
                    skip_prefix=True,
                )
                changed = True
                continue

            if in_drug_section and drug_variant_re.match(text):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                ensure_num_pr(paragraph, 11)
                set_ind_xml(paragraph, left=420, hanging=420)
                set_spacing(paragraph, before=200, after=0)
                set_keep_next(paragraph, True)
                style_runs(
                    paragraph, bold=True, underline=False, size=12, color="FF0000"
                )
                awaiting_drug_names = True
                changed = True
                continue

            if in_drug_section and (
                text in context_drug_names
                or (awaiting_drug_names and text not in label_texts)
            ):
                ensure_num_pr(paragraph, 12)
                set_ind_xml(paragraph, left=420, hanging=420)
                set_spacing(paragraph, before=200, after=200)
                set_keep_next(paragraph, True)
                style_runs(
                    paragraph, bold=True, underline=True, size=12, color="0000FF"
                )
                changed = True
                continue

            if text in label_texts:
                awaiting_drug_names = False
                paragraph.alignment = (
                    WD_ALIGN_PARAGRAPH.JUSTIFY
                    if in_drug_section and text in drug_analysis_labels
                    else None
                )
                set_spacing(paragraph, after=0)
                set_keep_next(paragraph, text not in drug_analysis_labels)
                style_runs(paragraph, bold=True, underline=False, size=10.5)
                changed = True
                continue

            # Narrative text: reviewed report uses two-character first-line
            # indent and both-side alignment for gene/drug analyses.
            paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            set_ind_xml(paragraph, first_line=420, first_line_chars=200)
            set_spacing(paragraph, after=200)
            set_keep_next(paragraph, False)
            style_runs(paragraph, bold=False, underline=False, size=10.5)
            changed = True

        if str(context.get("project_type") or "") in {
            "lung_329_pdl1", "lung_588_pdl1", "lung_13", "lung_62", "lung_62_pdl1", "lung_588",
        }:
            # A short drug interpretation must not leave its final review
            # notice alone on a near-empty page. Bind bounded semantic blocks,
            # never page numbers or case-specific drug names. Long blocks keep
            # normal flow; labels still stay with the following paragraph.
            drug_start = None
            for idx in range(start + 1, end + 1):
                text = paragraphs[idx].text.strip() if idx < end else ""
                is_drug = bool(text and text in context_drug_names)
                boundary = idx == end or is_drug or drug_variant_re.match(text) or text in sub_headings
                if boundary and drug_start is not None:
                    block = paragraphs[drug_start:idx]
                    nonempty = [p for p in block if p.text.strip()]
                    if (
                        len(nonempty) <= 8
                        and sum(len(p.text) for p in nonempty) <= 700
                        and any(p.text.strip() == "药物疗效临床解析：" for p in nonempty)
                    ):
                        for item in block[:-1]:
                            item.paragraph_format.keep_with_next = True
                        if block:
                            block[-1].paragraph_format.keep_with_next = False
                        changed = True
                    drug_start = None
                if is_drug:
                    drug_start = idx
                if text in drug_analysis_labels:
                    paragraphs[idx].paragraph_format.keep_with_next = True
                    changed = True

        if changed:
            doc.save(file_path)

    def _restore_variant_summary_table_style(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Restore reviewed link-style formatting in the 2.1 variant summary table."""
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, RGBColor

        doc = Document(file_path)
        changed = False
        style_cfg = self._panel_style_config(context, "variant_summary_table")
        font_name = str(style_cfg.get("font_name") or "微软雅黑").strip()
        header_font_size = self._float_config(style_cfg.get("header_font_size"), 9.0)
        body_font_size = self._float_config(style_cfg.get("body_font_size"), 9.0)
        header_fill = self._hex_color_config(style_cfg.get("header_fill"), "00C4D8")
        header_font_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("header_font_color"), "FFFFFF")
        )
        body_font_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("body_font_color"), "000000")
        )
        border_color = self._hex_color_config(style_cfg.get("border_color"), "000000")
        border_size = self._int_text_config(style_cfg.get("border_size"), "6")
        link_underline = self._bool_config(style_cfg.get("link_underline"), True)
        link_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("link_color"), "0000FF")
        )
        plain_texts = {
            str(value).strip()
            for value in (
                style_cfg.get("plain_texts")
                or ["未见突变", "未检出", "未检出有害变异", "-", "--", "—"]
            )
            if str(value).strip()
        }

        def is_variant_summary_table(table) -> bool:
            if len(table.columns) != 4 or not table.rows:
                return False
            header = " ".join(
                cell.text.replace("\n", "") for cell in table.rows[0].cells
            )
            return (
                "基因" in header
                and "突变位点" in header
                and "潜在获益靶向药物" in header
                and "可能耐药或慎重药物" in header
            )

        def set_cell_shading(cell, fill: str) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            shd = tc_pr.find(qn("w:shd"))
            if shd is None:
                shd = OxmlElement("w:shd")
                tc_pr.append(shd)
            shd.set(qn("w:fill"), fill)

        def set_cell_borders(cell) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            borders = tc_pr.find(qn("w:tcBorders"))
            if borders is None:
                borders = OxmlElement("w:tcBorders")
                tc_pr.append(borders)
            for side in ("top", "left", "bottom", "right"):
                border = borders.find(qn(f"w:{side}"))
                if border is None:
                    border = OxmlElement(f"w:{side}")
                    borders.append(border)
                border.set(qn("w:val"), "single")
                border.set(qn("w:sz"), border_size)
                border.set(qn("w:space"), "0")
                border.set(qn("w:color"), border_color)

        def is_plain_text(text: str) -> bool:
            normalized = (text or "").strip()
            return normalized in plain_texts or any(
                token in normalized for token in plain_texts if len(token) > 1
            )

        def force_plain_run(run) -> None:
            run.font.bold = False
            run.font.underline = False
            run.font.color.rgb = body_font_color
            try:
                run.style = doc.styles["Default Paragraph Font"]
            except Exception:
                pass

        def style_cell(cell, row_idx: int, col_idx: int) -> None:
            header = row_idx == 0
            normalized_text = (cell.text or "").strip()
            plain_cell = is_plain_text(normalized_text)
            dash_only = normalized_text in {"-", "--", "—"}
            link_cell = (
                row_idx > 0
                and not plain_cell
                and (col_idx == 0 or (col_idx in {2, 3} and not dash_only))
            )

            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            set_cell_borders(cell)
            if header:
                set_cell_shading(cell, header_fill)

            for paragraph in cell.paragraphs:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                paragraph.paragraph_format.space_before = Pt(0)
                paragraph.paragraph_format.space_after = Pt(0)
                paragraph.paragraph_format.line_spacing = 1.0
                for run in paragraph.runs:
                    self._set_run_font_name(run, font_name)
                    run.font.size = Pt(header_font_size if header else body_font_size)
                    if header:
                        run.font.bold = True
                        run.font.underline = False
                        run.font.color.rgb = header_font_color
                    elif link_cell:
                        run.font.bold = False
                        run.font.underline = link_underline
                        run.font.color.rgb = link_color
                    else:
                        force_plain_run(run)
                    if not header and is_plain_text(run.text):
                        force_plain_run(run)

        for table in doc.tables:
            if not is_variant_summary_table(table):
                continue
            for row_idx, row in enumerate(table.rows):
                row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
                if row_idx == 0:
                    row.height = Cm(0.4)
                else:
                    row.height = Cm(0.5)
                for col_idx, cell in enumerate(row.cells):
                    style_cell(cell, row_idx, col_idx)
                if "targeted_summary_rows" in (context or {}):
                    # python-docx resolves a vertical continuation to the
                    # first cell. Restore the physical continuation's edges too.
                    from docx.table import _Cell

                    for tc in row._tr.tc_lst:
                        if tc.xpath('./w:tcPr/w:vMerge[not(@w:val) or @w:val="continue"]'):
                            set_cell_borders(_Cell(tc, table))
            changed = True

        if changed:
            doc.save(file_path)

    def _restore_variant_detail_table_style(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Restore the reviewed 9-column 2.1 variant-detail table styling."""
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        doc = Document(file_path)
        changed = False
        style_cfg = self._panel_style_config(context, "variant_detail_table")
        font_name = str(style_cfg.get("font_name") or "微软雅黑").strip()
        header_font_size = self._float_config(style_cfg.get("header_font_size"), 9.0)
        body_font_size = self._float_config(style_cfg.get("body_font_size"), 9.0)
        header_fill = self._hex_color_config(style_cfg.get("header_fill"), "00C4D8")
        header_font_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("header_font_color"), "F9FBFA")
        )
        body_font_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("body_font_color"), "000000")
        )
        border_color = self._hex_color_config(style_cfg.get("border_color"), "000000")
        border_size = self._int_text_config(style_cfg.get("border_size"), "6")
        link_underline = self._bool_config(style_cfg.get("link_underline"), True)
        link_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("link_color"), "0000FF")
        )
        plain_texts = {
            str(value).strip()
            for value in (
                style_cfg.get("plain_texts")
                or ["未见突变", "未检出", "未检出有害变异", "-", "--", "—"]
            )
            if str(value).strip()
        }

        def is_variant_detail_table(table) -> bool:
            if len(table.columns) != 9 or len(table.rows) < 2:
                return False
            row0 = " ".join(cell.text.replace("\n", "") for cell in table.rows[0].cells)
            row1 = " ".join(cell.text.replace("\n", "") for cell in table.rows[1].cells)
            return (
                "基因名称" in row0
                and "基因突变信息" in row0
                and "靶向药物信息" in row0
                and "转录本号" in row1
                and "潜在获益靶向药物" in row1
            )

        def set_cell_shading(cell, fill: str) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            shd = tc_pr.find(qn("w:shd"))
            if shd is None:
                shd = OxmlElement("w:shd")
                tc_pr.append(shd)
            shd.set(qn("w:fill"), fill)

        def set_cell_borders(cell) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            borders = tc_pr.find(qn("w:tcBorders"))
            if borders is None:
                borders = OxmlElement("w:tcBorders")
                tc_pr.append(borders)
            for side in ("top", "left", "bottom", "right"):
                border = borders.find(qn(f"w:{side}"))
                if border is None:
                    border = OxmlElement(f"w:{side}")
                    borders.append(border)
                border.set(qn("w:val"), "single")
                border.set(qn("w:sz"), border_size)
                border.set(qn("w:space"), "0")
                border.set(qn("w:color"), border_color)

        def is_plain_text(text: str) -> bool:
            normalized = (text or "").strip()
            return normalized in plain_texts or any(
                token in normalized for token in plain_texts if len(token) > 1
            )

        def force_plain_run(run) -> None:
            run.font.bold = False
            run.font.underline = False
            run.font.color.rgb = body_font_color
            try:
                run.style = doc.styles["Default Paragraph Font"]
            except Exception:
                pass

        def set_run_font(run, *, header: bool, link: bool) -> None:
            self._set_run_font_name(run, font_name)
            run.font.size = Pt(header_font_size if header else body_font_size)
            run.font.bold = True if header else False
            if header:
                run.font.underline = False
                run.font.color.rgb = header_font_color
            elif link:
                run.font.underline = link_underline
                run.font.color.rgb = link_color
            else:
                force_plain_run(run)
            if not header and is_plain_text(run.text):
                force_plain_run(run)

        for table in doc.tables:
            if not is_variant_detail_table(table):
                continue
            for row_idx, row in enumerate(table.rows):
                row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
                row_cells = row.cells
                # A "no mutation" baseline row (位点列 == 未见突变/未检出) lists a
                # gene that was tested but carried no variant. The reviewed report
                # shows that gene name as plain black text, NOT a blue link —
                # only genes with an actual detected variant are link-styled.
                locus_text = row_cells[4].text.strip() if len(row_cells) > 4 else ""
                row_has_variant = not is_plain_text(locus_text)
                for col_idx, cell in enumerate(row_cells):
                    header = row_idx in {0, 1}
                    text = (cell.text or "").strip()
                    plain_cell = is_plain_text(text)
                    dash_only = text in {"", "-", "--", "—"}
                    link = (
                        row_idx >= 2
                        and not plain_cell
                        and (
                            (col_idx == 0 and row_has_variant)
                            or (col_idx in {7, 8} and not dash_only)
                        )
                    )
                    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    set_cell_borders(cell)
                    if header:
                        set_cell_shading(cell, header_fill)
                    for paragraph in cell.paragraphs:
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        paragraph.paragraph_format.space_before = Pt(0)
                        paragraph.paragraph_format.space_after = Pt(0)
                        paragraph.paragraph_format.line_spacing = 1.0
                        for run in paragraph.runs:
                            set_run_font(run, header=header, link=link)
            changed = True

        if changed:
            doc.save(file_path)

    def _restore_biomarker_table_style(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Restore template typography for the TMB/MSI biomarker result table."""
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        doc = Document(file_path)
        changed = False
        style_cfg = self._panel_style_config(context, "biomarker_table")
        font_name = str(style_cfg.get("font_name") or "微软雅黑").strip()
        header_font_size = self._float_config(style_cfg.get("header_font_size"), 10.0)
        body_font_size = self._float_config(style_cfg.get("body_font_size"), 9.0)
        header_fill = self._hex_color_config(style_cfg.get("header_fill"), "00C4D8")
        header_font_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("header_font_color"), "F9FBFA")
        )
        body_font_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("body_font_color"), "000000")
        )
        border_color = self._hex_color_config(style_cfg.get("border_color"), "000000")
        border_size = self._int_text_config(style_cfg.get("border_size"), "6")

        def is_biomarker_table(table) -> bool:
            if len(table.columns) != 3 or not table.rows:
                return False
            text = "\n".join(cell.text for row in table.rows for cell in row.cells)
            return "TMB/MSI/其它生物标志物检测结果" in text and "用药提示" in text

        def set_cell_shading(cell, fill: str) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            shd = tc_pr.find(qn("w:shd"))
            if shd is None:
                shd = OxmlElement("w:shd")
                tc_pr.append(shd)
            shd.set(qn("w:fill"), fill)

        def set_cell_borders(cell) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            borders = tc_pr.find(qn("w:tcBorders"))
            if borders is None:
                borders = OxmlElement("w:tcBorders")
                tc_pr.append(borders)
            for side in ("top", "left", "bottom", "right"):
                border = borders.find(qn(f"w:{side}"))
                if border is None:
                    border = OxmlElement(f"w:{side}")
                    borders.append(border)
                border.set(qn("w:val"), "single")
                border.set(qn("w:sz"), border_size)
                border.set(qn("w:space"), "0")
                border.set(qn("w:color"), border_color)

        def apply_font(run, *, header: bool) -> None:
            self._set_run_font_name(run, font_name)
            run.font.size = Pt(header_font_size if header else body_font_size)
            run.font.bold = True if header else False
            run.font.underline = False
            run.font.color.rgb = header_font_color if header else body_font_color

        for table in doc.tables:
            if not is_biomarker_table(table):
                continue
            for row_idx, row in enumerate(table.rows):
                for cell in row.cells:
                    header = row_idx == 0
                    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    set_cell_borders(cell)
                    if header:
                        set_cell_shading(cell, header_fill)
                    for paragraph in cell.paragraphs:
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        paragraph.paragraph_format.space_before = Pt(0)
                        paragraph.paragraph_format.space_after = Pt(0)
                        paragraph.paragraph_format.line_spacing = 1.0
                        for run in paragraph.runs:
                            apply_font(run, header=header)
            changed = True

        if changed:
            doc.save(file_path)

    def _restore_clinical_result_table_style(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Normalize reviewed borders for 2.2/2.3/3.3 tables and mark detected 3.3 results."""
        from docx.enum.table import WD_ROW_HEIGHT_RULE
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import RGBColor

        doc = Document(file_path)
        changed = False
        style_cfg = self._panel_style_config(context, "clinical_result_tables")
        border_color = self._hex_color_config(style_cfg.get("border_color"), "000000")
        border_size = self._int_text_config(style_cfg.get("border_size"), "6")
        detected_result_color = RGBColor.from_string(
            self._hex_color_config(style_cfg.get("detected_result_color"), "FF0000")
        )
        undetected_values = {
            str(value).strip()
            for value in (
                style_cfg.get("undetected_values")
                or ["", "-", "--", "—", "未检出", "未检出有害变异"]
            )
        }

        def clean_text(value: str) -> str:
            return "".join((value or "").split())

        def header_text(table) -> str:
            if not table.rows:
                return ""
            return clean_text(" ".join(cell.text for cell in table.rows[0].cells))

        def table_kind(table) -> str | None:
            header = header_text(table)
            if (
                len(table.columns) == 3
                and "药物名称" in header
                and "相关基因" in header
                and "药物适应情况" in header
            ):
                return "chemotherapy"
            if (
                len(table.columns) == 3
                and "检测基因" in header
                and "检测内容" in header
                and "检测结果" in header
            ):
                return "nccn"
            if (
                len(table.columns) == 3
                and "基因" in header
                and "检测结果" in header
                and "临床解读" in header
            ):
                return "immune"
            return None

        def set_table_borders(table) -> None:
            tbl_pr = table._tbl.tblPr
            borders = tbl_pr.find(qn("w:tblBorders"))
            if borders is None:
                borders = OxmlElement("w:tblBorders")
                tbl_pr.append(borders)
            for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
                border = borders.find(qn(f"w:{side}"))
                if border is None:
                    border = OxmlElement(f"w:{side}")
                    borders.append(border)
                border.set(qn("w:val"), "single")
                border.set(qn("w:sz"), border_size)
                border.set(qn("w:space"), "0")
                border.set(qn("w:color"), border_color)

        def set_cell_borders(cell) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            borders = tc_pr.find(qn("w:tcBorders"))
            if borders is None:
                borders = OxmlElement("w:tcBorders")
                tc_pr.append(borders)
            for side in ("top", "left", "bottom", "right"):
                border = borders.find(qn(f"w:{side}"))
                if border is None:
                    border = OxmlElement(f"w:{side}")
                    borders.append(border)
                border.set(qn("w:val"), "single")
                border.set(qn("w:sz"), border_size)
                border.set(qn("w:space"), "0")
                border.set(qn("w:color"), border_color)

        def is_detected_result(text: str) -> bool:
            normalized = (text or "").strip()
            compact = clean_text(normalized)
            return bool(
                normalized
                and compact not in {clean_text(value) for value in undetected_values}
                and not compact.startswith("未检出")
            )

        for table in doc.tables:
            kind = table_kind(table)
            if kind is None:
                continue
            set_table_borders(table)
            for row_idx, row in enumerate(table.rows):
                for cell in row.cells:
                    set_cell_borders(cell)
                if kind == "immune" and row_idx > 0 and len(row.cells) >= 2:
                    result_cell = row.cells[1]
                    if "targeted_summary_rows" in (context or {}):
                        from reportgen.core.processors.lung_final import color_immune_result

                        # Fixed-height rows clipped the last line of CNV warnings and
                        # longer multi-site results even when all XML text survived.
                        if row.height_rule == WD_ROW_HEIGHT_RULE.EXACTLY:
                            row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
                        color_immune_result(result_cell, is_detected_result, detected_result_color)
                    elif is_detected_result(result_cell.text):
                        for paragraph in result_cell.paragraphs:
                            for run in paragraph.runs:
                                run.font.color.rgb = detected_result_color
                                run.font.underline = False
            changed = True

        if changed:
            doc.save(file_path)

    def _apply_targeted_drug_brand_summary(self, file_path: str, context: dict) -> None:
        """Render the targeted-drug brand note for slim golden-template chains.

        CRC golden templates deliberately skip the broad ``report_content``
        processor. This focused processor prevents the reviewed template's
        static drug list from leaking into a newly generated case.
        """
        doc = Document(file_path)
        changed = self._apply_targeted_drug_brand_summary_to_doc(
            doc,
            context,
            require_marker=True,
        )
        if "targeted_summary_rows" in context:
            from reportgen.core.processors.lung_final import prepare_layout

            prepare_layout(doc, context)
            changed = True
        if changed:
            doc.save(file_path)

    def _apply_targeted_drug_brand_summary_to_doc(
        self,
        doc,
        context: dict,
        *,
        require_marker: bool = False,
    ) -> bool:
        import re

        marker = "上表涉及的已上市的药物名称及对应的商品名称"
        alias_marker = "上表涉及的药物名称及对应的商品名或别名"
        candidates = [
            paragraph
            for paragraph in doc.paragraphs
            if marker in (paragraph.text or "") or alias_marker in (paragraph.text or "")
        ]
        targeted = next(
            (
                paragraph
                for paragraph in candidates
                if re.match(r"^\s*2\s*[.．]", paragraph.text or "")
            ),
            candidates[0] if candidates else None,
        )
        if targeted is None:
            if require_marker:
                raise RuntimeError("Targeted-drug brand-summary marker is missing")
            return False

        brand_summary = str(context.get("targeted_drug_brand_summary") or "").strip()
        if brand_summary:
            label = alias_marker if context.get("targeted_brand_includes_alias") else marker
            desired = f"2.{label}：{brand_summary}"
        else:
            desired = "2.上表未涉及可汇总商品名的已上市药物。"
        if (targeted.text or "") == desired:
            return False
        if targeted.runs:
            targeted.runs[0].text = desired
            for run in targeted.runs[1:]:
                run.text = ""
        else:
            targeted.add_run(desired)
        return True

    def _apply_immune_table_notes(self, file_path: str, context: dict) -> None:
        """Standalone processor: apply the immune-table conditional footnotes.

        The golden-template chain skips the heavyweight ``report_content``
        processor, so this thin processor adds the conditional immune-table notes
        (TMB-H FDA sentence, TMB/MSI biomarker-conflict note) and renumbers the
        trailing 药物名称 note, without the other report-content surgery.
        """
        doc = Document(file_path)
        changed = self._apply_immune_table_notes_to_doc(doc, context)
        if changed:
            doc.save(file_path)

    def _recolor_part3_intro_marker(self, file_path: str) -> None:
        """File-path wrapper that runs the Part 3 ❖ recolor and saves.

        Must run AFTER the LibreOffice/native field refreshes (which rebuild
        numbering.xml and re-introduce the template's red ❖ color); placing it
        in the final ``underlines_and_styles`` processor guarantees the black
        marker survives to the delivered document.
        """
        doc = Document(file_path)
        if self._recolor_part3_intro_marker_to_doc(doc):
            doc.save(file_path)

    def _recolor_part3_intro_marker_to_doc(self, doc) -> bool:
        """Make the 第三部分 1.基因变异解析 intro list marker (❖) black.

        The intro paragraph ("在本次检测范围内，检出体细胞变异：N个 …") is a list
        item whose Wingdings ❖ bullet is defined red (numbering rPr color FF0000)
        in the golden template. The reviewed report shows this marker in black,
        so recolor the bullet of that paragraph's numbering level to 000000.
        """
        from docx.oxml.ns import qn

        target = None
        for paragraph in doc.paragraphs:
            text = paragraph.text or ""
            if (
                "在本次检测范围内" in text
                and "检出体细胞变异" in text
                and "其中与靶向" in text
            ):
                target = paragraph
                break
        if target is None:
            return False
        p_pr = target._p.find(qn("w:pPr"))
        num_pr = p_pr.find(qn("w:numPr")) if p_pr is not None else None
        num_id_el = num_pr.find(qn("w:numId")) if num_pr is not None else None
        if num_id_el is None:
            return False
        num_id = num_id_el.get(qn("w:val"))

        try:
            numbering = doc.part.numbering_part.element
        except Exception:
            return False

        abstract_id = None
        for num in numbering.findall(qn("w:num")):
            if num.get(qn("w:numId")) == num_id:
                abstract_ref = num.find(qn("w:abstractNumId"))
                abstract_id = (
                    abstract_ref.get(qn("w:val")) if abstract_ref is not None else None
                )
                break
        if abstract_id is None:
            return False

        changed = False
        for abstract in numbering.findall(qn("w:abstractNum")):
            if abstract.get(qn("w:abstractNumId")) != abstract_id:
                continue
            for level in abstract.findall(qn("w:lvl")):
                if level.get(qn("w:ilvl")) != "0":
                    continue
                level_rpr = level.find(qn("w:rPr"))
                if level_rpr is None:
                    continue
                color = level_rpr.find(qn("w:color"))
                if color is not None and (color.get(qn("w:val")) or "").upper() not in (
                    "000000",
                    "AUTO",
                ):
                    color.set(qn("w:val"), "000000")
                    changed = True
        return changed

    def _apply_immune_table_notes_to_doc(self, doc, context: dict) -> bool:
        """Add/strip the immune-table conditional footnotes and renumber.

        Notes shipped by the template: 1.FoundationOne, 2.#帕博利珠..., and the
        trailing N.上表涉及的已上市药物名称. The TMB-H FDA sentence and the
        biomarker-conflict note are conditional (absent from the template) and are
        inserted here when applicable, then the 药物名称 note is renumbered to
        "3." (no conflict note) or "4." (conflict note present).
        """
        import copy as _copy
        import re

        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt

        def normalized_status(value) -> str:
            return str(value or "").strip().upper()

        def has_tmb_h() -> bool:
            status = normalized_status(context.get("tmb_status"))
            if status in {"H", "HIGH", "TMB-H"} or "TMB-H" in status:
                return True
            if status:
                return False
            return "TMB-H" in str(context.get("tmb_summary") or "").upper()

        def has_msi_h() -> bool:
            status = normalized_status(context.get("msi_status"))
            if status in {"MSI-H", "MSIH", "HIGH"} or "MSI-H" in status:
                return True
            if status:
                return False
            return "MSI-H" in str(context.get("msi_summary") or "").upper()

        def has_known(field: str) -> bool:
            status = normalized_status(context.get(field))
            return bool(
                status and status not in {"未检测", "NOT DETECTED", "NA", "N/A", "NONE"}
            )

        def has_conflict() -> bool:
            tmb_positive = has_tmb_h()
            msi_positive = has_msi_h()
            return (tmb_positive and has_known("msi_status") and not msi_positive) or (
                msi_positive and has_known("tmb_status") and not tmb_positive
            )

        def set_paragraph_text(paragraph, text: str) -> bool:
            if paragraph.runs:
                paragraph.runs[0].text = text
                for run in paragraph.runs[1:]:
                    run.text = ""
            else:
                paragraph.add_run(text)
            return True

        def remove_paragraph(paragraph) -> bool:
            parent = paragraph._element.getparent()
            if parent is None:
                return False
            parent.remove(paragraph._element)
            return True

        tmb_h_sentence = (
            "并且，FDA 已批准帕博利珠单抗用于治疗 TMB-H 的不可切除或转移性的成人"
            "和儿童实体瘤。"
        )
        conflict_note = (
            "目前已知的免疫治疗生物标志物包括TMB、MSI、PD-L1表达、免疫疗效正相关/"
            "负相关/超进展基因等。值得注意的是，TMB、MSI、PD-L1表达预测生物标志物"
            "是相对独立的预测指标，对免疫治疗临床获益率的评估具有独立性，建议您"
            "结合临床实际情况选择治疗方案。"
        )
        tmb_h_sentence_re = re.compile(
            r"并且，\s*FDA\s*已批准帕博利珠单抗用于治疗\s*TMB-H\s*的不可切除或转移性的成人和儿童实体瘤。"
        )

        changed = False
        immune_note2 = None
        immune_conflict = None
        immune_drugnames = None
        for paragraph in doc.paragraphs:
            text = paragraph.text or ""
            if "#帕博利珠单抗" in text and "批准用于治疗" in text:
                immune_note2 = paragraph
            elif "免疫治疗生物标志物包括" in text and "相对独立" in text:
                immune_conflict = paragraph
            elif (
                "上表涉及的已上市的药物名称及对应的商品名称" in text
                and "帕博利珠单抗[可瑞达]" in text
            ):
                immune_drugnames = paragraph

        # 1) TMB-H FDA sentence on note 2 (append when TMB-H, strip when not).
        if immune_note2 is not None:
            note_text = immune_note2.text or ""
            has_sentence = bool(tmb_h_sentence_re.search(note_text))
            if has_tmb_h():
                if not has_sentence:
                    base = re.sub(r"\s+。", "。", note_text).rstrip()
                    if base and not base.endswith("。"):
                        base += "。"
                    changed = (
                        set_paragraph_text(immune_note2, base + tmb_h_sentence)
                        or changed
                    )
            elif has_sentence:
                new_text = re.sub(
                    r"\s+。", "。", tmb_h_sentence_re.sub("", note_text)
                ).strip()
                changed = set_paragraph_text(immune_note2, new_text) or changed

        # 2) Biomarker-independence note (insert when conflict, remove when not).
        if has_conflict():
            if immune_conflict is None and immune_drugnames is not None:
                clone = _copy.deepcopy(immune_drugnames._p)
                runs = clone.findall(qn("w:r"))
                if runs:
                    first = runs[0]
                    for t in first.findall(qn("w:t")):
                        first.remove(t)
                    t = OxmlElement("w:t")
                    t.set(qn("xml:space"), "preserve")
                    t.text = "3. " + conflict_note
                    first.append(t)
                    for extra in runs[1:]:
                        clone.remove(extra)
                immune_drugnames._p.addprevious(clone)
                immune_conflict = clone
                changed = True
        elif immune_conflict is not None:
            changed = remove_paragraph(immune_conflict) or changed
            immune_conflict = None

        # 3) Renumber the trailing 药物名称 note: 3 (no conflict) or 4 (conflict).
        if immune_drugnames is not None:
            target_num = 4 if immune_conflict is not None else 3
            joined = "".join(run.text or "" for run in immune_drugnames.runs)
            match = re.match(r"^\s*(\d+)\s*[.\．]", joined)
            if match and match.group(1) != str(target_num):
                body = re.sub(r"^\s*\d+\s*[.\．]\s*", "", joined, count=1)
                changed = (
                    set_paragraph_text(immune_drugnames, f"{target_num}. {body}")
                    or changed
                )

            # This reviewed note can contain many approved drug/brand pairs.
            # Keep it compact enough to close with the biomarker table; without
            # an explicit note style, two trailing lines were stranded on an
            # otherwise empty page immediately before the forced Part-2 page.
            note_style = self._panel_style_config(context, "biomarker_table")
            note_font_size = self._float_config(note_style.get("note_font_size"), 8.0)
            note_line_spacing = self._float_config(
                note_style.get("note_line_spacing"), 1.0
            )
            fmt = immune_drugnames.paragraph_format
            if fmt.space_before is None or fmt.space_before.pt != 0:
                fmt.space_before = Pt(0)
                changed = True
            if fmt.space_after is None or fmt.space_after.pt != 0:
                fmt.space_after = Pt(0)
                changed = True
            if fmt.line_spacing != note_line_spacing:
                fmt.line_spacing = note_line_spacing
                changed = True
            for run in immune_drugnames.runs:
                if run.font.size is None or run.font.size.pt != note_font_size:
                    run.font.size = Pt(note_font_size)
                    changed = True

        return changed

    def _apply_report_content_fixes(
        self,
        file_path: str,
        context: dict,
        template_path: str | None = None,
    ) -> None:
        """Apply deterministic report-level fixes that are hard to express in Jinja.

        This keeps one shared template usable for both 358 and 301 CRC reports while
        matching the reviewed final-report layout.
        """
        import os
        import re
        import tempfile
        from zipfile import ZipFile

        from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt

        doc = Document(file_path)
        changed = False
        content_cfg = self._report_content_config(context)

        class ParagraphProxy:
            def __init__(self, element):
                self._p = element

        def iter_all_paragraphs(container):
            for p in container.paragraphs:
                yield p
            for table in container.tables:
                for row in table.rows:
                    for cell in row.cells:
                        yield from iter_all_paragraphs(cell)

        def replace_in_runs(paragraph, replacer) -> bool:
            updated = False
            for run in paragraph.runs:
                old = run.text
                new = replacer(old)
                if new != old:
                    run.text = new
                    updated = True
            return updated

        def set_paragraph_text(paragraph, text: str) -> bool:
            if paragraph.runs:
                paragraph.runs[0].text = text
                for run in paragraph.runs[1:]:
                    run.text = ""
            else:
                paragraph.add_run(text)
            return True

        def remove_paragraph(paragraph) -> bool:
            element = paragraph._element
            parent = element.getparent()
            if parent is None:
                return False
            parent.remove(element)
            return True

        def insert_paragraph_after(
            paragraph,
            text: str,
            *,
            bold: bool = False,
            size: float = 10.5,
            color: str | None = None,
            page_break_before: bool = False,
            space_before_pt: float | None = None,
            space_after_pt: float | None = None,
            first_line_indent_cm: float | None = None,
            line_spacing_multiple: float | None = None,
        ):
            new_p = OxmlElement("w:p")
            ppr = None

            def get_ppr():
                nonlocal ppr
                if ppr is None:
                    ppr = OxmlElement("w:pPr")
                return ppr

            if page_break_before:
                pbr = OxmlElement("w:pageBreakBefore")
                get_ppr().append(pbr)
            if first_line_indent_cm is not None:
                ind = OxmlElement("w:ind")
                ind.set(
                    qn("w:firstLine"),
                    str(int(float(first_line_indent_cm) * 567)),
                )
                get_ppr().append(ind)
            if (
                space_before_pt is not None
                or space_after_pt is not None
                or line_spacing_multiple is not None
            ):
                spacing = OxmlElement("w:spacing")
                if space_before_pt is not None:
                    spacing.set(qn("w:before"), str(int(float(space_before_pt) * 20)))
                if space_after_pt is not None:
                    spacing.set(qn("w:after"), str(int(float(space_after_pt) * 20)))
                if line_spacing_multiple is not None:
                    spacing.set(
                        qn("w:line"), str(int(float(line_spacing_multiple) * 240))
                    )
                    spacing.set(qn("w:lineRule"), "auto")
                get_ppr().append(spacing)
            if ppr is not None:
                new_p.append(ppr)
            run = OxmlElement("w:r")
            rpr = OxmlElement("w:rPr")
            if bold:
                rpr.append(OxmlElement("w:b"))
            if size:
                sz = OxmlElement("w:sz")
                sz.set(qn("w:val"), str(int(size * 2)))
                rpr.append(sz)
                sz_cs = OxmlElement("w:szCs")
                sz_cs.set(qn("w:val"), str(int(size * 2)))
                rpr.append(sz_cs)
            if color:
                c = OxmlElement("w:color")
                c.set(qn("w:val"), color)
                rpr.append(c)
            run.append(rpr)
            t = OxmlElement("w:t")
            t.text = text
            t.set(qn("xml:space"), "preserve")
            run.append(t)
            new_p.append(run)
            paragraph._p.addnext(new_p)
            return ParagraphProxy(new_p)

        def insert_spacer_after(paragraph, space_after_pt: float):
            new_p = OxmlElement("w:p")
            ppr = OxmlElement("w:pPr")
            spacing = OxmlElement("w:spacing")
            spacing.set(qn("w:after"), str(int(float(space_after_pt) * 20)))
            ppr.append(spacing)
            new_p.append(ppr)
            paragraph._p.addnext(new_p)
            return ParagraphProxy(new_p)

        def set_table_no_borders(table) -> None:
            tbl_pr = table._tbl.tblPr
            borders = tbl_pr.find(qn("w:tblBorders"))
            if borders is None:
                borders = OxmlElement("w:tblBorders")
                tbl_pr.append(borders)
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                elem = borders.find(qn(f"w:{edge}"))
                if elem is None:
                    elem = OxmlElement(f"w:{edge}")
                    borders.append(elem)
                elem.set(qn("w:val"), "nil")

        def cm_to_twips(value: float) -> int:
            return int(float(value) * 567)

        def set_cell_margins_zero(cell) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_mar = tc_pr.find(qn("w:tcMar"))
            if tc_mar is None:
                tc_mar = OxmlElement("w:tcMar")
                tc_pr.append(tc_mar)
            for edge in ("top", "left", "bottom", "right"):
                elem = tc_mar.find(qn(f"w:{edge}"))
                if elem is None:
                    elem = OxmlElement(f"w:{edge}")
                    tc_mar.append(elem)
                elem.set(qn("w:w"), "0")
                elem.set(qn("w:type"), "dxa")

        def set_fixed_table_widths(table, widths_cm: list[float]) -> None:
            table.autofit = False
            tbl = table._tbl
            tbl_pr = tbl.tblPr
            layout = tbl_pr.find(qn("w:tblLayout"))
            if layout is None:
                layout = OxmlElement("w:tblLayout")
                tbl_pr.append(layout)
            layout.set(qn("w:type"), "fixed")

            total = sum(cm_to_twips(width) for width in widths_cm)
            tbl_w = tbl_pr.find(qn("w:tblW"))
            if tbl_w is None:
                tbl_w = OxmlElement("w:tblW")
                tbl_pr.append(tbl_w)
            tbl_w.set(qn("w:type"), "dxa")
            tbl_w.set(qn("w:w"), str(total))

            grid = tbl.find(qn("w:tblGrid"))
            if grid is None:
                grid = OxmlElement("w:tblGrid")
                tbl.insert(1, grid)
            for child in list(grid):
                grid.remove(child)
            for width in widths_cm:
                col = OxmlElement("w:gridCol")
                col.set(qn("w:w"), str(cm_to_twips(width)))
                grid.append(col)

            for row in table.rows:
                for idx, cell in enumerate(row.cells):
                    width = cm_to_twips(widths_cm[min(idx, len(widths_cm) - 1)])
                    tc_pr = cell._tc.get_or_add_tcPr()
                    tc_w = tc_pr.find(qn("w:tcW"))
                    if tc_w is None:
                        tc_w = OxmlElement("w:tcW")
                        tc_pr.append(tc_w)
                    tc_w.set(qn("w:type"), "dxa")
                    tc_w.set(qn("w:w"), str(width))

        temp_paths: list[str] = []

        def resolve_contact_qr(contact_cfg: dict) -> str | None:
            qr_path = str(contact_cfg.get("qr_image_path") or "").strip()
            if qr_path:
                path = Path(qr_path).expanduser()
                if not path.is_absolute():
                    path = Path(file_path).resolve().parent / path
                if path.exists():
                    return str(path)

            media_name = str(contact_cfg.get("qr_template_media") or "").strip()
            if not media_name or not template_path:
                return None
            tpl = Path(template_path)
            if not tpl.exists():
                return None
            try:
                with ZipFile(tpl) as zf:
                    if media_name not in zf.namelist():
                        return None
                    suffix = Path(media_name).suffix or ".png"
                    handle = tempfile.NamedTemporaryFile(
                        delete=False,
                        suffix=suffix,
                    )
                    with handle:
                        handle.write(zf.read(media_name))
                    temp_paths.append(handle.name)
                    return handle.name
            except Exception:
                return None

        def insert_contact_block_after(paragraph, contact_cfg: dict):
            if not isinstance(contact_cfg, dict) or not self._truthy(
                contact_cfg.get("enabled", True)
            ):
                return paragraph, False

            lines = contact_cfg.get("lines") or []
            lines = [str(line).strip() for line in lines if str(line).strip()]
            if not lines:
                return paragraph, False

            current = paragraph
            space_before = self._float_config(contact_cfg.get("space_before_pt"), 0.0)
            if space_before > 0:
                current = insert_spacer_after(current, space_before)

            table = doc.add_table(rows=1, cols=2)
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            set_table_no_borders(table)
            left_width = self._float_config(contact_cfg.get("left_width_cm"), 10.5)
            right_width = self._float_config(contact_cfg.get("right_width_cm"), 4.0)
            font_size = self._float_config(contact_cfg.get("font_size"), 9.0)
            qr_width = self._float_config(contact_cfg.get("qr_width_cm"), 3.6)

            for idx, cell in enumerate(table.rows[0].cells):
                cell.vertical_alignment = WD_ALIGN_VERTICAL.TOP
                cell.width = Cm(left_width if idx == 0 else right_width)
                set_cell_margins_zero(cell)
            set_fixed_table_widths(table, [left_width, right_width])

            left = table.rows[0].cells[0]
            left.text = ""
            for idx, line in enumerate(lines):
                p = left.paragraphs[0] if idx == 0 else left.add_paragraph()
                p.paragraph_format.space_after = Pt(8)
                p.paragraph_format.space_before = Pt(0)
                run = p.add_run(line)
                run.font.size = Pt(font_size)

            right = table.rows[0].cells[1]
            right.text = ""
            p = right.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            qr = resolve_contact_qr(contact_cfg)
            if qr:
                run = p.add_run()
                run.add_picture(qr, width=Cm(qr_width))

            current._p.addnext(table._tbl)
            return ParagraphProxy(table._tbl), True

        def ensure_page_break_before(paragraph) -> bool:
            ppr = paragraph._p.get_or_add_pPr()
            if ppr.find(qn("w:pageBreakBefore")) is not None:
                return False
            ppr.append(OxmlElement("w:pageBreakBefore"))
            return True

        def normalized_status(value) -> str:
            return str(value or "").strip().upper()

        def has_tmb_h() -> bool:
            status = normalized_status(context.get("tmb_status"))
            if status in {"H", "HIGH", "TMB-H"}:
                return True
            if status:
                return False
            return "TMB-H" in str(context.get("tmb_summary") or "").upper()

        def has_msi_h() -> bool:
            status = normalized_status(context.get("msi_status"))
            if status in {"MSI-H", "MSIH", "HIGH"}:
                return True
            if status:
                return False
            return "MSI-H" in str(context.get("msi_summary") or "").upper()

        def has_known_tmb() -> bool:
            status = normalized_status(context.get("tmb_status"))
            return bool(
                status and status not in {"未检测", "NOT DETECTED", "NA", "N/A", "NONE"}
            )

        def has_known_msi() -> bool:
            status = normalized_status(context.get("msi_status"))
            return bool(
                status and status not in {"未检测", "NOT DETECTED", "NA", "N/A", "NONE"}
            )

        def has_immune_biomarker_conflict() -> bool:
            tmb_positive = has_tmb_h()
            msi_positive = has_msi_h()
            return (tmb_positive and has_known_msi() and not msi_positive) or (
                msi_positive and has_known_tmb() and not tmb_positive
            )

        def compact_date(text: str) -> str:
            return re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", r"\1\2\3", text)

        def dotted_date(text: str) -> str:
            return re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", r"\1.\2.\3", text)

        def normalized_project_code(value: str) -> str:
            text = str(value or "").strip().upper()
            if not text:
                return ""
            match = re.search(
                r"\b(?:MLJY[-_ ]?)?([A-Z]{1,5}\d{5,}[A-Z]?)\b",
                text,
                flags=re.IGNORECASE,
            )
            return match.group(1).upper() if match else text

        # Cover dates use compact yyyymmdd; signature/report footer uses yyyy.mm.dd.
        for paragraph in doc.paragraphs:
            text = paragraph.text or ""
            if "报告导读" in text:
                break
            if "送检日期" in text or "报告日期" in text:
                changed = replace_in_runs(paragraph, compact_date) or changed

        for paragraph in doc.paragraphs:
            text = paragraph.text or ""
            if "检测者" in text and "报告日期" in text:
                changed = replace_in_runs(paragraph, dotted_date) or changed

        # Keep the front matter aligned with the reviewed report: cover, report
        # guide, patient letter, and TOC are separate pages.
        for paragraph in doc.paragraphs:
            if (paragraph.text or "").strip() == "报告导读":
                changed = ensure_page_break_before(paragraph) or changed
                break

        # The first information table displays project code, not the source MLS file id.
        sample_id = str(context.get("sample_id") or "").strip()
        report_number = str(context.get("report_number") or "").strip()
        project_code = normalized_project_code(sample_id) or normalized_project_code(
            report_number
        )
        if project_code:
            for table in doc.tables:
                for row in table.rows:
                    row_text = " ".join(cell.text for cell in row.cells)
                    if "项目编码" not in row_text:
                        continue
                    for cell in row.cells:
                        if sample_id and sample_id in cell.text:
                            for p in cell.paragraphs:
                                changed = (
                                    replace_in_runs(
                                        p, lambda s: s.replace(sample_id, project_code)
                                    )
                                    or changed
                                )
                    break

        # 301/358 report body should reflect the selected project gene count.
        project_name = str(context.get("project_name") or "").strip()
        panel_match = re.search(r"(\d+)\s*基因", project_name)
        if panel_match:
            panel_count = panel_match.group(1)
            for paragraph in doc.paragraphs:
                if (
                    "与肿瘤密切相关的" in (paragraph.text or "")
                    and "个基因" in paragraph.text
                ):
                    # The numeric token is split into its own run in the template.
                    for run in paragraph.runs:
                        if run.text.strip().isdigit():
                            run.text = re.sub(r"\d+", panel_count, run.text)
                            changed = True
                    changed = (
                        replace_in_runs(
                            paragraph,
                            lambda s: re.sub(
                                r"与肿瘤密切相关的\d+个基因",
                                f"与肿瘤密切相关的{panel_count}个基因",
                                s,
                            ),
                        )
                        or changed
                    )

        changed = (
            self._apply_targeted_drug_brand_summary_to_doc(
                doc,
                context,
            )
            or changed
        )

        # Immune-table conditional footnotes (TMB-H sentence / biomarker-conflict
        # note) + numbering. Extracted so the golden-template chain (which skips
        # the full report_content processor) can run it as a standalone step.
        changed = self._apply_immune_table_notes_to_doc(doc, context) or changed

        # Patient info table should stop at project code; hospital/pathology/QC rows
        # were requested to be removed from this location.
        remove_markers = ("送检医院", "病理号", "平均深度", "Q30", "覆盖度")
        for table in doc.tables:
            if not any(
                "项目编码" in cell.text for row in table.rows for cell in row.cells
            ):
                continue
            for row in list(table.rows):
                row_text = " ".join(cell.text for cell in row.cells)
                if any(marker in row_text for marker in remove_markers):
                    row._tr.getparent().remove(row._tr)
                    changed = True
            break

        # Add the configured consultation line before the patient letter if missing.
        consultation_line = str(context.get("consultation_line") or "").strip()
        has_phone = bool(consultation_line) and any(
            consultation_line in (p.text or "") for p in doc.paragraphs
        )
        if consultation_line and not has_phone:
            for paragraph in doc.paragraphs:
                if "检测结果仅对本次送检样本负责" not in (paragraph.text or ""):
                    continue
                new_p = OxmlElement("w:p")
                ppr = OxmlElement("w:pPr")
                jc = OxmlElement("w:jc")
                jc.set(qn("w:val"), "left")
                ppr.append(jc)
                new_p.append(ppr)
                r = OxmlElement("w:r")
                rpr = OxmlElement("w:rPr")
                b = OxmlElement("w:b")
                rpr.append(b)
                r.append(rpr)
                t = OxmlElement("w:t")
                t.text = consultation_line
                r.append(t)
                new_p.append(r)
                paragraph._p.addnext(new_p)
                changed = True
                break

        # The reviewed CRC report contains a fuller patient letter than the base
        # template. The inserted paragraphs are configured under
        # settings.report_content.patient_letter.
        letter_text = "\n".join(p.text or "" for p in iter_all_paragraphs(doc))
        letter_cfg = (
            content_cfg.get("patient_letter") if isinstance(content_cfg, dict) else {}
        )
        letter_cfg = letter_cfg if isinstance(letter_cfg, dict) else {}
        greeting_specs = self._paragraph_specs(letter_cfg.get("after_greeting"))
        modern_specs = self._paragraph_specs(letter_cfg.get("after_modern_medicine"))
        configured_letter_text = "\n".join(
            text for text, _ in greeting_specs + modern_specs
        )
        has_configured_letter = bool(configured_letter_text) and all(
            text and text in letter_text
            for text, _ in greeting_specs + modern_specs
            if "{" not in text
        )
        if (greeting_specs or modern_specs) and not has_configured_letter:
            project_display = str(
                context.get("project_name")
                or context.get("project_display_name")
                or "本次基因检测"
            ).strip()
            format_values = {
                "project_name": project_display,
                "project_display_name": project_display,
            }
            greeting = None
            modern = None
            for paragraph in iter_all_paragraphs(doc):
                text = (paragraph.text or "").strip()
                if text == "您好！" and greeting is None:
                    greeting = paragraph
                if "现代医学已经证明" in text and modern is None:
                    modern = paragraph
            if greeting is not None:
                current = greeting
                for text, options in greeting_specs:
                    current = insert_paragraph_after(
                        current,
                        self._format_static_text(text, format_values),
                        **({"size": 10.5} | options),
                    )
                changed = True
            if modern is not None:
                current = modern
                for text, options in modern_specs:
                    current = insert_paragraph_after(
                        current,
                        self._format_static_text(text, format_values),
                        **({"size": 10.5} | options),
                    )
                changed = True

        # The patient letter starts on a new page.
        for paragraph in iter_all_paragraphs(doc):
            if (paragraph.text or "").strip() != "致您的一封信":
                continue
            changed = ensure_page_break_before(paragraph) or changed
            break

        # Restore configured company-introduction tail pages after the NGS method
        # limitation section.
        full_text = "\n".join(p.text or "" for p in iter_all_paragraphs(doc))
        tail_cfg = (
            content_cfg.get("tail_content") if isinstance(content_cfg, dict) else {}
        )
        tail_cfg = tail_cfg if isinstance(tail_cfg, dict) else {}
        tail_marker = str(tail_cfg.get("marker_text") or "").strip()
        tail_anchor = str(tail_cfg.get("anchor_text") or "").strip()
        tail_specs = self._paragraph_specs(tail_cfg.get("paragraphs"))
        if tail_marker and tail_anchor and tail_specs and tail_marker not in full_text:
            for paragraph in doc.paragraphs:
                if tail_anchor not in (paragraph.text or ""):
                    continue
                current = paragraph
                for text, kwargs in tail_specs:
                    current = insert_paragraph_after(current, text, **kwargs)
                current, contact_changed = insert_contact_block_after(
                    current,
                    tail_cfg.get("contact_block") or {},
                )
                changed = contact_changed or changed
                changed = True
                break

        if tail_marker and tail_marker in full_text:
            contact_cfg = tail_cfg.get("contact_block") or {}
            contact_lines = [
                str(line).strip()
                for line in (contact_cfg.get("lines") or [])
                if str(line).strip()
            ]
            if contact_lines and not all(line in full_text for line in contact_lines):
                for paragraph in doc.paragraphs:
                    if tail_marker not in (paragraph.text or ""):
                        continue
                    current = paragraph
                    # Attach the contact block after the last configured intro
                    # paragraph if it already exists.
                    for candidate in doc.paragraphs:
                        if (
                            "助力我国肿瘤精准医学的发展" in (candidate.text or "")
                            and candidate._p.getparent() is not None
                        ):
                            current = candidate
                    _, contact_changed = insert_contact_block_after(
                        current,
                        contact_cfg,
                    )
                    changed = contact_changed or changed
                    changed = True
                    break

        if changed:
            doc.save(file_path)
        for path in temp_paths:
            try:
                os.unlink(path)
            except OSError:
                pass

    def validate_template_contract(
        self,
        template_path: str,
        context: dict,
        contract_spec: dict | None = None,
    ) -> dict:
        """Validate template references and optional panel-declared requirements.

        Returns:
            A JSON-serializable dict describing missing variables/fields.
        """
        contract = extract_template_contract(template_path)
        validation = validate_contract(contract, context=context)
        declared_report = None
        declared_ok = True
        if contract_spec:
            declared_validation = validate_declared_contract(
                template_path,
                contract,
                contract_spec,
            )
            declared_report = declared_validation_to_dict(
                declared_validation,
                contract_spec,
            )
            declared_ok = bool(declared_validation.ok)

        return {
            "ok": bool(validation.ok and declared_ok),
            "template_path": contract.template_path,
            "required_paths": list(contract.required_paths),
            "required_lists": list(contract.required_lists),
            "loop_row_fields": {
                k: list(v) for k, v in contract.loop_row_fields.items()
            },
            "missing_paths": list(validation.missing_paths),
            "missing_lists": list(validation.missing_lists),
            "missing_row_fields": {
                k: list(v) for k, v in validation.missing_row_fields.items()
            },
            "missing_row_examples": validation.missing_row_examples,
            "declared_contract": declared_report,
        }

    def validate_template(self, template_path: str) -> tuple[bool, Optional[str]]:
        """
        验证模板文件

        Args:
            template_path: 模板文件路径

        Returns:
            (是否有效, 错误消息)
        """
        # 基本文件验证
        is_valid, error = validate_docx_file(template_path, must_exist=True)
        if not is_valid:
            return False, error

        # 尝试加载模板
        try:
            try:
                from docxtpl import DocxTemplate
            except ModuleNotFoundError:
                return False, (
                    "缺少依赖 'docxtpl'，无法校验模板；请先安装 requirements.txt 中的依赖"
                )

            DocxTemplate(template_path)
            self.logger.debug("模板验证成功", template=template_path)
            return True, None
        except Exception as e:
            error_msg = f"模板文件无效: {e}"
            self.logger.error("模板验证失败", template=template_path, error=str(e))
            return False, error_msg

    def get_template_variables(self, template_path: str) -> list[str]:
        """
        获取模板中的变量列表

        Args:
            template_path: 模板文件路径

        Returns:
            变量名列表（包括单值变量和循环变量）
        """
        import re
        from zipfile import ZipFile

        try:
            variables = set()

            # 读取docx文件（本质是zip包）
            with ZipFile(template_path, "r") as zf:
                # 读取document.xml（主要内容）
                xml_files = [
                    "word/document.xml",
                    "word/header1.xml",
                    "word/header2.xml",
                    "word/footer1.xml",
                    "word/footer2.xml",
                ]

                for xml_file in xml_files:
                    try:
                        content = zf.read(xml_file).decode("utf-8")

                        # 提取 {{ variable }} 格式的变量
                        # 匹配单值变量: {{ var }} 或 {{ obj.attr }}
                        single_var_re = (
                            r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*"
                            r"(?:\.[a-zA-Z_][a-zA-Z0-9_]*)?)\s*\}\}"
                        )
                        single_vars = re.findall(
                            single_var_re,
                            content,
                        )
                        variables.update(single_vars)

                        # 提取 {% for item in list %} 中的list变量
                        for_vars = re.findall(
                            r"\{%\s*for\s+\w+\s+in\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*%\}",
                            content,
                        )
                        variables.update(for_vars)

                        # 提取 row.xxx 格式（循环内的字段引用）
                        row_vars = re.findall(r"row\.([a-zA-Z_][a-zA-Z0-9_]*)", content)
                        variables.update([f"row.{v}" for v in row_vars])

                        # 提取 row['xxx'] 格式
                        row_bracket_vars = re.findall(r"row\['([^']+)'\]", content)
                        variables.update([f"row['{v}']" for v in row_bracket_vars])

                    except KeyError:
                        # 文件不存在，跳过
                        continue

            result = sorted(list(variables))
            self.logger.debug(
                "提取模板变量成功", template=template_path, count=len(result)
            )
            return result

        except Exception as e:
            self.logger.error("提取模板变量失败", template=template_path, error=str(e))
            return []

    def validate_template_variables(
        self,
        template_path: str,
        available_variables: list[str],
        *,
        available_row_keys: Optional[set[str]] = None,
    ) -> tuple[bool, list[str], list[str]]:
        """
        校验模板变量是否都有对应的数据源

        Args:
            template_path: 模板文件路径
            available_variables: 可用的变量名列表（来自mapping配置）

        Returns:
            (是否全部匹配, 缺失变量列表, 未使用变量列表)
        """
        template_vars = self.get_template_variables(template_path)

        # 分离单值变量和循环变量
        single_vars = [
            v
            for v in template_vars
            if not v.startswith("row.") and not v.startswith("row[")
        ]

        # 检查缺失的变量（模板中有，但mapping中没有）
        missing_vars = [v for v in single_vars if v not in available_variables]

        # 校验循环行字段（row.* / row['*']）是否在mapping的列定义/同义词中出现
        if available_row_keys is not None:
            row_vars = [
                v for v in template_vars if v.startswith("row.") or v.startswith("row[")
            ]
            for v in row_vars:
                if v.startswith("row."):
                    key = v[len("row.") :]
                    if key and key not in available_row_keys:
                        missing_vars.append(v)
                elif v.startswith("row['") and v.endswith("']"):
                    key = v[len("row['") : -len("']")]
                    if key and key not in available_row_keys:
                        missing_vars.append(v)

        # 检查未使用的变量（mapping中有，但模板中没有）
        unused_vars = [v for v in available_variables if v not in single_vars]

        is_valid = len(missing_vars) == 0

        if missing_vars:
            self.logger.warning(
                "模板变量校验：发现未定义的变量",
                missing_count=len(missing_vars),
                missing_vars=missing_vars[:10],  # 只显示前10个
            )

        return is_valid, missing_vars, unused_vars

    # -------------------- internal helpers --------------------
    def _cleanup_empty_table_rows(self, file_path: str) -> None:
        """打开生成的docx，删除所有完全空白的表格行。

        空白行定义：该行所有单元格的 .text 去除空白后均为空字符串。
        """
        doc = Document(file_path)
        removed = 0
        for tbl in doc.tables:
            # 收集需要删除的 row 索引（从下往上删更安全）
            to_delete = []
            for idx, row in enumerate(tbl.rows):
                if all((cell.text or "").strip() == "" for cell in row.cells):
                    to_delete.append(idx)
            for idx in reversed(to_delete):
                tr = tbl.rows[idx]._tr
                tbl._tbl.remove(tr)
                removed += 1
        # #15: 删除只有表头的空数据表格（CNV/Fusion）
        tables_removed = 0
        cnv_fusion_markers = [
            (["起始位置", "终止位置", "拷贝数"], "CNV"),
            (["基因1", "基因2", "断点"], "Fusion"),
        ]
        for tbl in list(doc.tables):
            if len(tbl.rows) <= 1:  # 只有表头，无数据行
                header_text = (
                    " ".join(c.text.strip() for c in tbl.rows[0].cells)
                    if tbl.rows
                    else ""
                )
                for markers, name in cnv_fusion_markers:
                    if all(m in header_text for m in markers):
                        tbl._tbl.getparent().remove(tbl._tbl)
                        tables_removed += 1
                        self.logger.debug(f"移除空{name}表格", table=name)
                        break
        if tables_removed:
            removed += tables_removed  # ensure save happens

        if removed or tables_removed:
            self.logger.debug(
                "移除空白表格行", removed_rows=removed, removed_tables=tables_removed
            )
            doc.save(file_path)

    def _cleanup_cover_artifacts(self, file_path: str) -> None:
        """删除封面模板里误留的纯数字调试段落。"""
        import re

        doc = Document(file_path)
        removed = 0
        for paragraph in list(doc.paragraphs[:20]):
            text = (paragraph.text or "").strip()
            if not re.fullmatch(r"3{6,}", text):
                continue
            paragraph._element.getparent().remove(paragraph._element)
            removed += 1

        if removed:
            doc.save(file_path)
            self.logger.debug("已清理封面数字残留", removed=removed)

    def _cleanup_trailing_blank_page(self, file_path: str) -> None:
        """删除最后正文后多余的分页符和空白段落。

        只在最后一个有效正文块之后没有任何可见内容时处理，避免误删正常分页。
        """
        import os
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        w_body = f"{{{ns_w}}}body"
        w_p = f"{{{ns_w}}}p"
        w_tbl = f"{{{ns_w}}}tbl"
        w_t = f"{{{ns_w}}}t"
        w_br = f"{{{ns_w}}}br"
        w_drawing = f"{{{ns_w}}}drawing"
        w_pict = f"{{{ns_w}}}pict"
        w_sectpr = f"{{{ns_w}}}sectPr"
        w_type = f"{{{ns_w}}}type"
        ignorable_tail_tags = {
            f"{{{ns_w}}}bookmarkStart",
            f"{{{ns_w}}}bookmarkEnd",
            f"{{{ns_w}}}proofErr",
            f"{{{ns_w}}}permStart",
            f"{{{ns_w}}}permEnd",
        }

        def text_of(elem) -> str:
            return "".join((node.text or "") for node in elem.iter(w_t)).strip()

        def has_visible_content(elem) -> bool:
            if text_of(elem):
                return True
            if any(True for _ in elem.iter(w_drawing)):
                return True
            if any(True for _ in elem.iter(w_pict)):
                return True
            return False

        def is_blank_paragraph(elem) -> bool:
            return elem.tag == w_p and not has_visible_content(elem)

        def is_ignorable_tail_element(elem) -> bool:
            return is_blank_paragraph(elem) or elem.tag in ignorable_tail_tags

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            document_info = zin.getinfo("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]

        root = ET.fromstring(document_xml)
        body = root.find(f".//{w_body}")
        if body is None:
            return

        children = list(body)
        content_end = len(children)
        if content_end and children[-1].tag == w_sectpr:
            content_end -= 1

        last_content_idx = None
        for idx in range(content_end - 1, -1, -1):
            child = children[idx]
            if child.tag in (w_p, w_tbl) and has_visible_content(child):
                last_content_idx = idx
                break
        if last_content_idx is None:
            return

        trailing = children[last_content_idx + 1 : content_end]
        if any(not is_ignorable_tail_element(elem) for elem in trailing):
            return

        changed = 0

        # 移除最后有效段落里位于文档末尾的分页符。
        last_content = children[last_content_idx]
        if last_content.tag == w_p:
            for br in list(last_content.iter(w_br)):
                if br.get(w_type) != "page":
                    continue
                parent = None
                for candidate in last_content.iter():
                    if br in list(candidate):
                        parent = candidate
                        break
                if parent is not None:
                    parent.remove(br)
                    changed += 1

        for elem in trailing:
            if is_blank_paragraph(elem):
                body.remove(elem)
                changed += 1

        if not changed:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug("已清理文档尾部空白页", changed=changed)

    def _remove_blank_page_breaks_before_headings(
        self, file_path: str, headings: tuple[str, ...] | None = None
    ) -> None:
        """Remove blank page-break paragraphs immediately before known headings.

        Some templates keep a blank paragraph containing only ``w:br type=page``
        before a section heading. When the previous table already ends exactly at
        a page boundary, Word/LibreOffice renders that paragraph as a visual
        blank page. This removes only contiguous blank paragraphs before exact
        heading text when at least one of those blanks carries a page break.
        """
        headings = headings or ("5. 参考文献",)
        target_headings = {str(item).strip() for item in headings if str(item).strip()}
        if not target_headings:
            return

        import os
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        for prefix, uri in {
            "w": ns_w,
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        }.items():
            ET.register_namespace(prefix, uri)

        w_body = f"{{{ns_w}}}body"
        w_p = f"{{{ns_w}}}p"
        w_ppr = f"{{{ns_w}}}pPr"
        w_keep_next = f"{{{ns_w}}}keepNext"
        w_t = f"{{{ns_w}}}t"
        w_br = f"{{{ns_w}}}br"
        w_type = f"{{{ns_w}}}type"
        w_last_rendered_page_break = f"{{{ns_w}}}lastRenderedPageBreak"
        w_drawing = f"{{{ns_w}}}drawing"
        w_pict = f"{{{ns_w}}}pict"
        ignorable_boundary_tags = {
            f"{{{ns_w}}}{name}"
            for name in (
                "bookmarkStart",
                "bookmarkEnd",
                "commentRangeStart",
                "commentRangeEnd",
                "customXmlInsRangeStart",
                "customXmlInsRangeEnd",
                "customXmlDelRangeStart",
                "customXmlDelRangeEnd",
                "customXmlMoveFromRangeStart",
                "customXmlMoveFromRangeEnd",
                "customXmlMoveToRangeStart",
                "customXmlMoveToRangeEnd",
                "moveFromRangeStart",
                "moveFromRangeEnd",
                "moveToRangeStart",
                "moveToRangeEnd",
                "permStart",
                "permEnd",
                "proofErr",
            )
        }

        def paragraph_text(elem) -> str:
            return "".join((node.text or "") for node in elem.iter(w_t)).strip()

        def has_page_break(elem) -> bool:
            return any(
                (br.get(w_type) or br.get("type")) == "page" for br in elem.iter(w_br)
            ) or any(elem.iter(w_last_rendered_page_break))

        def is_blank_paragraph(elem) -> bool:
            return (
                elem.tag == w_p
                and not paragraph_text(elem)
                and not any(elem.iter(w_drawing))
                and not any(elem.iter(w_pict))
                and not any(elem.iter(f"{{{ns_w}}}sectPr"))
                and not any(elem.iter(f"{{{ns_w}}}bookmarkStart"))
                and not any(elem.iter(f"{{{ns_w}}}bookmarkEnd"))
            )

        def ensure_keep_next(elem) -> bool:
            ppr = elem.find(w_ppr)
            if ppr is None:
                ppr = ET.Element(w_ppr)
                elem.insert(0, ppr)
            if ppr.find(w_keep_next) is not None:
                return False
            ppr.append(ET.Element(w_keep_next))
            return True

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            document_info = zin.getinfo("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]

        root = ET.fromstring(document_xml)
        body = root.find(w_body)
        if body is None:
            return

        children = list(body)
        to_remove = []
        changed = False

        for idx, elem in enumerate(children):
            if elem.tag != w_p or paragraph_text(elem) not in target_headings:
                continue
            changed = ensure_keep_next(elem) or changed
            cluster = []
            saw_page_break = False
            prev_idx = idx - 1
            while prev_idx >= 0:
                prev = children[prev_idx]
                # Word/LibreOffice may place bookmark or range-boundary nodes
                # between a template-owned blank break paragraph and its
                # heading. They have no rendered content and must not hide the
                # break from this narrow cleanup. Tables and other body content
                # still stop the scan, so section boundaries are not crossed.
                if prev.tag in ignorable_boundary_tags:
                    prev_idx -= 1
                    continue
                if not is_blank_paragraph(prev):
                    break
                cluster.append(prev)
                saw_page_break = saw_page_break or has_page_break(prev)
                prev_idx -= 1
            if saw_page_break:
                to_remove.extend(cluster)

        removed = 0
        seen = set()
        for paragraph in to_remove:
            marker = id(paragraph)
            if marker in seen:
                continue
            body.remove(paragraph)
            seen.add(marker)
            removed += 1

        changed = changed or bool(removed)
        if not changed:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug("已移除标题前空白分页段落", removed=removed)

    def _enforce_page_break_before_headings(
        self, file_path: str, headings: tuple[str, ...] | None = None
    ) -> None:
        """Apply an idempotent page-break-before property to exact headings.

        A paragraph property is used instead of a standalone page-break run:
        when a heading already lands at the top of a page it does not create an
        extra blank page, and LibreOffice/Word can safely refresh fields without
        moving the break into an empty paragraph.
        """
        target_headings = {
            str(item).strip() for item in (headings or ()) if str(item).strip()
        }
        if not target_headings:
            return

        doc = Document(file_path)
        changed = False
        from docx.oxml.ns import qn

        w_br = qn("w:br")
        w_type = qn("w:type")
        w_last_rendered_page_break = qn("w:lastRenderedPageBreak")
        paragraphs = doc.paragraphs

        def clear_rendered_breaks(paragraph) -> None:
            nonlocal changed
            for node in list(paragraph._p.iter()):
                if node.tag == w_br and node.get(w_type) == "page":
                    parent = node.getparent()
                    if parent is not None:
                        parent.remove(node)
                        changed = True
                elif node.tag == w_last_rendered_page_break:
                    parent = node.getparent()
                    if parent is not None:
                        parent.remove(node)
                        changed = True

        for paragraph_index, paragraph in enumerate(paragraphs):
            heading_text = (paragraph.text or "").strip()
            if heading_text not in target_headings:
                continue
            previous_nonempty = next(
                (
                    candidate
                    for candidate in reversed(paragraphs[:paragraph_index])
                    if (candidate.text or "").strip()
                ),
                None,
            )
            collapsed_reference_notice = bool(
                heading_text == "本次检测质控结果"
                and previous_nonempty is not None
                and (previous_nonempty.text or "")
                .strip()
                .startswith("本报告未生成患者级动态参考文献")
            )
            disabled_part3_notice = bool(
                heading_text == "3. 阅读说明"
                and previous_nonempty is not None
                and (previous_nonempty.text or "")
                .strip()
                .startswith("本项目肺癌专属知识当前未启用")
            )
            empty_caution = bool(
                heading_text == "3. 阅读说明"
                and previous_nonempty is not None
                and (previous_nonempty.text or "").strip() == "无。"
                and (before := previous_nonempty._p.getprevious()) is not None
                and before.tag == qn("w:p")
                and "".join(t.text or "" for t in before.iter(qn("w:t"))).strip()
                == "潜在负相关靶向/免疫药物解析"
            )
            if collapsed_reference_notice or disabled_part3_notice or empty_caution:
                # The regular report layout starts QC on a new page.  When a
                # historical case-specific reference list has been reduced to
                # one review notice, or Part 3 has been reduced to its explicit
                # disabled notice, that rule would create a nearly empty page.
                # Override only these explicit states and repeat the cleanup
                # after LibreOffice refreshes.
                clear_rendered_breaks(previous_nonempty)
                clear_rendered_breaks(paragraph)
                if previous_nonempty.paragraph_format.page_break_before is not False:
                    previous_nonempty.paragraph_format.page_break_before = False
                    changed = True
                if paragraph.paragraph_format.page_break_before is not False:
                    paragraph.paragraph_format.page_break_before = False
                    changed = True
                if paragraph.paragraph_format.keep_with_next is not True:
                    paragraph.paragraph_format.keep_with_next = True
                    changed = True
                if disabled_part3_notice:
                    previous_notice_index = paragraphs.index(previous_nonempty)
                    previous_heading = next(
                        (
                            candidate
                            for candidate in reversed(
                                paragraphs[:previous_notice_index]
                            )
                            if (candidate.text or "").strip()
                        ),
                        None,
                    )
                    if (
                        previous_heading is not None
                        and (previous_heading.text or "").strip()
                        == "第三部分：基因变异及相应靶向/免疫药物解析"
                        and previous_heading.paragraph_format.keep_with_next is not True
                    ):
                        previous_heading.paragraph_format.keep_with_next = True
                        changed = True
                continue
            # A few legacy templates put an explicit page-break run inside the
            # heading itself. Keeping that run together with pageBreakBefore
            # creates two independent pagination instructions and can yield a
            # blank page after a LibreOffice field refresh. The paragraph
            # property below is the single source of truth.
            clear_rendered_breaks(paragraph)
            if paragraph.paragraph_format.page_break_before is not True:
                paragraph.paragraph_format.page_break_before = True
                changed = True
            if paragraph.paragraph_format.keep_with_next is not True:
                paragraph.paragraph_format.keep_with_next = True
                changed = True
        if changed:
            doc.save(file_path)

    def _bold_drug_brand_brackets(self, file_path: str) -> None:
        """Bold only ``[brand]`` fragments in summaries and approved-drug rows."""
        import copy
        import re

        marker = "上表涉及的已上市的药物名称及对应的商品名称"
        bracket_re = re.compile(r"((?:\[[^\[\]\r\n]+\])|(?:［[^［］\r\n]+］))")
        doc = Document(file_path)
        changed = False

        def rewrite_paragraph(paragraph: Any) -> bool:
            full_text = paragraph.text or ""
            if not bracket_re.search(full_text):
                return False
            base_rpr = next(
                (
                    copy.deepcopy(run._r.rPr)
                    for run in paragraph.runs
                    if (run.text or "") and run._r.rPr is not None
                ),
                None,
            )
            for run in list(paragraph.runs):
                paragraph._p.remove(run._r)
            for segment in bracket_re.split(full_text):
                if not segment:
                    continue
                run = paragraph.add_run(segment)
                if base_rpr is not None:
                    existing = run._r.rPr
                    if existing is not None:
                        run._r.remove(existing)
                    run._r.insert(0, copy.deepcopy(base_rpr))
                run.font.bold = bool(bracket_re.fullmatch(segment))
            return True

        for paragraph in doc.paragraphs:
            full_text = paragraph.text or ""
            if marker not in full_text or not bracket_re.search(full_text):
                continue
            changed = rewrite_paragraph(paragraph) or changed

        # The report-group feedback points to the first column of the CRC 2.2
        # approved-drug table, not only to the prose summary below Part 2.1.
        # docxtpl may split ``[brand]`` across several runs, so operate on the
        # complete paragraph and rebuild only this tightly identified column.
        for table in doc.tables:
            if not table.rows or len(table.columns) != 3:
                continue
            if (table.rows[0].cells[0].text or "").strip() != "药物名称":
                continue
            for row in table.rows[1:]:
                for paragraph in row.cells[0].paragraphs:
                    changed = rewrite_paragraph(paragraph) or changed
        if changed:
            doc.save(file_path)

    def _remove_standalone_page_breaks_before_pathway_tables(
        self, file_path: str
    ) -> None:
        """Remove template-only page-break paragraphs before pathway tables.

        The reviewed CRC template contains a few empty paragraphs whose only
        content is ``w:br type=page`` immediately before a pathway table. When
        the previous pathway references have already spilled onto a new page,
        the redundant break leaves almost the entire page empty. Natural Word
        pagination is sufficient here; page breaks embedded in non-empty
        reference paragraphs and all section breaks are deliberately preserved.
        """
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        body = doc.element.body
        children = list(body)
        removed = 0
        compacted_spacers = 0
        compacted_reference_paragraphs = 0
        labels_kept = 0

        def element_text(element) -> str:
            return "".join(node.text or "" for node in element.iter(qn("w:t"))).strip()

        def is_pathway_table(element) -> bool:
            if element.tag != qn("w:tbl"):
                return False
            text = element_text(element)
            lowered = text.lower()
            return "通路名称" in text and (
                "signaling pathway" in lowered or "信号通路" in text
            )

        def is_standalone_page_break(element) -> bool:
            if element.tag != qn("w:p") or element_text(element):
                return False
            if any(element.iter(qn("w:drawing"))) or any(element.iter(qn("w:pict"))):
                return False
            if any(element.iter(qn("w:sectPr"))):
                return False
            if any(element.iter(qn("w:pageBreakBefore"))):
                return True
            if any(element.iter(qn("w:lastRenderedPageBreak"))):
                return True
            return any(
                (br.get(qn("w:type")) or br.get("type")) == "page"
                for br in element.iter(qn("w:br"))
            )

        def is_empty_pathway_spacer(element) -> bool:
            """Return true for an empty body paragraph safe to drop.

            Reviewed templates contain clusters of one or two empty paragraphs
            immediately before every pathway table.  When the preceding
            reference list is one line too long, those spacers push only the
            final citation onto an otherwise empty page.  Section properties,
            drawings and non-empty paragraphs remain protected.
            """
            if element.tag != qn("w:p") or element_text(element):
                return False
            if any(element.iter(qn("w:drawing"))) or any(element.iter(qn("w:pict"))):
                return False
            return not any(element.iter(qn("w:sectPr")))

        pathway_reference_block = False
        pathway_since_reference = False
        for idx, element in enumerate(children):
            if is_pathway_table(element):
                pathway_since_reference = True
                pathway_reference_block = False
            if element.tag == qn("w:p") and element_text(element) == "参考文献：":
                ppr = element.get_or_add_pPr()
                if ppr.find(qn("w:keepNext")) is None:
                    ppr.append(OxmlElement("w:keepNext"))
                    labels_kept += 1
                if pathway_since_reference:
                    pathway_reference_block = True
                    pathway_since_reference = False
            if pathway_reference_block and element.tag == qn("w:p"):
                text = element_text(element)
                if text:
                    ppr = element.get_or_add_pPr()
                    spacing = ppr.find(qn("w:spacing"))
                    if spacing is None:
                        spacing = OxmlElement("w:spacing")
                        ppr.append(spacing)
                    if spacing.get(qn("w:after")) != "0":
                        spacing.set(qn("w:after"), "0")
                        compacted_reference_paragraphs += 1
            if not is_pathway_table(element) or idx == 0:
                continue
            previous_idx = idx - 1
            while previous_idx >= 0:
                previous = children[previous_idx]
                if not is_empty_pathway_spacer(previous):
                    break
                parent = previous.getparent()
                if parent is not None:
                    if is_standalone_page_break(previous):
                        removed += 1
                    else:
                        compacted_spacers += 1
                    parent.remove(previous)
                previous_idx -= 1

        if (
            removed
            or compacted_spacers
            or compacted_reference_paragraphs
            or labels_kept
        ):
            doc.save(file_path)
            self.logger.debug(
                "已规范通路参考文献与分页",
                removed=removed,
                compacted_spacers=compacted_spacers,
                compacted_reference_paragraphs=compacted_reference_paragraphs,
                labels_kept=labels_kept,
            )

    def _normalize_front_matter_spacing(
        self,
        file_path: str,
        *,
        guide_spacer_count: int = 30,
        insert_page_break: bool = True,
    ) -> None:
        """Restore the reviewed report-guide offset in front matter.

        The reviewed CRC golden source starts ``报告导读`` in the lower half of
        its page: a page-break paragraph is followed by a fixed spacer block.
        Earlier cleanup collapsed that block to a single page break, which made
        the guide render near the top of the page. Keep the page separation and
        recreate the reviewed spacer block after other blank-paragraph cleanup
        has run.
        """
        import os
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        for prefix, uri in {
            "w": ns_w,
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
            "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
            "v": "urn:schemas-microsoft-com:vml",
            "o": "urn:schemas-microsoft-com:office:office",
            "w10": "urn:schemas-microsoft-com:office:word",
            "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
            "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
        }.items():
            ET.register_namespace(prefix, uri)
        w_p = f"{{{ns_w}}}p"
        w_ppr = f"{{{ns_w}}}pPr"
        w_r = f"{{{ns_w}}}r"
        w_t = f"{{{ns_w}}}t"
        w_br = f"{{{ns_w}}}br"
        w_tabs = f"{{{ns_w}}}tabs"
        w_tab = f"{{{ns_w}}}tab"
        w_spacing = f"{{{ns_w}}}spacing"
        w_rpr = f"{{{ns_w}}}rPr"
        w_sz = f"{{{ns_w}}}sz"
        w_sz_cs = f"{{{ns_w}}}szCs"
        w_drawing = f"{{{ns_w}}}drawing"
        w_type = f"{{{ns_w}}}type"
        w_val = f"{{{ns_w}}}val"
        w_pos = f"{{{ns_w}}}pos"
        w_after = f"{{{ns_w}}}after"
        w_line = f"{{{ns_w}}}line"
        w_line_rule = f"{{{ns_w}}}lineRule"

        guide_spacer_count = max(0, int(guide_spacer_count))

        def para_text(elem) -> str:
            return "".join((node.text or "") for node in elem.iter(w_t)).strip()

        def has_drawing(elem) -> bool:
            return any(True for _ in elem.iter(w_drawing))

        def has_page_break(elem) -> bool:
            return any(node.attrib.get(w_type) == "page" for node in elem.iter(w_br))

        def is_blank_paragraph(elem) -> bool:
            return elem.tag == w_p and not para_text(elem) and not has_drawing(elem)

        def make_page_break_paragraph() -> ET.Element:
            paragraph = ET.Element(w_p)
            run = ET.SubElement(paragraph, w_r)
            br = ET.SubElement(run, w_br)
            br.set(w_type, "page")
            return paragraph

        def make_guide_spacer_paragraph() -> ET.Element:
            paragraph = ET.Element(w_p)
            ppr = ET.SubElement(paragraph, w_ppr)
            tabs = ET.SubElement(ppr, w_tabs)
            tab = ET.SubElement(tabs, w_tab)
            tab.set(w_val, "left")
            tab.set(w_pos, "2312")
            spacing = ET.SubElement(ppr, w_spacing)
            spacing.set(w_after, "0")
            spacing.set(w_line, "240")
            spacing.set(w_line_rule, "atLeast")
            rpr = ET.SubElement(ppr, w_rpr)
            sz = ET.SubElement(rpr, w_sz)
            sz.set(w_val, "20")
            sz_cs = ET.SubElement(rpr, w_sz_cs)
            sz_cs.set(w_val, "20")
            return paragraph

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]
            document_info = zin.getinfo("word/document.xml")

        root = ET.fromstring(document_xml)
        changed = False
        removed = 0

        for parent in root.iter():
            children = list(parent)
            if not children:
                continue

            for idx, child in enumerate(children):
                if child.tag != w_p or para_text(child) != "报告导读":
                    continue

                prev_idx = idx - 1
                blank_cluster: list[ET.Element] = []
                while prev_idx >= 0 and is_blank_paragraph(children[prev_idx]):
                    prev = children[prev_idx]
                    blank_cluster.append(prev)
                    prev_idx -= 1

                for blank in blank_cluster:
                    parent.remove(blank)
                    removed += 1

                insert_at = list(parent).index(child)
                if insert_page_break:
                    parent.insert(insert_at, make_page_break_paragraph())
                    insert_at += 1
                for _ in range(guide_spacer_count):
                    parent.insert(insert_at, make_guide_spacer_paragraph())
                    insert_at += 1
                changed = True
                if not any(has_page_break(blank) for blank in blank_cluster):
                    self.logger.debug("报告导读前缺少分页符，已补齐")
                break

        if not changed:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug(
            "已恢复报告导读前金标留白",
            removed=removed,
            inserted_spacers=guide_spacer_count,
            inserted_page_break=insert_page_break,
        )

    def _remove_page_breaks_after_text_prefixes(
        self,
        file_path: str,
        text_prefixes: tuple[str, ...],
    ) -> None:
        """Remove configured explicit page breaks at/after matching paragraphs.

        This is a narrow layout control for reviewed templates whose source
        paragraph ends in ``w:br type=page`` or is followed by a standalone
        page-break paragraph.  It does not alter section breaks, paragraph
        page-break-before settings, or unrelated template content.
        """
        import os
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        prefixes = tuple(str(value).strip() for value in text_prefixes if str(value).strip())
        if not prefixes:
            return

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        for prefix, uri in {
            "w": ns_w,
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
            "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
            "v": "urn:schemas-microsoft-com:vml",
            "o": "urn:schemas-microsoft-com:office:office",
            "w10": "urn:schemas-microsoft-com:office:word",
            "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
            "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
        }.items():
            ET.register_namespace(prefix, uri)
        w_p = f"{{{ns_w}}}p"
        w_t = f"{{{ns_w}}}t"
        w_r = f"{{{ns_w}}}r"
        w_br = f"{{{ns_w}}}br"
        w_type = f"{{{ns_w}}}type"

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]
            document_info = zin.getinfo("word/document.xml")

        root = ET.fromstring(document_xml)
        parent_by_child = {
            child: parent for parent in root.iter() for child in list(parent)
        }
        removed = 0

        def remove_explicit_page_breaks(paragraph) -> int:
            count = 0
            for run in paragraph.iter(w_r):
                for br in list(run.findall(w_br)):
                    if br.attrib.get(w_type) == "page":
                        run.remove(br)
                        count += 1
            return count

        for paragraph in list(root.iter(w_p)):
            text = "".join((node.text or "") for node in paragraph.iter(w_t)).strip()
            if not any(text.startswith(prefix) for prefix in prefixes):
                continue
            removed += remove_explicit_page_breaks(paragraph)

            parent = parent_by_child.get(paragraph)
            if parent is None:
                continue
            siblings = list(parent)
            paragraph_index = siblings.index(paragraph)
            for sibling in siblings[paragraph_index + 1 :]:
                if sibling.tag != w_p:
                    break
                sibling_text = "".join(
                    (node.text or "") for node in sibling.iter(w_t)
                ).strip()
                if sibling_text:
                    break
                removed += remove_explicit_page_breaks(sibling)

        if not removed:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug(
            "已移除配置段落及其后空段的显式分页符",
            removed=removed,
            prefixes=len(prefixes),
        )

    def _cleanup_section_spacing(
        self,
        file_path: str,
        section_titles: tuple[str, ...] | None = None,
    ) -> None:
        """删除章节标题前的空白段落。

        仅删除与章节标题同一父节点、且紧邻标题前的完全空白段落，
        避免误伤正常留白。
        """
        import copy
        import os
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        w_p = f"{{{ns_w}}}p"
        w_t = f"{{{ns_w}}}t"
        w_drawing = f"{{{ns_w}}}drawing"
        w_ppr = f"{{{ns_w}}}pPr"
        w_sectpr = f"{{{ns_w}}}sectPr"

        section_titles = section_titles or (
            "报告导读",
            "致您的一封信",
            "第一部分：基本信息",
            "第二部分：检测结果",
            "第三部分：基因变异及相应靶向/免疫药物解析",
            "第四部分：附录",
        )

        def para_text(elem) -> str:
            return "".join((node.text or "") for node in elem.iter(w_t)).strip()

        def is_blank_paragraph(elem) -> bool:
            if para_text(elem):
                return False
            if any(True for _ in elem.iter(w_drawing)):
                return False
            return True

        def is_section_heading(elem) -> bool:
            text = para_text(elem)
            if not text or len(text) > 120:
                return False
            return any(title in text for title in section_titles)

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]

        root = ET.fromstring(document_xml)
        removed = 0

        for parent in root.iter():
            children = list(parent)
            if not children:
                continue

            to_remove = []
            for idx, child in enumerate(children):
                if child.tag != w_p or not is_section_heading(child):
                    continue
                prev_idx = idx - 1
                blank_cluster = []
                while prev_idx >= 0:
                    prev = children[prev_idx]
                    if prev.tag != w_p or not is_blank_paragraph(prev):
                        break
                    blank_cluster.append(prev)
                    prev_idx -= 1
                if not blank_cluster:
                    continue

                sectpr = None
                for blank in blank_cluster:
                    ppr = blank.find(w_ppr)
                    if ppr is None:
                        continue
                    current_sectpr = ppr.find(w_sectpr)
                    if current_sectpr is not None:
                        sectpr = copy.deepcopy(current_sectpr)
                        break

                if (
                    sectpr is not None
                    and prev_idx >= 0
                    and children[prev_idx].tag == w_p
                ):
                    target_p = children[prev_idx]
                    target_ppr = target_p.find(w_ppr)
                    if target_ppr is None:
                        target_ppr = ET.Element(w_ppr)
                        target_p.insert(0, target_ppr)
                    existing_sectpr = target_ppr.find(w_sectpr)
                    if existing_sectpr is not None:
                        target_ppr.remove(existing_sectpr)
                    target_ppr.append(sectpr)

                to_remove.extend(blank_cluster)

            seen = set()
            for elem in to_remove:
                marker = id(elem)
                if marker in seen:
                    continue
                parent.remove(elem)
                seen.add(marker)
                removed += 1

        if removed == 0:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                with ZipFile(file_path, "r") as zin:
                    document_info = zin.getinfo("word/document.xml")
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug("清理章节前空白段落", removed=removed)

    @classmethod
    def _part3_gene_analysis_presentation(
        cls,
        section: dict,
        context: dict | None,
    ) -> tuple[str, str]:
        """Resolve the panel-owned Part-3 analysis label and paragraph layout.

        Knowledge governance keeps stable domain text separate from the
        replaceable variant narrative.  A panel may nevertheless request that
        the first rendered paragraph reads as one continuous statement.  Do
        that only at presentation time so variant overlays still cannot replace
        the fixed gene-level field.
        """

        analysis = str(section.get("mutation_analysis") or "").strip()
        style = cls._panel_style_config(context, "part3_gene_analysis")
        default_label = str(style.get("default_label") or "基因变异解析：")
        fixed_domain = str(section.get("fixed_domain_text") or "").strip()
        if not fixed_domain:
            return default_label, analysis

        fixed_label = str(style.get("fixed_domain_label") or default_label)
        if cls._truthy(style.get("prefer_narrative_domain")):
            # Reviewed narratives (e.g. the lung final report) already carry a
            # curated Chinese protein/domain sentence. Prepending the generic
            # fixed-domain field would describe the same protein twice.
            narrative_only = str(section.get("mutation_narrative") or "").strip()
            if not narrative_only:
                narrative_only = analysis
                if narrative_only.startswith(fixed_domain):
                    narrative_only = narrative_only[len(fixed_domain) :].lstrip()
            import re

            if re.search(r"编码的蛋白.{0,20}全长", narrative_only):
                return default_label, narrative_only
        if not cls._truthy(style.get("merge_fixed_domain_with_first_narrative")):
            return fixed_label, analysis

        narrative = str(section.get("mutation_narrative") or "").strip()
        if not narrative:
            # Backward-compatible contexts may expose only the composed field.
            # Strip the canonical leading field by exact prefix, never by a
            # broad regex that could remove reviewed prose from the middle.
            narrative = analysis
            if narrative == fixed_domain:
                narrative = ""
            elif narrative.startswith(fixed_domain):
                narrative = narrative[len(fixed_domain) :].lstrip()
        elif narrative == fixed_domain:
            narrative = ""
        elif narrative.startswith(fixed_domain):
            narrative = narrative[len(fixed_domain) :].lstrip()

        fixed_lines = [
            line.strip() for line in fixed_domain.splitlines() if line.strip()
        ]
        fixed_paragraph = "".join(
            line if line.endswith(("。", "！", "？", ".", "!", "?")) else f"{line}。"
            for line in fixed_lines
        )
        narrative_paragraphs = [
            line.strip() for line in narrative.splitlines() if line.strip()
        ]
        if not narrative_paragraphs:
            return fixed_label, fixed_paragraph

        first_paragraph = f"{fixed_paragraph}{narrative_paragraphs[0]}"
        return fixed_label, "\n".join([first_paragraph, *narrative_paragraphs[1:]])

    def _render_part3_formatted(self, file_path: str, context: dict) -> None:
        """Replace ``__PART3_MARKER__`` with data-driven Part 3 sections.

        对齐参考终版格式：
        - 变异标题：bold=True, size=12pt, color=FF0000(有药物)/0000FF(无药物), 前缀"u "
        - 变异说明：size=10.5pt
        - 基因简介：size=10.5pt
        - 药物标题：bold=True, color=FF0000
        """
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        content_cfg = self._report_content_config(context)

        # 找到占位标记段落
        marker = "__PART3_MARKER__"
        marker_indices, all_marker_occurrences = inspect_structural_marker(doc, marker)
        required_markers = set(context.get("required_structural_markers") or [])
        if all_marker_occurrences > 1:
            raise ValueError(
                "DOCX contains multiple __PART3_MARKER__ occurrences; expected exactly one"
            )
        if not marker_indices:
            if marker in required_markers or all_marker_occurrences:
                raise ValueError(
                    "DOCX must contain __PART3_MARKER__ as one standalone body paragraph"
                )
            return  # 无占位标记，跳过
        placeholder_para = doc.paragraphs[marker_indices[0]]

        def element_text(element) -> str:
            return "".join(node.text or "" for node in element.iter(qn("w:t")))

        def has_following_paragraph(prefix: str) -> bool:
            current = placeholder_para._element.getnext()
            while current is not None:
                if current.tag == qn("w:p") and element_text(
                    current
                ).strip().startswith(prefix):
                    return True
                current = current.getnext()
            return False

        amino_table_element = None
        previous = placeholder_para._element.getprevious()
        if (
            previous is not None
            and previous.tag == qn("w:tbl")
            and "氨基酸缩写" in element_text(previous)
        ):
            amino_table_element = previous
            amino_table_element.getparent().remove(amino_table_element)

        # 获取数据
        sections = context.get("gene_knowledge_sections", [])
        benefit_sections = context.get("drug_benefit_sections", [])
        caution_sections = context.get("drug_caution_sections", [])
        research_sections = context.get("drug_research_sections", [])
        references = context.get("gene_references", [])
        total_count = context.get("total_variants_count", 0)
        targeted_or_immune_count = context.get(
            "targeted_or_immune_related_count",
            context.get("drug_related_count", 0),
        )
        has_static_reading_section = has_following_paragraph("3. 阅读说明")
        # Use the same semantic boundary as rebuild_references. Some drafts
        # have an unnumbered final bibliography. Adding the entire per-gene
        # list here would leave a second, unfiltered list in the narrative.
        ref_idx, _ = find_reference_section_bounds(doc.paragraphs)
        has_static_reference_section = ref_idx is not None and ref_idx > marker_indices[0]

        # 辅助函数：在指定元素后插入新段落
        def add_para_after(
            prev_element,
            text,
            bold=False,
            size=10.5,
            color=None,
            prefix="",
            page_break_before=False,
            underline=False,
            font_name="微软雅黑",
            prefix_font_name=None,
            justify=False,
            spacing_before=None,
            spacing_after=None,
            first_line_twips=None,
            first_line_chars=None,
            left_twips=None,
            hanging_twips=None,
            num_id=None,
            ilvl=0,
            keep_next=False,
            keep_lines=False,
        ):
            new_p = OxmlElement("w:p")

            ppr = None

            def ensure_ppr():
                nonlocal ppr
                if ppr is None:
                    ppr = OxmlElement("w:pPr")
                    new_p.append(ppr)
                return ppr

            if page_break_before:
                ppr = ensure_ppr()
                page_break = OxmlElement("w:pageBreakBefore")
                ppr.append(page_break)
            if keep_next:
                ppr = ensure_ppr()
                ppr.append(OxmlElement("w:keepNext"))
            if keep_lines:
                ppr = ensure_ppr()
                ppr.append(OxmlElement("w:keepLines"))
            if num_id is not None:
                ppr = ensure_ppr()
                num_pr = OxmlElement("w:numPr")
                ilvl_elem = OxmlElement("w:ilvl")
                ilvl_elem.set(qn("w:val"), str(ilvl))
                num_id_elem = OxmlElement("w:numId")
                num_id_elem.set(qn("w:val"), str(num_id))
                num_pr.append(ilvl_elem)
                num_pr.append(num_id_elem)
                ppr.append(num_pr)
            if spacing_before is not None or spacing_after is not None:
                ppr = ensure_ppr()
                spacing = OxmlElement("w:spacing")
                if spacing_before is not None:
                    spacing.set(qn("w:before"), str(spacing_before))
                if spacing_after is not None:
                    spacing.set(qn("w:after"), str(spacing_after))
                ppr.append(spacing)
            if any(
                value is not None
                for value in (
                    first_line_twips,
                    first_line_chars,
                    left_twips,
                    hanging_twips,
                )
            ):
                ppr = ensure_ppr()
                ind = OxmlElement("w:ind")
                if left_twips is not None:
                    ind.set(qn("w:left"), str(left_twips))
                if hanging_twips is not None:
                    ind.set(qn("w:hanging"), str(hanging_twips))
                if first_line_twips is not None:
                    ind.set(qn("w:firstLine"), str(first_line_twips))
                if first_line_chars is not None:
                    ind.set(qn("w:firstLineChars"), str(first_line_chars))
                ppr.append(ind)
            if justify:
                ppr = ensure_ppr()
                jc = OxmlElement("w:jc")
                jc.set(qn("w:val"), "both")
                ppr.append(jc)
            if prefix:
                # 前缀 run
                pr = OxmlElement("w:r")
                prPr = OxmlElement("w:rPr")
                if prefix_font_name:
                    r_fonts = OxmlElement("w:rFonts")
                    r_fonts.set(qn("w:ascii"), prefix_font_name)
                    r_fonts.set(qn("w:hAnsi"), prefix_font_name)
                    r_fonts.set(qn("w:eastAsia"), prefix_font_name)
                    r_fonts.set(qn("w:cs"), prefix_font_name)
                    prPr.append(r_fonts)
                if size:
                    psz = OxmlElement("w:sz")
                    psz.set(qn("w:val"), str(int(size * 2)))
                    prPr.append(psz)
                    pszCs = OxmlElement("w:szCs")
                    pszCs.set(qn("w:val"), str(int(size * 2)))
                    prPr.append(pszCs)
                if len(prPr):
                    pr.append(prPr)
                pt_elem = OxmlElement("w:t")
                pt_elem.text = prefix
                pt_elem.set(qn("xml:space"), "preserve")
                pr.append(pt_elem)
                new_p.append(pr)

            new_r = OxmlElement("w:r")
            # 格式
            rPr = OxmlElement("w:rPr")
            if font_name:
                r_fonts = OxmlElement("w:rFonts")
                r_fonts.set(qn("w:ascii"), font_name)
                r_fonts.set(qn("w:hAnsi"), font_name)
                r_fonts.set(qn("w:eastAsia"), font_name)
                r_fonts.set(qn("w:cs"), font_name)
                rPr.append(r_fonts)
            if bold:
                b_elem = OxmlElement("w:b")
                rPr.append(b_elem)
            if underline:
                u_elem = OxmlElement("w:u")
                u_elem.set(qn("w:val"), "single")
                rPr.append(u_elem)
            if size:
                sz = OxmlElement("w:sz")
                sz.set(qn("w:val"), str(int(size * 2)))  # half-points
                rPr.append(sz)
                szCs = OxmlElement("w:szCs")
                szCs.set(qn("w:val"), str(int(size * 2)))
                rPr.append(szCs)
            if color:
                c_elem = OxmlElement("w:color")
                c_elem.set(qn("w:val"), color)
                rPr.append(c_elem)
            # 生产报告不加背景色（#5 fix: 去掉浅蓝阴影）

            new_r.append(rPr)
            new_t = OxmlElement("w:t")
            new_t.text = text
            new_t.set(qn("xml:space"), "preserve")
            new_r.append(new_t)
            new_p.append(new_r)

            prev_element.addnext(new_p)
            return new_p

        def add_text_block(prev_element, text, **options):
            current_element = prev_element
            lines = [line.strip() for line in str(text or "").splitlines()]
            lines = [line for line in lines if line]
            for line in lines:
                current_element = add_para_after(current_element, line, **options)
            return current_element

        # 从占位标记位置开始，链式插入
        current = placeholder_para._element

        disabled_notice = str(context.get("part3_disabled_notice") or "").strip()
        if disabled_notice:
            current = add_para_after(
                current,
                disabled_notice,
                size=10.5,
                color="C65911",
                justify=True,
                spacing_before=200,
                spacing_after=200,
            )
            if amino_table_element is not None:
                current.addnext(amino_table_element)
            placeholder_para._element.getparent().remove(placeholder_para._element)
            doc.save(file_path)
            self.logger.info(
                "Part 3 医学知识按 Panel 门禁关闭",
                status=context.get("part3_knowledge_status", "disabled"),
            )
            return

        body_options = {
            "size": 10.5,
            "justify": True,
            "first_line_twips": 420,
            "first_line_chars": 200,
            "spacing_after": 200,
            # A dynamic Part-3 paragraph is one semantic unit.  Keeping its
            # lines together prevents a single trailing line from being
            # stranded before the next forced section break.  Word/LibreOffice
            # may still split a paragraph that is taller than a full page.
            "keep_lines": True,
        }
        label_options = {
            "bold": True,
            "size": 10.5,
            "spacing_after": 0,
        }

        # 总述
        current = add_para_after(
            current,
            f"在本次检测范围内，检出体细胞变异：{total_count}个，"
            f"其中与靶向/免疫药物相关的变异：{targeted_or_immune_count}个。"
            "（下面红色标注的为有对应靶向/免疫药物的基因变异。）",
            size=10.5,
            justify=True,
            spacing_after=0,
            num_id=10,
        )

        # === 基因变异解读 ===
        heading_style = self._panel_style_config(context, "part3_variant_heading")
        for section in sections:
            header = section.get("header", "")
            has_drug = section.get("has_drug", False)
            header_color = "FF0000" if has_drug else "0000FF"

            # New draft families use a Unicode marker. Keep the reviewed legacy
            # font-encoded marker unless a panel explicitly opts in.
            current = add_para_after(
                current,
                header,
                bold=True,
                size=12,
                color=header_color,
                prefix=str(heading_style.get("prefix", "u ")),
                prefix_font_name=str(heading_style.get("prefix_font_name", "Wingdings")),
                underline=True,
                justify=True,
                spacing_before=200,
                spacing_after=200,
                keep_next=True,
            )

            # 基因简介（紧跟标题，无多余空行）
            intro = section.get("intro", "")
            if intro:
                current = add_para_after(current, "基因简介：", **label_options)
                current = add_text_block(current, intro, **body_options)

            # 基因变异说明
            desc = section.get("mutation_desc", "")
            if desc:
                current = add_para_after(current, "基因变异说明：", **label_options)
                current = add_text_block(current, desc, **body_options)

            # Panel-owned structure/domain presentation.  CRC panels render
            # the governed fixed-domain field and the first variant narrative
            # as one paragraph; panels without that style token keep the
            # historical "基因变异解析" behavior.
            analysis_label, analysis = self._part3_gene_analysis_presentation(
                section,
                context,
            )
            if analysis:
                current = add_para_after(current, analysis_label, **label_options)
                current = add_text_block(current, analysis, **body_options)

        # === 靶向药物解析 ===
        if benefit_sections or caution_sections or research_sections:
            current = add_para_after(current, "")
            current = add_para_after(
                current,
                "靶向药物/免疫用药提示解析",
                bold=True,
                size=12,
                justify=True,
                spacing_after=0,
                num_id=9,
            )

        # 获益药物
        if benefit_sections:
            current = add_para_after(
                current,
                "潜在获益靶向/免疫药物解析",
                bold=True,
                size=12,
                spacing_before=200,
                keep_next=True,
                num_id=9,
                ilvl=1,
            )

            prev_header = None
            for ds in benefit_sections:
                gene = ds.get("gene", "")
                variant = ds.get("variant", "")
                drug_name = ds.get("drug_name", "")
                clinical = ds.get("clinical", "")
                header = ds.get("header")
                if header is None:
                    header = f"{gene}：{variant}突变相应靶向药物"

                # 同一位点（相同抬头）只输出一次抬头，后续 drug section 直接接药物
                # 列表与关联分析，避免重复抬头。
                if header and header != prev_header:
                    current = add_para_after(
                        current,
                        header,
                        bold=True,
                        size=12,
                        color="FF0000",
                        justify=True,
                        spacing_before=200,
                        left_twips=420,
                        hanging_twips=420,
                        num_id=11,
                        keep_next=True,
                    )
                prev_header = header
                if drug_name:
                    current = add_text_block(
                        current,
                        drug_name,
                        bold=True,
                        size=12,
                        color="0000FF",
                        underline=True,
                        justify=True,
                        spacing_before=200,
                        spacing_after=200,
                        left_twips=420,
                        hanging_twips=420,
                        num_id=12,
                        keep_next=True,
                    )
                relation = ds.get("relation", "")
                if relation:
                    current = add_para_after(
                        current,
                        "基因变异与药物关联分析：",
                        **label_options,
                        justify=True,
                    )
                    current = add_text_block(current, relation, **body_options)
                if clinical:
                    current = add_para_after(
                        current, "药物疗效临床解析：", **label_options, justify=True
                    )
                    current = add_text_block(current, clinical, **body_options)

        # 负相关药物
        part3_drug_style = self._panel_style_config(context, "part3_drug_sections")
        if not caution_sections and benefit_sections and self._truthy(
            part3_drug_style.get("show_empty_caution_section")
        ):
            # The reviewed lung final keeps the subsection with an explicit
            # "无。" so readers can tell "none found" from "not evaluated".
            current = add_para_after(
                current,
                "潜在负相关靶向/免疫药物解析",
                bold=True,
                size=12,
                spacing_before=200,
                keep_next=True,
                num_id=9,
                ilvl=1,
            )
            current = add_para_after(current, "无。", **body_options)
        if caution_sections:
            current = add_para_after(
                current,
                "潜在负相关靶向/免疫药物解析",
                bold=True,
                size=12,
                spacing_before=200,
                keep_next=True,
                num_id=9,
                ilvl=1,
            )

            prev_header = None
            for ds in caution_sections:
                gene = ds.get("gene", "")
                variant = ds.get("variant", "")
                drug_name = ds.get("drug_name", "")
                clinical = ds.get("clinical", "")
                header = ds.get("header")
                if header is None:
                    header = f"{gene}：{variant}突变相应负相关靶向药物"

                # 同一位点（相同抬头）只输出一次抬头。
                if header and header != prev_header:
                    current = add_para_after(
                        current,
                        header,
                        bold=True,
                        size=12,
                        color="FF0000",
                        justify=True,
                        spacing_before=200,
                        left_twips=420,
                        hanging_twips=420,
                        num_id=11,
                        keep_next=True,
                    )
                prev_header = header
                if drug_name:
                    current = add_text_block(
                        current,
                        drug_name,
                        bold=True,
                        size=12,
                        color="0000FF",
                        underline=True,
                        justify=True,
                        spacing_before=200,
                        spacing_after=200,
                        left_twips=420,
                        hanging_twips=420,
                        num_id=12,
                        keep_next=True,
                    )
                relation = ds.get("relation", "")
                if relation:
                    current = add_para_after(
                        current,
                        "基因变异与药物关联分析：",
                        **label_options,
                        justify=True,
                    )
                    current = add_text_block(current, relation, **body_options)
                if clinical:
                    current = add_para_after(
                        current, "药物疗效临床解析：", **label_options, justify=True
                    )
                    current = add_text_block(current, clinical, **body_options)

        # 研究性方案与临床试验入组线索单独展示，不混入“潜在获益”或
        # “负相关”方向。该分区用于保留报告组需要的药物解析可见性，
        # 同时避免把机制研究/试验资格误写成疗效结论。
        if research_sections:
            current = add_para_after(
                current,
                "临床试验/研究性方案解析",
                bold=True,
                size=12,
                spacing_before=200,
                keep_next=True,
                num_id=9,
                ilvl=1,
            )

            prev_header = None
            for ds in research_sections:
                gene = ds.get("gene", "")
                variant = ds.get("variant", "")
                drug_name = ds.get("drug_name", "")
                clinical = ds.get("clinical", "")
                header = ds.get("header")
                if header is None:
                    header = f"{gene}：{variant}突变相应临床试验/研究性方案"

                if header and header != prev_header:
                    current = add_para_after(
                        current,
                        header,
                        bold=True,
                        size=12,
                        color="C65911",
                        justify=True,
                        spacing_before=200,
                        left_twips=420,
                        hanging_twips=420,
                        num_id=11,
                        keep_next=True,
                    )
                prev_header = header
                if drug_name:
                    current = add_text_block(
                        current,
                        drug_name,
                        bold=True,
                        size=12,
                        color="0000FF",
                        underline=True,
                        justify=True,
                        spacing_before=200,
                        spacing_after=200,
                        left_twips=420,
                        hanging_twips=420,
                        num_id=12,
                        keep_next=True,
                    )
                relation = ds.get("relation", "")
                if relation:
                    current = add_para_after(
                        current,
                        "基因变异与研究方案关联：",
                        **label_options,
                        justify=True,
                    )
                    current = add_text_block(current, relation, **body_options)
                if clinical:
                    current = add_para_after(
                        current,
                        "临床试验/研究证据：",
                        **label_options,
                        justify=True,
                    )
                    current = add_text_block(current, clinical, **body_options)

        # === 参考文献 ===
        # The CRC golden template keeps the reviewed appendix-level reference
        # section. Only inline references when a marker-only template has no
        # static final reference section after Part 3.
        if references and not has_static_reference_section:
            current = add_para_after(
                current,
                "参考文献",
                bold=True,
                size=12,
            )
            current = add_para_after(current, "")
            for ref in references:
                current = add_para_after(current, ref, size=9)

        if not has_static_reading_section:
            reading_blocks = self._paragraph_specs(
                content_cfg.get("part3_reading_blocks")
            )
            for text, options in reading_blocks:
                para_options = {"size": 10.5}
                para_options.update(options)
                current = add_para_after(current, text, **para_options)

        if amino_table_element is not None:
            current.addnext(amino_table_element)
            current = amino_table_element

        # 删除占位标记段落
        placeholder_para._element.getparent().remove(placeholder_para._element)

        doc.save(file_path)
        self.logger.info(
            "Part 3 格式化渲染完成",
            sections=len(sections),
            benefit=len(benefit_sections),
            caution=len(caution_sections),
            research=len(research_sections),
            references=len(references),
        )

    def _normalize_legal_notice_style(self, file_path: str, context: dict) -> None:
        """Bind the fixed legal notice to an explicit East Asian font.

        Word templates can carry only ``ascii``/``hAnsi`` font attributes on
        Chinese runs.  LibreOffice then selects a platform-dependent fallback
        and may render the legal notice as square glyphs.  Match the notice by
        configured semantic text (never by page number) and write all three
        font attributes so the final DOCX is renderer-independent.
        """
        from docx.oxml.ns import qn

        content_cfg = self._report_content_config(context)
        style_cfg = content_cfg.get("legal_notice_style")
        if not isinstance(style_cfg, dict):
            return

        marker = str(style_cfg.get("marker") or "").strip()
        font_name = str(style_cfg.get("font_name") or "").strip()
        consultation_line = str(context.get("consultation_line") or "").strip()
        if not marker or not font_name:
            return

        doc = Document(file_path)
        font_attrs = tuple(qn(f"w:{name}") for name in ("ascii", "hAnsi", "eastAsia"))
        changed_runs = 0
        matched_paragraphs = 0
        for paragraph in doc.paragraphs:
            text = (paragraph.text or "").strip()
            is_notice = marker in text
            is_consultation = bool(consultation_line) and text == consultation_line
            if not (is_notice or is_consultation):
                continue
            matched_paragraphs += 1
            for run in paragraph.runs:
                r_pr = run._element.get_or_add_rPr()
                r_fonts = r_pr.rFonts
                if r_fonts is not None and all(
                    r_fonts.get(attr) == font_name for attr in font_attrs
                ):
                    continue
                self._set_run_font_name(run, font_name)
                changed_runs += 1

        if changed_runs:
            doc.save(file_path)
            self.logger.debug(
                "已规范法律声明页中文字体",
                font=font_name,
                paragraphs=matched_paragraphs,
                runs=changed_runs,
            )

    def _normalize_reference_section_style(self, file_path: str, context: dict) -> None:
        """Apply configured run and paragraph style to reference entries.

        The reviewed CRC template stores reference entries in the ``Normal``
        style, whose effective font can vary between Word and LibreOffice.
        Direct run formatting is therefore used for the bounded reference list
        only.  Paragraph spacing is also made explicit so a template's inherited
        1.3-line spacing cannot strand the final references on a sparse page.
        Heading and following QC/method/company sections are untouched.
        """
        import re

        from docx.oxml.ns import qn
        from docx.shared import Pt
        from docx.text.run import Run

        content_cfg = self._report_content_config(context)
        style_cfg = content_cfg.get("reference_style")
        if not isinstance(style_cfg, dict):
            return

        font_name = str(style_cfg.get("font_name") or "").strip()
        east_asia_font_name = str(
            style_cfg.get("east_asia_font_name") or font_name
        ).strip()
        font_size_raw = style_cfg.get("font_size_pt")
        if not font_name or font_size_raw is None:
            return
        font_size_pt = self._float_config(font_size_raw, 10.5)
        if font_size_pt <= 0:
            return
        line_spacing = self._float_config(style_cfg.get("line_spacing"), 1.0)
        space_before_pt = self._float_config(style_cfg.get("space_before_pt"), 0.0)
        space_after_pt = self._float_config(style_cfg.get("space_after_pt"), 0.0)
        keep_with_next = self._bool_config(style_cfg.get("keep_with_next"), False)
        keep_together = self._bool_config(style_cfg.get("keep_together"), False)
        widow_control = self._bool_config(style_cfg.get("widow_control"), False)
        page_break_before = self._bool_config(style_cfg.get("page_break_before"), False)

        doc = Document(file_path)
        start, end = find_reference_section_bounds(doc.paragraphs)
        if start is None:
            return

        changed_runs = 0
        changed_paragraphs = 0
        for paragraph in doc.paragraphs[start + 1 : end]:
            if not (paragraph.text or "").strip():
                continue
            fmt = paragraph.paragraph_format
            paragraph_changed = False

            if fmt.line_spacing != line_spacing:
                fmt.line_spacing = line_spacing
                paragraph_changed = True
            for attr, target_pt in (
                ("space_before", space_before_pt),
                ("space_after", space_after_pt),
            ):
                current = getattr(fmt, attr)
                if current is None or abs(current.pt - target_pt) >= 0.01:
                    setattr(fmt, attr, Pt(target_pt))
                    paragraph_changed = True
            for attr, target in (
                ("keep_with_next", keep_with_next),
                ("keep_together", keep_together),
                ("widow_control", widow_control),
                ("page_break_before", page_break_before),
            ):
                if getattr(fmt, attr) != target:
                    setattr(fmt, attr, target)
                    paragraph_changed = True
            if paragraph_changed:
                changed_paragraphs += 1

            for run_element in paragraph._p.iter(qn("w:r")):
                run = Run(run_element, paragraph)
                r_pr = run._element.get_or_add_rPr()
                r_fonts = r_pr.rFonts
                target_east_asia = (
                    east_asia_font_name
                    if re.search(r"[\u3400-\u9fff]", run.text or "")
                    else font_name
                )
                font_matches = (
                    r_fonts is not None
                    and r_fonts.get(qn("w:ascii")) == font_name
                    and r_fonts.get(qn("w:hAnsi")) == font_name
                    and r_fonts.get(qn("w:eastAsia")) == target_east_asia
                )
                current_size = run.font.size
                size_matches = (
                    current_size is not None
                    and abs(current_size.pt - font_size_pt) < 0.01
                )
                if font_matches and size_matches:
                    continue
                self._set_run_font_name(run, font_name)
                run._element.get_or_add_rPr().get_or_add_rFonts().set(
                    qn("w:eastAsia"), target_east_asia
                )
                run.font.size = Pt(font_size_pt)
                changed_runs += 1

        if changed_runs or changed_paragraphs:
            doc.save(file_path)
            self.logger.debug(
                "已规范参考文献正文样式",
                font=font_name,
                size_pt=font_size_pt,
                runs=changed_runs,
                paragraphs=changed_paragraphs,
            )

    def _normalize_back_cover_artwork(self, file_path: str, context: dict) -> None:
        """Set the marked back-cover artwork to an idempotent horizontal position.

        Full-page back-cover artwork is a floating drawing rather than a normal
        paragraph.  Paragraph indentation therefore cannot move it.  The
        template-owned drawing is selected by its stable ``wp:docPr``
        description and assigned an absolute target offset, avoiding both
        patient-specific logic and cumulative movement on repeated processing.
        """
        from docx.oxml.ns import qn

        content_cfg = self._report_content_config(context)
        cover_cfg = content_cfg.get("back_cover_artwork")
        if not isinstance(cover_cfg, dict):
            return

        description_marker = str(cover_cfg.get("description_marker") or "").strip()
        horizontal_alignment = (
            str(cover_cfg.get("horizontal_alignment") or "").strip().lower()
        )
        offset_raw = cover_cfg.get("horizontal_offset_cm")
        if not description_marker or (
            horizontal_alignment != "page_left" and offset_raw is None
        ):
            return
        relative_from = str(cover_cfg.get("horizontal_relative_from") or "").strip()

        wp_anchor = qn("wp:anchor")
        wp_doc_pr = qn("wp:docPr")
        wp_position_h = qn("wp:positionH")
        wp_pos_offset = qn("wp:posOffset")

        doc = Document(file_path)
        if horizontal_alignment == "page_left":
            if not doc.sections:
                return
            inset_cm = self._float_config(cover_cfg.get("page_left_inset_cm"), 0.0)
            # The final-page drawing is positioned relative to the text column.
            # Negating the final section's left margin aligns its nearly-A4-width
            # image to the physical page edge without encoding a template-specific
            # magic coordinate.
            target_offset = -int(doc.sections[-1].left_margin.emu) + int(
                round(inset_cm * 360000)
            )
            offset_cm = target_offset / 360000
        else:
            offset_cm = self._float_config(offset_raw, 0.0)
            target_offset = int(round(offset_cm * 360000))
        matched = 0
        changed = 0
        for anchor in doc.element.body.iter(wp_anchor):
            doc_pr = anchor.find(wp_doc_pr)
            if (
                doc_pr is None
                or (doc_pr.get("descr") or "").strip() != description_marker
            ):
                continue
            position_h = anchor.find(wp_position_h)
            pos_offset = (
                position_h.find(wp_pos_offset) if position_h is not None else None
            )
            if position_h is None or pos_offset is None:
                continue
            matched += 1
            if relative_from and position_h.get("relativeFrom") != relative_from:
                position_h.set("relativeFrom", relative_from)
                changed += 1
            if (pos_offset.text or "").strip() != str(target_offset):
                pos_offset.text = str(target_offset)
                changed += 1

        if changed:
            doc.save(file_path)
            self.logger.debug(
                "已规范报告末页整页图位置",
                marker=description_marker,
                horizontal_offset_cm=offset_cm,
                matched=matched,
            )
        elif not matched:
            self.logger.debug("未找到报告末页整页图标记", marker=description_marker)

    def _rebuild_reference_section(self, file_path: str, context: dict) -> None:
        """按正文实际引用重建末尾"5. 参考文献"列表。

        金标模板的参考文献区是 reviewed 源报告写死的静态文本，不随病人变，
        导致本次报告正文引用的 PMID/NCT（如 BRCA1 的 24579064）在参考文献里
        缺失。此处扫描参考文献区之前的全文（含 Part3 动态解析与诊疗知识/信号
        通路等静态附录章节）收集所有被引标识，用 ``reference_lookup`` 映射查到
        全文后按 PMID 升序重排，替换静态列表，保证"引必有据"。
        """
        import copy as _copy
        import re

        from docx.oxml.ns import qn
        from docx.text.paragraph import Paragraph

        lookup = context.get("reference_lookup") or {}
        pmid_map = dict(lookup.get("pmid") or {})
        trial_map = dict(lookup.get("trial") or {})
        other_refs = list(lookup.get("other") or [])

        doc = Document(file_path)
        paragraphs = doc.paragraphs

        ref_idx, ref_end_idx = find_reference_section_bounds(paragraphs)
        if ref_idx is None:
            body_text = "\n".join(paragraph.text or "" for paragraph in paragraphs)
            if re.search(
                r"\[[^\]]*(?:\d{5,9}|(?:NCT|CTR|ChiCTR)\d+)[^\]]*\]",
                body_text,
                re.I,
            ):
                raise ValueError(
                    "Cited PMID/trial identifiers exist but the main reference heading is missing"
                )
            return

        # 把原静态参考文献也解析进映射（KB 优先、静态补缺），使静态附录章节
        # （诊疗知识/信号通路等）引用的 PMID 仍能保留全文，不退化为无标题兜底。
        existing = [
            p for p in paragraphs[ref_idx + 1 : ref_end_idx] if (p.text or "").strip()
        ]

        def set_para_text(paragraph, text: str) -> None:
            for run in list(paragraph.runs):
                run._r.getparent().remove(run._r)
            paragraph.add_run(text)

        def remove_page_breaks(paragraph) -> None:
            paragraph.paragraph_format.page_break_before = False
            for node in list(paragraph._p.iter()):
                if node.tag == qn("w:br") and node.get(qn("w:type")) == "page":
                    parent = node.getparent()
                    if parent is not None:
                        parent.remove(node)
                elif node.tag == qn("w:lastRenderedPageBreak"):
                    parent = node.getparent()
                    if parent is not None:
                        parent.remove(node)

        for paragraph in existing:
            entry = (paragraph.text or "").strip()
            m_static = re.match(r"PMID[:\s]*0*(\d+)", entry, re.I)
            if m_static:
                pmid_map.setdefault(str(int(m_static.group(1))), entry)
                continue
            m_trial = re.match(r"((?:NCT|CTR|ChiCTR)\d+)", entry, re.I)
            if m_trial:
                trial_map.setdefault(m_trial.group(1).upper(), entry)

        cited_pmids: list[str] = []
        cited_trials: list[str] = []
        cited_other: list[str] = []
        seen: set[str] = set()
        display = context.get("reference_section_display") or {}
        citation_texts = [p.text or "" for p in paragraphs[:ref_idx]]
        if display.get("include_trial_tables"):
            from reportgen.core.processors.lung_final import citation_texts_in_order

            citation_texts = citation_texts_in_order(doc, paragraphs[ref_idx])
        for ptext_full in citation_texts:
            # 跳过"阅读说明"里讲解引用格式的示例（如"如编号[17401425]…"）
            if "如编号" in ptext_full:
                continue
            for group in re.findall(r"\[([^\]]+)\]", ptext_full):
                # 仅按逗号/分号切分；不切空白，避免把"2014 AACR Abstract 915"
                # 这类会议摘要引用拆成 2014/915 被误判为 PMID。
                for token in re.split(r"[，,;；、]+", group):
                    token = token.strip()
                    if not token:
                        continue
                    # PMID 取 5-9 位纯数字（排除 4 位年份等碎片）
                    if re.fullmatch(r"0*\d{5,9}", token):
                        key = str(int(token))
                        if key not in seen:
                            seen.add(key)
                            cited_pmids.append(key)
                    elif re.fullmatch(r"(?:NCT|CTR|ChiCTR)\d+", token, re.I):
                        key = token.upper()
                        if key not in seen:
                            seen.add(key)
                            cited_trials.append(key)
            # 会议摘要等无规则标识：按前缀匹配 other_refs
            ptext = ptext_full
            for ref in other_refs:
                head = ref[:18]
                if head and head in ptext and ref not in cited_other:
                    cited_other.append(ref)

        # 默认按编号排序；模板可声明按正文首次引用顺序排、统一 PMID 前缀（肺癌 588 终稿）。
        appearance = display.get("order") == "appearance"
        pmid_prefix = str(display.get("pmid_prefix") or "")
        refs: list[str] = []
        for key in cited_pmids if appearance else sorted(cited_pmids, key=int):
            ref = pmid_map.get(key) or f"PMID:{key}"
            if pmid_prefix:
                ref = re.sub(r"^PMID\s*[:：]?\s*", pmid_prefix, ref, flags=re.I)
            refs.append(ref)
        for key in cited_trials if appearance else sorted(cited_trials):
            # The new registry display belongs to the final lung layout.
            # Other templates retain their reviewed reference format.
            site = "https://chinadrugtrials.org.cn." if appearance and key.startswith("CTR") else (
                "https://clinicaltrials.gov."
            )
            refs.append(trial_map.get(key) or f"{key} {site}")
        refs.extend(cited_other)
        if not refs:
            # A historical golden report's static reference list is commonly
            # case-specific even when identifiers have been scrubbed.  Keeping
            # it after Part 3 is disabled leaks the seed case's evidence trail
            # into unrelated patients.  Preserve the reviewed section layout,
            # but replace the stale list with one explicit review notice.
            if not existing and ref_end_idx < len(paragraphs):
                # A semantic module boundary may follow the reference heading
                # immediately. Do not consume that heading as a reusable old
                # citation, or leave an empty references section in the report.
                from docx.oxml import OxmlElement

                node = OxmlElement("w:p")
                paragraphs[ref_idx]._p.addnext(node)
                existing = [Paragraph(node, paragraphs[ref_idx]._parent)]
            if existing:
                set_para_text(
                    existing[0],
                    "本报告未生成患者级动态参考文献；历史病例固定参考文献已移除，"
                    "待报告组根据最终启用的解释内容复核。",
                )
                remove_page_breaks(existing[0])
                for paragraph in existing[1:]:
                    paragraph._p.getparent().remove(paragraph._p)
                if ref_end_idx < len(paragraphs):
                    following = paragraphs[ref_end_idx]
                    if (following.text or "").strip() in {
                        "本次检测质控结果", "高通量测序检测方法说明",
                    }:
                        # Once the historical case-specific reference list has
                        # collapsed to one notice, let QC or methods use the rest of
                        # that page instead of leaving a nearly empty page.
                        remove_page_breaks(following)
                doc.save(file_path)
                self._normalize_reference_section_style(file_path, context)
                self.logger.info("已移除未被正文引用的历史固定参考文献")
            return

        if not existing:
            raise ValueError(
                "Cited identifiers exist but the main reference section has no reusable entries"
            )

        reuse = min(len(refs), len(existing))
        for i in range(reuse):
            set_para_text(existing[i], refs[i])

        # 引用多于静态条目 → 克隆首条样式补足
        anchor_el = existing[reuse - 1]._p if reuse else existing[0]._p
        for i in range(reuse, len(refs)):
            new_el = _copy.deepcopy(existing[0]._p)
            anchor_el.addnext(new_el)
            anchor_el = new_el
            set_para_text(Paragraph(new_el, existing[0]._parent), refs[i])

        # 引用少于静态条目 → 删除多余静态条目
        for paragraph in existing[len(refs) :]:
            paragraph._p.getparent().remove(paragraph._p)

        doc.save(file_path)

        final_doc = Document(file_path)
        final_start, final_end = find_reference_section_bounds(final_doc.paragraphs)
        if final_start is None:
            raise ValueError("Main reference heading disappeared after rebuilding")
        final_text = "\n".join(
            paragraph.text or ""
            for paragraph in final_doc.paragraphs[final_start + 1 : final_end]
        ).upper()
        missing_ids = [
            identifier
            for identifier in [*cited_pmids, *cited_trials]
            if identifier.upper() not in final_text
        ]
        if missing_ids:
            raise ValueError(
                "Reference rebuild left cited identifiers unresolved: "
                + ", ".join(missing_ids)
            )
        self._normalize_reference_section_style(file_path, context)
        self.logger.info("参考文献按引用重建完成", references=len(refs))

    def _render_signature_placeholder(self, file_path: str, context: dict) -> None:
        """处理签名占位符。

        当前优先保证最终报告不出现原始 `__SIG_IMG__` 文本；
        若提供了有效签名图片，则在占位处插入图片。
        """
        from pathlib import Path

        from docx.oxml import OxmlElement
        from docx.shared import Mm
        from docx.text.run import Run

        doc = Document(file_path)
        signature_path = str(context.get("signature_image_path") or "").strip()
        signature_exists = bool(signature_path) and Path(signature_path).exists()
        updated = False

        for paragraph in doc.paragraphs:
            for run in paragraph.runs:
                if "__SIG_IMG__" not in run.text:
                    continue

                before, after = run.text.split("__SIG_IMG__", 1)
                run.text = before

                if signature_exists:
                    new_r = OxmlElement("w:r")
                    run._r.addnext(new_r)
                    picture_run = Run(new_r, paragraph)
                    picture_run.add_picture(signature_path, width=Mm(22))
                    anchor_run = new_r
                else:
                    anchor_run = run._r

                if after:
                    tail_r = OxmlElement("w:r")
                    anchor_run.addnext(tail_r)
                    tail_run = Run(tail_r, paragraph)
                    tail_run.text = after

                updated = True

        if updated:
            doc.save(file_path)
            self.logger.debug(
                "签名占位处理完成",
                image_inserted=signature_exists,
            )

    def _replace_signature_anchor_images(self, file_path: str, context: dict) -> None:
        """Replace detector/reviewer signature images from context paths.

        Reviewed templates keep the handwritten signatures as positioned
        drawings before the "检测者/审核者/报告日期" line. Keep those anchors and
        dimensions, but redirect their image relationship to per-report uploads
        when supplied by the operator.
        """
        import os
        import shutil
        import tempfile
        from io import BytesIO
        from zipfile import ZIP_DEFLATED, ZipFile

        try:
            from lxml import etree
        except Exception as exc:
            self.logger.debug("缺少 lxml，跳过签名图片替换", error=str(exc))
            return

        ns = {
            "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
            "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
            "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
        }

        role_paths = {
            "detector": str(
                context.get("detector_signature_image_path")
                or context.get("issuer_signature_image_path")
                or ""
            ).strip(),
            "reviewer": str(context.get("reviewer_signature_image_path") or "").strip(),
        }
        role_paths = {
            role: path
            for role, path in role_paths.items()
            if path and Path(path).exists()
        }

        def paragraph_text(paragraph) -> str:
            return "".join(paragraph.xpath(".//w:t/text()", namespaces=ns))

        def drawing_offset(drawing, fallback: int) -> tuple[int, int]:
            offsets = drawing.xpath(
                ".//wp:positionH/wp:posOffset/text()", namespaces=ns
            )
            try:
                return int(offsets[0]), fallback
            except Exception:
                return fallback, fallback

        def prepare_image(path: str) -> tuple[bytes, str, str]:
            src = Path(path)
            suffix = src.suffix.lower()
            if suffix == ".png":
                return src.read_bytes(), "png", "image/png"
            if suffix in {".jpg", ".jpeg"}:
                return src.read_bytes(), "jpg", "image/jpeg"
            try:
                from PIL import Image

                with Image.open(src) as image:
                    output = BytesIO()
                    image.convert("RGBA").save(output, format="PNG")
                return output.getvalue(), "png", "image/png"
            except Exception as exc:
                raise ValueError(f"签名图片格式不支持或无法转换: {src}") from exc

        def next_relationship_id(root) -> str:
            used = {
                rel.get("Id", "")
                for rel in root.xpath("./rel:Relationship", namespaces=ns)
            }
            max_num = 0
            for rid in used:
                if rid.startswith("rId") and rid[3:].isdigit():
                    max_num = max(max_num, int(rid[3:]))
            candidate = max_num + 1
            while f"rId{candidate}" in used:
                candidate += 1
            return f"rId{candidate}"

        def ensure_content_type(root, extension: str, content_type: str) -> None:
            existing = {
                elem.get("Extension")
                for elem in root.xpath("./ct:Default", namespaces=ns)
            }
            if extension in existing:
                return
            elem = etree.SubElement(
                root,
                f"{{{ns['ct']}}}Default",
                Extension=extension,
                ContentType=content_type,
            )
            root.append(elem)

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            rels_xml = zin.read("word/_rels/document.xml.rels")
            content_types_xml = zin.read("[Content_Types].xml")
            document_info = zin.getinfo("word/document.xml")
            rels_info = zin.getinfo("word/_rels/document.xml.rels")
            content_types_info = zin.getinfo("[Content_Types].xml")
            entries = [(info, zin.read(info.filename)) for info in zin.infolist()]

        document_root = etree.fromstring(document_xml)
        rels_root = etree.fromstring(rels_xml)
        content_types_root = etree.fromstring(content_types_xml)

        paragraphs = document_root.xpath(".//w:body/w:p", namespaces=ns)
        label_index = next(
            (
                idx
                for idx, paragraph in enumerate(paragraphs)
                if "检测者" in paragraph_text(paragraph)
                and "审核者" in paragraph_text(paragraph)
            ),
            None,
        )
        if label_index is None:
            return

        candidates = paragraphs[max(0, label_index - 2) : label_index + 1]
        drawings: list[Any] = []
        for paragraph in candidates:
            drawings.extend(
                paragraph.xpath(".//wp:anchor | .//wp:inline", namespaces=ns)
            )
        drawing_blips = []
        for order, drawing in enumerate(drawings):
            blip = drawing.xpath(".//a:blip[@r:embed]", namespaces=ns)
            if blip:
                drawing_blips.append((drawing_offset(drawing, order), drawing, blip[0]))
        drawing_blips.sort(key=lambda item: item[0])
        if len(drawing_blips) < 2:
            return

        rels_by_target = {
            rel.get("Target"): rel
            for rel in rels_root.xpath("./rel:Relationship", namespaces=ns)
        }
        replacements: dict[str, bytes] = {}
        changed = False

        def remove_drawing(drawing) -> None:
            drawing_container = drawing.getparent()
            run = (
                drawing_container.getparent() if drawing_container is not None else None
            )
            if run is not None and run.tag.endswith("}r"):
                parent = run.getparent()
                if parent is not None:
                    parent.remove(run)
                    return
            if drawing_container is not None:
                parent = drawing_container.getparent()
                if parent is not None:
                    parent.remove(drawing_container)
                    return
            parent = drawing.getparent()
            if parent is not None:
                parent.remove(drawing)

        for role, (_, drawing, blip) in zip(
            ("detector", "reviewer"), drawing_blips[:2]
        ):
            image_path = role_paths.get(role)
            if not image_path:
                remove_drawing(drawing)
                changed = True
                continue
            image_bytes, extension, content_type = prepare_image(image_path)
            target = f"media/reportgen_signature_{role}.{extension}"
            rel = rels_by_target.get(target)
            if rel is None:
                rid = next_relationship_id(rels_root)
                rel = etree.SubElement(
                    rels_root,
                    f"{{{ns['rel']}}}Relationship",
                    Id=rid,
                    Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                    Target=target,
                )
                rels_by_target[target] = rel
            else:
                rid = rel.get("Id")
            blip.set(f"{{{ns['r']}}}embed", rid)
            replacements[f"word/{target}"] = image_bytes
            ensure_content_type(content_types_root, extension, content_type)
            changed = True

        if not changed:
            return

        patched = {
            "word/document.xml": etree.tostring(
                document_root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone="yes",
            ),
            "word/_rels/document.xml.rels": etree.tostring(
                rels_root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone="yes",
            ),
            "[Content_Types].xml": etree.tostring(
                content_types_root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone="yes",
            ),
        }
        patched.update(replacements)

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        written = set()
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                for info, data in entries:
                    if info.filename == "word/document.xml":
                        zout.writestr(document_info, patched[info.filename])
                    elif info.filename == "word/_rels/document.xml.rels":
                        zout.writestr(rels_info, patched[info.filename])
                    elif info.filename == "[Content_Types].xml":
                        zout.writestr(content_types_info, patched[info.filename])
                    elif info.filename in patched:
                        zout.writestr(info, patched[info.filename])
                    else:
                        zout.writestr(info, data)
                    written.add(info.filename)
                for name, data in patched.items():
                    if name not in written:
                        zout.writestr(name, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug(
            "已替换动态签名图片",
            detector=bool(role_paths.get("detector")),
            reviewer=bool(role_paths.get("reviewer")),
        )

    def _render_inline_signatures(self, file_path: str, context: dict) -> None:
        """Render detector/reviewer signatures as INLINE images on the label line.

        Replaces the legacy floating-anchor signatures (which drift above the
        baseline and render at inconsistent sizes across Word/WPS/LibreOffice)
        with inline pictures placed immediately after the "检测者："/"审核者："
        labels, at a uniform height so both sit cleanly on the same line. Must
        run at the very end, after the LibreOffice field refreshes.
        """
        import copy as _copy
        import re
        from pathlib import Path

        from docx.oxml.ns import qn
        from docx.shared import Cm

        detector = str(
            context.get("detector_signature_image_path")
            or context.get("issuer_signature_image_path")
            or ""
        ).strip()
        reviewer = str(context.get("reviewer_signature_image_path") or "").strip()
        detector = detector if detector and Path(detector).exists() else ""
        reviewer = reviewer if reviewer and Path(reviewer).exists() else ""

        doc = Document(file_path)
        label_idx = None
        for idx, paragraph in enumerate(doc.paragraphs):
            text = paragraph.text or ""
            if "检测者" in text and "审核者" in text:
                label_idx = idx
                break
        if label_idx is None:
            return
        label_para = doc.paragraphs[label_idx]

        def strip_drawing_runs(paragraph) -> None:
            for run in list(paragraph.runs):
                if run._r.findall(".//" + qn("w:drawing")) or run._r.findall(
                    ".//" + qn("w:pict")
                ):
                    run._r.getparent().remove(run._r)

        # Drop the legacy floating signature anchors that live on the blank line
        # directly above the label (and any stray drawings on the label line).
        if label_idx > 0:
            strip_drawing_runs(doc.paragraphs[label_idx - 1])
        strip_drawing_runs(label_para)

        # Capture label font from the first text run before clearing.
        template_rpr = None
        for run in label_para.runs:
            if (run.text or "").strip():
                rpr = run._r.find(qn("w:rPr"))
                if rpr is not None:
                    template_rpr = _copy.deepcopy(rpr)
                break

        for run in list(label_para.runs):
            run._r.getparent().remove(run._r)

        def add_text(text: str) -> None:
            run = label_para.add_run(text)
            if template_rpr is not None:
                run._r.insert(0, _copy.deepcopy(template_rpr))

        def add_image(path: str) -> None:
            if not path:
                return
            try:
                label_para.add_run().add_picture(path, height=Cm(0.7))
            except Exception as exc:  # pragma: no cover - defensive
                self.logger.warning("内联签名图插入失败", path=path, error=str(exc))

        add_text("检测者：")
        add_image(detector)
        add_text("        审核者：")
        add_image(reviewer)
        report_date = str(
            context.get("report_date_dot") or context.get("report_date") or ""
        ).strip()
        report_date = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", r"\1.\2.\3", report_date)
        add_text(f"        报告日期：{report_date}")

        doc.save(file_path)

    def _normalize_signature_layout(self, file_path: str, context: dict) -> None:
        """Stabilize the detector/reviewer signature block.

        The legacy template stores two handwritten signature images as floating
        anchors in the blank paragraph immediately before the text line:
        "检测者：...审核者：...报告日期：...". Different renderers position those
        anchors slightly differently, so they can overlap the report date. Keep
        detector, reviewer and report date in one non-splitting paragraph; the
        final inline-signature pass replaces the legacy anchors.
        """
        import os
        import re
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        ns_wp = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        for prefix, uri in {
            "w": ns_w,
            "wp": ns_wp,
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "wp14": "http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing",
        }.items():
            ET.register_namespace(prefix, uri)

        w_body = f"{{{ns_w}}}body"
        w_p = f"{{{ns_w}}}p"
        w_ppr = f"{{{ns_w}}}pPr"
        w_jc = f"{{{ns_w}}}jc"
        w_keep_next = f"{{{ns_w}}}keepNext"
        w_r = f"{{{ns_w}}}r"
        w_t = f"{{{ns_w}}}t"
        wp_anchor = f"{{{ns_wp}}}anchor"
        wp_position_h = f"{{{ns_wp}}}positionH"
        wp_position_v = f"{{{ns_wp}}}positionV"
        wp_pos_offset = f"{{{ns_wp}}}posOffset"

        def para_text(elem) -> str:
            return "".join((node.text or "") for node in elem.iter(w_t))

        def append_run(paragraph, text: str) -> None:
            run = ET.SubElement(paragraph, w_r)
            t = ET.SubElement(run, w_t)
            t.text = text
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")

        def replace_para_text(paragraph, text: str) -> None:
            ppr = paragraph.find(w_ppr)
            for child in list(paragraph):
                if child is not ppr:
                    paragraph.remove(child)
            append_run(paragraph, text)

        def keep_with_next(paragraph: ET.Element) -> None:
            ppr = paragraph.find(w_ppr)
            if ppr is None:
                ppr = ET.Element(w_ppr)
                paragraph.insert(0, ppr)
            if ppr.find(w_keep_next) is None:
                ET.SubElement(ppr, w_keep_next)

        def make_date_para(text: str) -> ET.Element:
            paragraph = ET.Element(w_p)
            ppr = ET.SubElement(paragraph, w_ppr)
            jc = ET.SubElement(ppr, w_jc)
            jc.set(f"{{{ns_w}}}val", "right")
            append_run(paragraph, text)
            return paragraph

        def set_anchor_offset(
            anchor, x: int | None = None, y: int | None = None
        ) -> None:
            position_h = anchor.find(wp_position_h)
            if position_h is not None and x is not None:
                pos = position_h.find(wp_pos_offset)
                if pos is not None:
                    pos.text = str(x)
            position_v = anchor.find(wp_position_v)
            if position_v is not None and y is not None:
                pos = position_v.find(wp_pos_offset)
                if pos is not None:
                    pos.text = str(y)

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            document_info = zin.getinfo("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]

        root = ET.fromstring(document_xml)
        body = root.find(w_body)
        if body is None:
            return

        children = list(body)
        changed = False

        for idx, elem in enumerate(children):
            if elem.tag != w_p:
                continue
            text = para_text(elem)
            if "检测者" not in text or "审核者" not in text or "报告日期" not in text:
                continue
            if "__SIG_IMG__" in text:
                text = text.replace("__SIG_IMG__", "")

            date_match = re.search(r"报告日期[:：]\s*([0-9.\-/年月日]+)", text)
            report_date = date_match.group(1).strip() if date_match else ""
            if not report_date:
                report_date = str(context.get("report_date") or "").strip()
            report_date = re.sub(
                r"\b(\d{4})-(\d{2})-(\d{2})\b", r"\1.\2.\3", report_date
            )

            date_text = f"报告日期：{report_date}" if report_date else "报告日期："
            replace_para_text(
                elem,
                f"检测者：        审核者：        {date_text}",
            )
            ppr = elem.find(w_ppr)
            if ppr is None:
                ppr = ET.Element(w_ppr)
                elem.insert(0, ppr)
            keep_lines = f"{{{ns_w}}}keepLines"
            if ppr.find(keep_lines) is None:
                ET.SubElement(ppr, keep_lines)
            changed = True

            # Treat the complete “检测结果说明” block and its signature line as
            # one semantic unit.  Without keepNext, Word/LibreOffice can leave
            # the four disclaimer paragraphs on the preceding page and push
            # only the signatures to a low-content page.  Binding the existing
            # paragraphs lets the renderer move the whole block naturally; it
            # does not hard-code a page number or a case-specific page break.
            explanation_start = None
            for lookback in range(idx - 1, max(-1, idx - 13), -1):
                candidate = children[lookback]
                if candidate.tag != w_p:
                    break
                normalized = re.sub(r"\s+", "", para_text(candidate))
                if re.fullmatch(r"(?:[45][.\uff0e、])?检测结果说明", normalized):
                    explanation_start = lookback
                    break
            if explanation_start is not None:
                for block_elem in children[explanation_start:idx]:
                    if block_elem.tag != w_p:
                        break
                    keep_with_next(block_elem)
                changed = True

            # Keep the two legacy floating signatures on the label line, but
            # away from the report date. Values are relative to the text column.
            if idx > 0:
                previous = children[idx - 1]
                anchors = sorted(
                    list(previous.iter(wp_anchor)),
                    key=lambda a: int(
                        (
                            a.find(wp_position_h).find(wp_pos_offset).text
                            if a.find(wp_position_h) is not None
                            and a.find(wp_position_h).find(wp_pos_offset) is not None
                            else "0"
                        )
                    ),
                )
                for anchor, x in zip(anchors[:2], (628650, 2200000)):
                    set_anchor_offset(anchor, x=x, y=120000)
                    anchor.set("allowOverlap", "0")
                    changed = True

            next_elem = children[idx + 1] if idx + 1 < len(children) else None
            if (
                next_elem is not None
                and next_elem.tag == w_p
                and para_text(next_elem).startswith("报告日期：")
            ):
                body.remove(next_elem)
            changed = True
            break

        if not changed:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug("已稳定签名区布局")

    def _fit_tables_to_page_width(
        self,
        file_path: str,
        context: dict | None = None,
    ) -> None:
        """Keep tables inside the text area and widen the reviewed 2.1 table.

        The legacy behavior only shrank over-wide tables.  The report-group
        feedback also requires the nine-column variant-detail table to use the
        available text width when a template copy carries a narrower grid.
        Expansion is deliberately limited to that table's structural headers
        and is controlled by the panel style contract; unrelated tables retain
        their authored widths.
        """
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        content_widths = []
        for section in doc.sections:
            try:
                content_widths.append(
                    int(
                        section.page_width.twips
                        - section.left_margin.twips
                        - section.right_margin.twips
                    )
                )
            except Exception:
                continue

        if not content_widths:
            return

        max_width = max(2000, min(content_widths))
        namespaces = {
            "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        }
        detail_style = self._panel_style_config(context, "variant_detail_table")
        expand_detail = self._bool_config(
            detail_style.get("fit_to_content_width"),
            False,
        )
        minimum_ratio = self._float_config(
            detail_style.get("minimum_content_width_ratio"),
            0.98,
        )
        minimum_ratio = min(1.0, max(0.1, minimum_ratio))
        scaled = 0

        def is_variant_detail_table(table) -> bool:
            if len(table.columns) != 9 or len(table.rows) < 2:
                return False
            row0 = " ".join(cell.text.replace("\n", "") for cell in table.rows[0].cells)
            row1 = " ".join(cell.text.replace("\n", "") for cell in table.rows[1].cells)
            return (
                "基因名称" in row0
                and "基因突变信息" in row0
                and "靶向药物信息" in row0
                and "转录本号" in row1
                and "潜在获益靶向药物" in row1
            )

        for table in doc.tables:
            tbl = table._tbl
            tbl_pr = tbl.find(qn("w:tblPr"))
            if tbl_pr is None:
                continue

            tbl_w = tbl_pr.find(qn("w:tblW"))
            grid = tbl.find(qn("w:tblGrid"))
            grid_cols = [] if grid is None else grid.findall(qn("w:gridCol"))
            grid_width = sum(int(col.get(qn("w:w")) or 0) for col in grid_cols)
            table_width = 0
            if tbl_w is not None and tbl_w.get(qn("w:type")) in (None, "dxa"):
                table_width = int(tbl_w.get(qn("w:w")) or 0)
            current_width = max(grid_width, table_width)

            if current_width <= 0:
                continue

            is_detail = is_variant_detail_table(table)
            should_shrink = current_width > max_width
            should_expand = (
                expand_detail
                and is_detail
                and current_width < int(max_width * minimum_ratio)
            )
            if not should_shrink and not should_expand:
                continue

            ratio = max_width / current_width

            if tbl_w is None:
                tbl_w = OxmlElement("w:tblW")
                tbl_pr.insert(0, tbl_w)
            tbl_w.set(qn("w:type"), "dxa")
            tbl_w.set(qn("w:w"), str(max_width))

            if should_expand:
                layout = tbl_pr.find(qn("w:tblLayout"))
                if layout is None:
                    layout = OxmlElement("w:tblLayout")
                    tbl_pr.append(layout)
                layout.set(qn("w:type"), "fixed")

            for col in grid_cols:
                original = int(col.get(qn("w:w")) or 0)
                if original > 0:
                    col.set(qn("w:w"), str(max(240, int(original * ratio))))

            for tc_w in tbl.findall(".//w:tcPr/w:tcW", namespaces):
                if tc_w.get(qn("w:type")) not in (None, "dxa"):
                    continue
                original = int(tc_w.get(qn("w:w")) or 0)
                if original > 0:
                    tc_w.set(qn("w:type"), "dxa")
                    tc_w.set(qn("w:w"), str(max(240, int(original * ratio))))

            scaled += 1

        if scaled:
            doc.save(file_path)
            self.logger.debug(
                "已适配表格至版心宽度", scaled=scaled, max_width=max_width
            )

    def _optimize_variant_table_layout(self, file_path: str) -> None:
        """Reflow the 2.1 variant table into a readable portrait-page layout."""
        # The reviewed report keeps the template's 9-column 2.1 table. Earlier
        # versions compacted it to four columns, which broke customer-approved
        # headings, font styling, and colors. Keep this hook as a no-op for
        # backward compatibility with older callers.
        return

        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn
        from docx.shared import Pt, RGBColor

        doc = Document(file_path)
        changed = False
        # Sum = 8300 twips, matching the A4 text width used by the report.
        # The original template has nine narrow columns; Word/LibreOffice wraps
        # short labels into nearly unreadable fragments. Keep all source fields,
        # but group the genomic details into one logical column.
        widths = [1100, 2600, 3000, 1600]
        headers = [
            "基因",
            "基因突变信息",
            "潜在获益靶向药物（证据等级）",
            "可能耐药或慎重药物（证据等级）",
        ]

        def clean_text(value: str) -> str:
            text = (value or "").strip()
            lines = [line.strip() for line in text.splitlines()]
            return "\n".join(line for line in lines if line)

        def normalize_dash(value: str) -> str:
            text = clean_text(value)
            return text if text and text not in {"-", "--", "—"} else "--"

        def keep_value(value: str) -> bool:
            text = clean_text(value)
            return bool(text and text not in {"-", "--", "—"})

        def set_cell_shading(cell, fill: str) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            shd = tc_pr.find(qn("w:shd"))
            if shd is None:
                shd = OxmlElement("w:shd")
                tc_pr.append(shd)
            shd.set(qn("w:fill"), fill)

        def set_cell_borders(cell, color: str = "000000", size: str = "6") -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            borders = tc_pr.find(qn("w:tcBorders"))
            if borders is None:
                borders = OxmlElement("w:tcBorders")
                tc_pr.append(borders)
            for side in ("top", "left", "bottom", "right"):
                border = borders.find(qn(f"w:{side}"))
                if border is None:
                    border = OxmlElement(f"w:{side}")
                    borders.append(border)
                border.set(qn("w:val"), "single")
                border.set(qn("w:sz"), size)
                border.set(qn("w:space"), "0")
                border.set(qn("w:color"), color)

        def set_table_fixed_layout(table) -> None:
            tbl_pr = table._tbl.tblPr
            table.alignment = WD_TABLE_ALIGNMENT.CENTER
            layout = tbl_pr.find(qn("w:tblLayout"))
            if layout is None:
                layout = OxmlElement("w:tblLayout")
                tbl_pr.append(layout)
            layout.set(qn("w:type"), "fixed")

            tbl_w = tbl_pr.find(qn("w:tblW"))
            if tbl_w is None:
                tbl_w = OxmlElement("w:tblW")
                tbl_pr.append(tbl_w)
            tbl_w.set(qn("w:type"), "dxa")
            tbl_w.set(qn("w:w"), str(sum(widths)))

            cell_mar = tbl_pr.find(qn("w:tblCellMar"))
            if cell_mar is None:
                cell_mar = OxmlElement("w:tblCellMar")
                tbl_pr.append(cell_mar)
            for side in ("top", "left", "bottom", "right"):
                margin = cell_mar.find(qn(f"w:{side}"))
                if margin is None:
                    margin = OxmlElement(f"w:{side}")
                    cell_mar.append(margin)
                margin.set(qn("w:w"), "70")
                margin.set(qn("w:type"), "dxa")

        def set_cell_width(cell, width: int) -> None:
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_w = tc_pr.find(qn("w:tcW"))
            if tc_w is None:
                tc_w = OxmlElement("w:tcW")
                tc_pr.append(tc_w)
            tc_w.set(qn("w:type"), "dxa")
            tc_w.set(qn("w:w"), str(width))

        def set_grid(table) -> None:
            grid = table._tbl.tblGrid
            if grid is None:
                grid = OxmlElement("w:tblGrid")
                table._tbl.insert(0, grid)
            for child in list(grid):
                grid.remove(child)
            for width in widths:
                col = OxmlElement("w:gridCol")
                col.set(qn("w:w"), str(width))
                grid.append(col)

        def style_cell(cell, *, header: bool = False, gene: bool = False) -> None:
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            set_cell_borders(cell, color="000000", size="6")
            if header:
                set_cell_shading(cell, "00C4D8")
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.space_before = Pt(0)
                paragraph.paragraph_format.space_after = Pt(0)
                paragraph.paragraph_format.line_spacing = 1.0
                paragraph.alignment = (
                    WD_ALIGN_PARAGRAPH.CENTER
                    if header or gene
                    else WD_ALIGN_PARAGRAPH.LEFT
                )
                for run in paragraph.runs:
                    run.font.size = Pt(8.0 if header or gene else 7.4)
                    run.font.bold = bool(header or gene)
                    if header:
                        run.font.color.rgb = RGBColor(255, 255, 255)

        def mutation_info(cells) -> str:
            transcript = clean_text(cells[1].text)
            chrom = clean_text(cells[2].text)
            exon = clean_text(cells[3].text)
            site = clean_text(cells[4].text)
            mutation_type = clean_text(cells[5].text)
            frequency = clean_text(cells[6].text)

            parts = []
            if keep_value(site):
                parts.append(f"位点：{site}")
            if keep_value(transcript):
                parts.append(f"转录本：{transcript}")
            location = []
            if keep_value(chrom):
                location.append(f"染色体 {chrom}")
            if keep_value(exon):
                location.append(f"外显子 {exon}")
            if location:
                parts.append("；".join(location))
            if keep_value(mutation_type):
                parts.append(f"突变类型：{mutation_type}")
            if keep_value(frequency):
                freq = frequency if frequency.endswith("%") else f"{frequency}%"
                parts.append(f"频率：{freq}")
            return "\n".join(parts) if parts else "--"

        def replace_with_compact_table(table) -> None:
            new_table = doc.add_table(rows=1, cols=4)
            try:
                new_table.style = table.style
            except Exception:
                pass

            set_table_fixed_layout(new_table)
            set_grid(new_table)

            header_row = new_table.rows[0]
            header_row.height = None
            for idx, label in enumerate(headers):
                cell = header_row.cells[idx]
                cell.text = label
                set_cell_width(cell, widths[idx])
                style_cell(cell, header=True)
            tr_pr = header_row._tr.get_or_add_trPr()
            tbl_header = tr_pr.find(qn("w:tblHeader"))
            if tbl_header is None:
                tr_pr.append(OxmlElement("w:tblHeader"))

            for source_row in table.rows[2:]:
                cells = source_row.cells
                if len(cells) < 9:
                    continue
                gene = clean_text(cells[0].text)
                info = mutation_info(cells)
                benefit = normalize_dash(cells[7].text)
                caution = normalize_dash(cells[8].text)
                if not gene and info == "--" and benefit == "--" and caution == "--":
                    continue

                row = new_table.add_row()
                values = [gene or "--", info, benefit, caution]
                for idx, value in enumerate(values):
                    cell = row.cells[idx]
                    cell.text = value
                    set_cell_width(cell, widths[idx])
                    style_cell(cell, gene=(idx == 0))

            old_tbl = table._tbl
            old_tbl.addprevious(new_table._tbl)
            old_tbl.getparent().remove(old_tbl)

        for table in list(doc.tables):
            if len(table.columns) != 9 or not table.rows:
                continue
            header_text = " ".join(cell.text for cell in table.rows[0].cells)
            if "基因名称" not in header_text or "靶向药物信息" not in header_text:
                continue
            replace_with_compact_table(table)
            changed = True

        if changed:
            doc.save(file_path)
            self.logger.debug("已优化2.1变异表布局")

    def _restore_reviewed_vertical_cell_merges(
        self, file_path: str, *, merge_identical_drugs: bool = False
    ) -> None:
        """Restore data-driven vertical merges lost by docxtpl row expansion.

        The reviewed CRC layout merges repeated gene identity cells in the
        2.1 variant table and repeated gene labels in the NCCN result table.
        Merges are derived only from adjacent rendered values, so the method is
        case-agnostic and safe for variable row counts.
        """
        import re

        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        changed = False

        def compact(value: str) -> str:
            return re.sub(r"\s+", "", str(value or ""))

        def cell_text(tc) -> str:
            return compact(
                "".join(
                    node.text or ""
                    for node in tc.findall(
                        ".//w:t",
                        {
                            "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
                        },
                    )
                )
            )

        def vmerge_state(tc) -> str:
            tc_pr = tc.get_or_add_tcPr()
            node = tc_pr.find(qn("w:vMerge"))
            if node is None:
                return ""
            return str(node.get(qn("w:val")) or "continue")

        def effective_values(
            cells: list[Any], *, blank_continues: bool = False
        ) -> list[str]:
            values: list[str] = []
            current = ""
            for tc in cells:
                value = cell_text(tc)
                state = vmerge_state(tc)
                if value:
                    current = value
                elif state == "continue" or (blank_continues and current):
                    value = current
                else:
                    current = ""
                values.append(value)
            return values

        def set_vmerge(tc, *, restart: bool) -> None:
            nonlocal changed
            tc_pr = tc.get_or_add_tcPr()
            node = tc_pr.find(qn("w:vMerge"))
            if node is None:
                node = OxmlElement("w:vMerge")
                tc_pr.append(node)
            desired = "restart" if restart else "continue"
            if node.get(qn("w:val")) != desired:
                node.set(qn("w:val"), desired)
                changed = True
            valign = tc_pr.find(qn("w:vAlign"))
            if valign is None:
                valign = OxmlElement("w:vAlign")
                tc_pr.append(valign)
            valign.set(qn("w:val"), "center")

        def remove_vmerge(tc) -> None:
            nonlocal changed
            tc_pr = tc.get_or_add_tcPr()
            node = tc_pr.find(qn("w:vMerge"))
            if node is not None:
                tc_pr.remove(node)
                changed = True

        def clear_continuation_text(tc) -> None:
            nonlocal changed
            for text_node in tc.findall(
                ".//w:t",
                {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"},
            ):
                if text_node.text:
                    text_node.text = ""
                    changed = True

        def merge_runs(
            table,
            *,
            start_row: int,
            columns: tuple[int, ...],
            blank_continues: bool = False,
            drug_columns: tuple[int, ...] = (),
        ) -> None:
            if len(table.rows) <= start_row:
                return
            physical_rows = [row._tr.tc_lst for row in table.rows[start_row:]]
            if any(len(row_cells) <= max(columns) for row_cells in physical_rows):
                return
            cells_by_column = {
                column: [row_cells[column] for row_cells in physical_rows]
                for column in columns
            }
            values = effective_values(
                cells_by_column[columns[0]], blank_continues=blank_continues
            )
            # A shared gene never implies a shared treatment. Group each
            # direction independently, including existing Word continuations.
            for column in drug_columns:
                if any(len(row) <= column for row in physical_rows):
                    continue
                cells = [row[column] for row in physical_rows]
                texts = effective_values(cells)
                first = 0
                while first < len(values):
                    end = first + 1
                    while (end < len(values) and values[first] and texts[first]
                           and values[end] == values[first] and texts[end] == texts[first]):
                        end += 1
                    if end - first > 1:
                        set_vmerge(cells[first], restart=True)
                        for tc in cells[first + 1:end]:
                            set_vmerge(tc, restart=False)
                            clear_continuation_text(tc)
                    first = end
            offset = 0
            while offset < len(values):
                value = values[offset]
                end = offset + 1
                while end < len(values) and value and values[end] == value:
                    end += 1
                if value and end - offset > 1:
                    for column in columns:
                        if merge_identical_drugs and column != columns[0]:
                            # Distinct transcript versions or chromosomes must
                            # survive even if the gene name is merged.
                            group = cells_by_column[column][offset:end]
                            if len(set(effective_values(group))) > 1:
                                continue
                        set_vmerge(cells_by_column[column][offset], restart=True)
                        for relative_index in range(offset + 1, end):
                            tc = cells_by_column[column][relative_index]
                            set_vmerge(tc, restart=False)
                            clear_continuation_text(tc)
                else:
                    for column in columns:
                        remove_vmerge(cells_by_column[column][offset])
                offset = end

        for table in doc.tables:
            if not table.rows:
                continue
            header = " ".join(cell.text for row in table.rows[:2] for cell in row.cells)
            if all(term in header for term in ("基因名称", "转录本号", "染色体")):
                merge_runs(
                    table, start_row=2, columns=(0, 1, 2),
                    drug_columns=(7, 8) if merge_identical_drugs else (),
                )
            elif all(term in header for term in ("检测基因", "检测内容", "检测结果")):
                # A blank gene label in the NCCN table continues the group above.
                merge_runs(table, start_row=1, columns=(0,), blank_continues=True)
            elif all(term in header for term in ("突变位点", "潜在获益靶向药物")):
                # 检测结果小结: one gene with several loci is shown merged.
                merge_runs(
                    table, start_row=1, columns=(0,), blank_continues=True,
                    drug_columns=(2, 3) if merge_identical_drugs else (),
                )

        if changed:
            doc.save(file_path)
            self.logger.debug("已恢复报告组终版纵向合并单元格")

    def _normalize_final_section_layout(self, file_path: str) -> None:
        """统一所有 section 的版心，避免正文后半段页面宽度异常。"""
        doc = Document(file_path)
        sections = list(doc.sections)
        if len(sections) < 2:
            return

        text = "\n".join(p.text for p in doc.paragraphs)
        if "第三部分：基因变异及相应靶向/免疫药物解析" not in text:
            return

        reference = sections[0]

        reference_metrics = (
            reference.page_width.twips,
            reference.page_height.twips,
            reference.left_margin.twips,
            reference.right_margin.twips,
            reference.top_margin.twips,
            reference.bottom_margin.twips,
            reference.header_distance.twips,
            reference.footer_distance.twips,
        )
        changed = 0
        for target in sections[1:]:
            target_metrics = (
                target.page_width.twips,
                target.page_height.twips,
                target.left_margin.twips,
                target.right_margin.twips,
                target.top_margin.twips,
                target.bottom_margin.twips,
                target.header_distance.twips,
                target.footer_distance.twips,
            )
            if target_metrics == reference_metrics:
                continue

            target.page_width = reference.page_width
            target.page_height = reference.page_height
            target.left_margin = reference.left_margin
            target.right_margin = reference.right_margin
            target.top_margin = reference.top_margin
            target.bottom_margin = reference.bottom_margin
            target.header_distance = reference.header_distance
            target.footer_distance = reference.footer_distance
            changed += 1

        if changed:
            doc.save(file_path)
            self.logger.debug("已统一页面布局", sections=changed)

    def _restore_reviewed_body_headers(self, file_path: str) -> None:
        """Keep appendix/result sections on the reviewed report header scheme.

        LibreOffice/docxtpl can materialize later sections with blank headers. The
        reviewed template uses the body header (logo + patient name + slogan) and
        its attached watermark/footer rule on the gene-list and tail pages, so
        later sections should link back to the first section that already has
        that body header.
        """
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        sections = list(doc.sections)
        if len(sections) < 3:
            return

        def header_text(section) -> str:
            parts = [p.text for p in section.header.paragraphs]
            for table in section.header.tables:
                for row in table.rows:
                    for cell in row.cells:
                        parts.append(cell.text)
            return "\n".join(parts)

        source_idx = None
        for idx, section in enumerate(sections):
            text = header_text(section)
            if "姓名：" in text and "科技服务人类健康" in text:
                source_idx = idx
                break

        if source_idx is None:
            return

        def ensure_footer_top_rule(footer) -> bool:
            changed_footer = False
            targets = footer.paragraphs or []
            if not targets:
                return False

            # The reviewed body/footer style has a black rule above the page
            # number. Some render paths preserve the page number text box but
            # drop the rule, so restore the rule without depending on page text.
            paragraph = targets[0]
            ppr = paragraph._p.get_or_add_pPr()
            p_bdr = ppr.find(qn("w:pBdr"))
            if p_bdr is None:
                p_bdr = OxmlElement("w:pBdr")
                ppr.append(p_bdr)
                changed_footer = True
            top = p_bdr.find(qn("w:top"))
            if top is None:
                top = OxmlElement("w:top")
                p_bdr.append(top)
                changed_footer = True
            attrs = {
                qn("w:val"): "single",
                qn("w:sz"): "4",
                qn("w:space"): "0",
                qn("w:color"): "000000",
            }
            for key, value in attrs.items():
                if top.get(key) != value:
                    top.set(key, value)
                    changed_footer = True
            return changed_footer

        changed = 0
        for section in sections[source_idx:]:
            text = header_text(section)
            has_body_header = "科技服务人类健康" in text

            if not has_body_header and section.different_first_page_header_footer:
                section.different_first_page_header_footer = False
                changed += 1
            if not has_body_header:
                for hdr in (
                    section.header,
                    section.first_page_header,
                    section.even_page_header,
                ):
                    if not hdr.is_linked_to_previous:
                        hdr.is_linked_to_previous = True
                        changed += 1
            for footer in (
                section.footer,
                section.first_page_footer,
                section.even_page_footer,
            ):
                if ensure_footer_top_rule(footer):
                    changed += 1

        if changed:
            doc.save(file_path)
            self.logger.debug("已恢复后置章节页眉页脚", sections=changed)

    def _normalize_toc_decoration_layout(self, file_path: str) -> None:
        """Restore the reviewed TOC decorative vertical line coordinates.

        The template keeps the cyan TOC line as a floating shape anchored to the
        "目    录" paragraph. Word/WPS/LibreOffice can lay out refreshed TOC text
        slightly differently, so after TOC rewriting we restore the
        reviewed report's line and circle offsets. We only touch the line and
        small circle anchored to the TOC title.
        """
        import os
        import re
        import shutil
        import tempfile
        import xml.etree.ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile

        ns_w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        ns_wp = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        ns_v = "urn:schemas-microsoft-com:vml"
        for prefix, uri in {
            "w": ns_w,
            "wp": ns_wp,
            "v": ns_v,
            "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
            "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
            "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
            "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
            "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
            "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
            "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
            "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
            "o": "urn:schemas-microsoft-com:office:office",
        }.items():
            ET.register_namespace(prefix, uri)

        w_p = f"{{{ns_w}}}p"
        w_t = f"{{{ns_w}}}t"
        wp_anchor = f"{{{ns_wp}}}anchor"
        wp_position_h = f"{{{ns_wp}}}positionH"
        wp_position_v = f"{{{ns_wp}}}positionV"
        wp_pos_offset = f"{{{ns_wp}}}posOffset"
        wp_extent = f"{{{ns_wp}}}extent"
        wp_doc_pr = f"{{{ns_wp}}}docPr"
        v_line = f"{{{ns_v}}}line"
        v_shape = f"{{{ns_v}}}shape"

        line_offset_emu = 862965
        circle_offset_emu = 828675
        line_offset_top_emu = 1119505
        circle_offset_top_emu = 1043305
        line_margin_left_pt = 67.95
        circle_margin_left_pt = 65.25
        line_margin_top_pt = 88.15
        circle_margin_top_pt = 82.15

        def para_text(elem) -> str:
            return "".join((node.text or "") for node in elem.iter(w_t))

        def is_toc_title(elem) -> bool:
            return "目录" in para_text(elem).replace(" ", "")

        def emu_value(elem, attr: str) -> int:
            try:
                return int(elem.get(attr) or "0")
            except ValueError:
                return 0

        def style_pt(style: str, key: str) -> float | None:
            match = re.search(rf"(?:^|;){re.escape(key)}:([-0-9.]+)pt", style)
            if not match:
                return None
            try:
                return float(match.group(1))
            except ValueError:
                return None

        def set_style_pt(style: str, key: str, value: float) -> str:
            formatted = f"{value:g}pt"
            pattern = rf"((?:^|;){re.escape(key)}:)[^;]+"
            if re.search(pattern, style):
                return re.sub(pattern, rf"\g<1>{formatted}", style, count=1)
            if style and not style.endswith(";"):
                style += ";"
            return f"{style}{key}:{formatted};"

        with ZipFile(file_path, "r") as zin:
            document_xml = zin.read("word/document.xml")
            document_info = zin.getinfo("word/document.xml")
            other_entries = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if info.filename != "word/document.xml"
            ]

        root = ET.fromstring(document_xml)
        changed = 0

        for para in root.iter(w_p):
            if not is_toc_title(para):
                continue

            for anchor in para.iter(wp_anchor):
                doc_pr = anchor.find(wp_doc_pr)
                name = doc_pr.get("name", "") if doc_pr is not None else ""
                extent = anchor.find(wp_extent)
                if extent is None:
                    continue
                cx = emu_value(extent, f"{{{ns_wp}}}cx") or emu_value(extent, "cx")
                cy = emu_value(extent, f"{{{ns_wp}}}cy") or emu_value(extent, "cy")
                position_h = anchor.find(wp_position_h)
                pos_offset = (
                    position_h.find(wp_pos_offset) if position_h is not None else None
                )
                position_v = anchor.find(wp_position_v)
                v_pos_offset = (
                    position_v.find(wp_pos_offset) if position_v is not None else None
                )
                if pos_offset is None:
                    continue

                if "直接连接符" in name and cx <= 100000 and cy >= 2000000:
                    if pos_offset.text != str(line_offset_emu):
                        pos_offset.text = str(line_offset_emu)
                        changed += 1
                    if v_pos_offset is not None and v_pos_offset.text != str(
                        line_offset_top_emu
                    ):
                        v_pos_offset.text = str(line_offset_top_emu)
                        changed += 1
                elif "椭圆" in name and cx <= 200000 and cy <= 200000:
                    if pos_offset.text != str(circle_offset_emu):
                        pos_offset.text = str(circle_offset_emu)
                        changed += 1
                    if v_pos_offset is not None and v_pos_offset.text != str(
                        circle_offset_top_emu
                    ):
                        v_pos_offset.text = str(circle_offset_top_emu)
                        changed += 1

            for shape in list(para.iter(v_line)) + list(para.iter(v_shape)):
                style = shape.get("style") or ""
                height = style_pt(style, "height")
                width = style_pt(style, "width")
                if (
                    shape.tag == v_line
                    and height
                    and width
                    and height >= 200
                    and width <= 5
                ):
                    new_style = set_style_pt(style, "margin-left", line_margin_left_pt)
                    new_style = set_style_pt(
                        new_style, "margin-top", line_margin_top_pt
                    )
                elif (
                    shape.tag == v_shape
                    and height
                    and width
                    and 3 <= height <= 12
                    and 3 <= width <= 12
                ):
                    new_style = set_style_pt(
                        style, "margin-left", circle_margin_left_pt
                    )
                    new_style = set_style_pt(
                        new_style, "margin-top", circle_margin_top_pt
                    )
                else:
                    continue
                if new_style != style:
                    shape.set("style", new_style)
                    changed += 1

        if not changed:
            return

        fd, tmp_name = tempfile.mkstemp(suffix=".docx")
        os.close(fd)
        try:
            with ZipFile(tmp_name, "w", compression=ZIP_DEFLATED) as zout:
                zout.writestr(
                    document_info,
                    ET.tostring(root, encoding="utf-8", xml_declaration=True),
                )
                for info, data in other_entries:
                    zout.writestr(info, data)
            shutil.move(tmp_name, file_path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

        self.logger.debug("已调整目录装饰线位置", changed=changed)

    def _populate_static_toc_page_numbers(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Write cached TOC numbers plus reader-refreshable page fields.

        The PDF probe supplies a useful cached value for previewers that do not
        refresh fields. Dedicated ReportGen bookmarks and dirty ``PAGEREF``
        fields let Word/WPS replace that cache with their own actual pagination
        when the report opens.
        """
        import os
        import shutil

        if (context or {}).get("_review_pageref") and not (context or {}).get("_require_deterministic_layout"):
            # Review templates have their own surviving headings and live fields.
            self._set_update_fields(file_path)
            if not any(os.getenv(flag, "").strip().lower() in {"1", "true", "yes", "on", "y"}
                       for flag in ("REPORTGEN_FAST_TOC", "REPORTGEN_SKIP_STATIC_TOC_PAGE_NUMBERS",
                                    "REPORTGEN_SKIP_FINAL_LO_REFRESH")):
                from .review_toc import cache_review_pages
                cache_review_pages(Path(file_path), self.logger)
            return

        if self._panel_style_config(context, "toc").get("mode") == "native":
            # Historical A/B/C families have their own real headings. Keep
            # their native index and refresh only after the final layout pass;
            # the CRC-specific four-part PAGEREF rewrite does not apply.
            if not self._document_contains_toc(file_path):
                raise RuntimeError("Native TOC field was lost before final pagination")
            self._refresh_fields_with_native_engine(file_path)
            self._set_update_fields(file_path)
            return

        require_deterministic_layout = bool(
            (context or {}).get("_require_deterministic_layout")
        )
        fast_toc = str(os.environ.get("REPORTGEN_FAST_TOC") or "").strip().lower()
        skip_static = (
            str(os.environ.get("REPORTGEN_SKIP_STATIC_TOC_PAGE_NUMBERS") or "")
            .strip()
            .lower()
        )
        if fast_toc in {"1", "true", "yes", "y", "on"} or skip_static in {
            "1",
            "true",
            "yes",
            "y",
            "on",
        }:
            if require_deterministic_layout:
                raise RuntimeError("生产 Panel 禁止跳过目录缓存页码构建")
            try:
                self._set_update_fields(file_path)
            except Exception:
                pass
            self.logger.info(
                "已跳过目录页码构建",
                output=file_path,
                reason="REPORTGEN_FAST_TOC",
            )
            return

        if not self._document_contains_toc_or_static_toc(file_path):
            if require_deterministic_layout:
                raise RuntimeError("生产 Panel 报告缺少可刷新的目录结构")
            self.logger.debug("文档不包含目录，跳过目录页码构建", output=file_path)
            return

        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        pdftotext = shutil.which("pdftotext")
        pdfinfo = shutil.which("pdfinfo")
        if not soffice or not pdftotext or not pdfinfo:
            if require_deterministic_layout:
                missing = [
                    name
                    for name, available in (
                        ("LibreOffice", soffice),
                        ("pdftotext", pdftotext),
                        ("pdfinfo", pdfinfo),
                    )
                    if not available
                ]
                raise RuntimeError("生产 Panel 缺少目录分页工具: " + ", ".join(missing))
            self.logger.debug(
                "缺少 PDF 布局工具，跳过目录缓存页码构建",
                soffice=bool(soffice),
                pdftotext=bool(pdftotext),
                pdfinfo=bool(pdfinfo),
            )
            return

        # Keep Word/WPS compatibility flags in the delivered document.  The
        # disposable LibreOffice probe removes ``usePrinterMetrics`` because a
        # headless macOS process has no stable printer metric source; leaving
        # it enabled made byte-identical documents randomly differ by a page.
        # Exact cross-reader agreement is still provided by the PAGEREF fields.
        self._set_word_compat_pagination(file_path)

        # Rebuilding the TOC itself can change pagination (for example when an
        # old one-page TOC becomes two pages).  Page numbers detected before
        # that rebuild are therefore only a first estimate.  Iterate until the
        # visible cached PAGEREF values match the *rebuilt final document*.
        # A non-converging TOC is a report defect, not a harmless warning: let
        # the processor error flow into QA so production release gates block it.
        detected_numbers = self._detect_toc_page_numbers_from_pdf_layout(
            file_path=file_path,
            soffice=soffice,
            pdftotext=pdftotext,
            pdfinfo=pdfinfo,
        )
        if not detected_numbers:
            if require_deterministic_layout:
                raise RuntimeError("生产 Panel 未能从最终 PDF 解析目录页码")
            return

        # A legacy floating-TOC template may need one pass to promote its
        # LibreOffice-demoted inline content control back to a valid block SDT.
        # A dense case can then cross a page boundary once while the promoted
        # TOC and ReportGen bookmarks settle, requiring a corrective write and
        # one final verification. Six passes remain strictly bounded while
        # covering that observed legacy-layout sequence.
        max_passes = 6
        for pass_index in range(1, max_passes + 1):
            if not self._write_static_toc_page_numbers(
                file_path, detected_numbers, context
            ):
                if require_deterministic_layout:
                    raise RuntimeError("生产 Panel 无法写入目录 PAGEREF 缓存页码")
                return

            visible_numbers = self._read_static_toc_page_numbers(file_path)
            final_numbers = self._detect_toc_page_numbers_from_pdf_layout(
                file_path=file_path,
                soffice=soffice,
                pdftotext=pdftotext,
                pdfinfo=pdfinfo,
            )
            if not final_numbers:
                raise RuntimeError("目录重建后无法复核最终页码")
            if self._toc_page_numbers_match(visible_numbers, final_numbers):
                self.logger.info(
                    "已写入并复核可自动刷新的目录页码",
                    output=file_path,
                    cached_page_numbers=visible_numbers,
                    mode="PAGEREF",
                    convergence_pass=pass_index,
                )
                return
            detected_numbers = final_numbers

        visible_numbers = self._read_static_toc_page_numbers(file_path)
        mismatches = {
            label: (visible_numbers.get(label), number)
            for label, number in detected_numbers.items()
            if label in visible_numbers and visible_numbers.get(label) != number
        }
        raise RuntimeError(f"目录页码在 {max_passes} 轮后仍未收敛: {mismatches}")

    def _read_static_toc_page_numbers(self, file_path: str) -> dict[str, int]:
        """Read the visible cached TOC numbers from DOCX XML."""
        import re
        from zipfile import ZipFile

        try:
            from lxml import etree
        except Exception:
            return {}

        labels = (
            "患者及样本信息",
            "检测内容",
            "检测结果小结",
            "靶向药物相关检测结果",
            "免疫治疗疗效评估",
            "化疗药物相关检测结果",
            "检测结果说明",
            "本部分未启用",
            "基因变异解析",
            "靶向药物/免疫用药提示解析",
            "阅读说明",
            "常见问题解答",
            "肺癌诊疗知识",
            "结直肠癌诊疗知识",
            "癌症相关信号通路",
            "基因检测列表",
            "参考文献",
        )
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        try:
            with ZipFile(file_path, "r") as zf:
                root = etree.fromstring(zf.read("word/document.xml"))
        except Exception:
            return {}

        toc_roots = [
            sdt
            for sdt in root.xpath(".//w:sdt", namespaces=ns)
            if "第一部分" in "".join(sdt.xpath(".//w:t/text()", namespaces=ns))
            and "参考文献" in "".join(sdt.xpath(".//w:t/text()", namespaces=ns))
        ]
        search_root = toc_roots[0] if toc_roots else root

        result: dict[str, int] = {}
        for paragraph in search_root.xpath(".//w:p", namespaces=ns):
            text = "".join(paragraph.xpath(".//w:t/text()", namespaces=ns))
            compact = re.sub(r"\s+", "", text or "")
            if not compact:
                continue
            match = re.search(r"(\d{1,3})$", compact)
            if not match:
                continue
            for label in labels:
                if label in compact and label not in result:
                    result[label] = int(match.group(1))
                    break
        return result

    def _toc_page_numbers_match(
        self,
        visible_numbers: dict[str, int],
        detected_numbers: dict[str, int],
    ) -> bool:
        """Return true when written TOC numbers match rendered target pages."""
        if not visible_numbers:
            return False
        return all(
            label in detected_numbers and detected_numbers[label] == number
            for label, number in visible_numbers.items()
        )

    def _write_static_toc_page_numbers(
        self,
        file_path: str,
        page_numbers: dict[str, int],
        context: dict | None = None,
    ) -> bool:
        """Rebuild the TOC with cached numbers and refreshable ``PAGEREF`` fields.

        LibreOffice, Word and WPS can paginate the same report differently, so
        no server-side static number is universally correct. Each item therefore
        gets a dedicated bookmark on its exact body heading, and its page number
        is emitted as ``PAGEREF`` with the detected number as a cached fallback.
        Word/WPS refresh the field against their own layout on open.

        Existing template ``_Toc*`` bookmarks are deliberately not reused: the
        reviewed template contains malformed/stale bookmark ranges that once
        collapsed every entry to page 1. Only bookmarks created by ReportGen
        under the ``_ReportGenToc_`` prefix are trusted and reused.
        """
        import copy
        import os
        import re
        import shutil
        import tempfile
        from zipfile import ZIP_DEFLATED, ZipFile

        try:
            from lxml import etree
        except Exception as exc:
            self.logger.debug("缺少 lxml，跳过目录页码写回", error=str(exc))
            return False

        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        w_ns = ns["w"]

        def qn(tag: str) -> str:
            return f"{{{w_ns}}}{tag}"

        def normalize_label(text: str) -> str:
            text = re.sub(r"\s+", "", text or "")
            text = re.sub(r"\d+$", "", text)
            text = re.sub(r"^\d+[.．、]", "", text)
            return text

        style_cfg = self._panel_style_config(context, "toc")
        font_name = str(style_cfg.get("font_name") or "微软雅黑").strip()
        section_color = self._hex_color_config(
            style_cfg.get("section_font_color"), "00C4D8"
        )
        item_color = self._hex_color_config(style_cfg.get("item_font_color"), "000000")
        section_size = str(
            int(round(self._float_config(style_cfg.get("section_font_size"), 16.0) * 2))
        )
        item_size = str(
            int(round(self._float_config(style_cfg.get("item_font_size"), 11.0) * 2))
        )
        section_bold = self._bool_config(style_cfg.get("section_bold"), True)
        item_bold = self._bool_config(style_cfg.get("item_bold"), False)
        content_top_padding_twips = max(
            0,
            int(
                round(
                    self._float_config(style_cfg.get("content_top_padding_pt"), 0.0)
                    * 20
                )
            ),
        )
        section_right_indent_twips = int(
            round(self._float_config(style_cfg.get("section_right_indent_pt"), 0.0) * 20)
        )

        src = Path(file_path)
        with ZipFile(src, "r") as zin:
            document_xml = zin.read("word/document.xml")
            root = etree.fromstring(document_xml)

            toc_sdt = None
            historical_tagged_toc = False
            for sdt in root.xpath(".//w:sdt", namespaces=ns):
                instr = "".join(sdt.xpath(".//w:instrText/text()", namespaces=ns))
                text = "".join(sdt.xpath(".//w:t/text()", namespaces=ns))
                tags = sdt.xpath("./w:sdtPr/w:tag/@w:val", namespaces=ns)
                is_historical_tagged_toc = "ReportGenHistoricalLung588TOC" in tags
                if (
                    is_historical_tagged_toc
                    or "TOC" in instr
                    or (
                        "第一部分" in text and "第四部分" in text and "参考文献" in text
                    )
                ):
                    toc_sdt = sdt
                    historical_tagged_toc = is_historical_tagged_toc
                    break
            if toc_sdt is None:
                return False

            # LibreOffice can preserve the tagged SDT while unwrapping every
            # seed paragraph after its first one.  Remove only the exact seed
            # siblings before target-bookmark discovery; otherwise those TOC
            # labels can be mistaken for body headings and PAGEREF links point
            # back to the TOC itself.  The following section-break paragraph is
            # deliberately left outside the SDT so python-docx and Word retain
            # the historical five-section document geometry.
            has_external_section_break = False
            if historical_tagged_toc:
                # Some python-docx/LibreOffice round-trips demote this custom
                # block control into an inline SDT inside a paragraph and move
                # the remaining seed rows to following body paragraphs.  Lift
                # it back to block level before inserting paragraph children;
                # paragraph children inside an inline SDT are invalid and are
                # otherwise discarded by LibreOffice's PDF renderer.
                inline_container = toc_sdt.getparent()
                if (
                    inline_container is not None
                    and inline_container.tag == qn("p")
                    and inline_container.getparent() is not None
                    and inline_container.getparent().tag == qn("body")
                ):
                    body = inline_container.getparent()
                    insert_at = body.index(inline_container)
                    inline_container.remove(toc_sdt)
                    body.remove(inline_container)
                    body.insert(insert_at, toc_sdt)

                seed_labels = {
                    normalize_label(value)
                    for value in (
                        "第一部分：基本信息",
                        "第二部分：检测结果",
                        "第三部分：基因变异及相应靶向/免疫药物解析",
                        "第四部分：附录",
                        "参考文献",
                    )
                }
                unwrapped_seed_blocks = []
                cursor = toc_sdt.getnext()
                for _ in range(8):
                    if cursor is None:
                        break
                    next_cursor = cursor.getnext()
                    cursor_text = "".join(cursor.xpath(".//w:t/text()", namespaces=ns))
                    section_nodes = cursor.xpath(".//w:sectPr", namespaces=ns)
                    if (
                        cursor.tag == qn("p")
                        and normalize_label(cursor_text) in seed_labels
                    ):
                        if section_nodes:
                            boundary = etree.Element(qn("p"))
                            boundary_properties = etree.SubElement(boundary, qn("pPr"))
                            boundary_properties.append(copy.deepcopy(section_nodes[0]))
                            parent = cursor.getparent()
                            if parent is not None:
                                boundary_index = parent.index(cursor)
                                parent.remove(cursor)
                                parent.insert(boundary_index, boundary)
                            has_external_section_break = True
                            break
                        unwrapped_seed_blocks.append(cursor)
                        cursor = next_cursor
                        continue
                    if section_nodes:
                        has_external_section_break = True
                    break
                for block in unwrapped_seed_blocks:
                    parent = block.getparent()
                    if parent is not None:
                        parent.remove(block)
            else:
                next_block = toc_sdt.getnext()
                has_external_section_break = bool(
                    next_block is not None
                    and next_block.xpath(".//w:sectPr", namespaces=ns)
                )

            normalized_numbers = {
                normalize_label(label): str(number)
                for label, number in page_numbers.items()
            }
            disease_knowledge_label = next(
                (
                    label
                    for label in ("肺癌诊疗知识", "结直肠癌诊疗知识")
                    if normalize_label(label) in normalized_numbers
                ),
                "结直肠癌诊疗知识",
            )
            part3_disabled = (
                str((context or {}).get("part3_knowledge_status") or "").strip().lower()
                == "disabled"
            )
            part3_items = (
                ["本部分未启用", "阅读说明"]
                if part3_disabled
                else ["基因变异解析", "靶向药物/免疫用药提示解析", "阅读说明"]
            )

            toc_groups = [
                (
                    "第一部分：基本信息",
                    ["患者及样本信息", "检测内容"],
                ),
                (
                    "第二部分：检测结果",
                    [
                        "检测结果小结",
                        "靶向药物相关检测结果",
                        "免疫治疗疗效评估",
                        "化疗药物相关检测结果",
                        "检测结果说明",
                    ],
                ),
                (
                    "第三部分：基因变异及相应靶向/免疫药物解析",
                    part3_items,
                ),
                (
                    "第四部分：附录",
                    [
                        "常见问题解答",
                        disease_knowledge_label,
                        "癌症相关信号通路",
                        "基因检测列表",
                        "参考文献",
                    ],
                ),
            ]

            toc_target_aliases = {
                "患者及样本信息": ["患者信息", "样本信息"],
                "靶向药物相关检测结果": ["靶向药物相关检测结果"],
                "靶向药物/免疫用药提示解析": ["靶向药物/免疫用药提示解析"],
                "阅读说明": ["阅读说明"],
            }
            toc_target_rules = {
                "患者及样本信息": {"needles": ["第一部分：基本信息"]},
                "检测内容": {"exact": ["检测内容"]},
                "检测结果小结": {"needles": ["1.检测结果小结"]},
                "靶向药物相关检测结果": {"needles": ["2.靶向药物相关检测结果"]},
                "免疫治疗疗效评估": {"needles": ["3.免疫治疗疗效评估"]},
                "化疗药物相关检测结果": {
                    "needles": ["4.化疗药物相关检测结果"],
                    "fallback": ["化疗药物相关检测结果"],
                },
                "检测结果说明": {
                    "needles": ["4.检测结果说明", "5.检测结果说明"],
                    "fallback": ["检测结果说明"],
                },
                "本部分未启用": {
                    "needles": ["本项目肺癌专属知识当前未启用"],
                },
                "基因变异解析": {
                    "needles": ["1.基因变异解析"],
                    "fallback": ["基因变异解析"],
                },
                "靶向药物/免疫用药提示解析": {
                    "needles": ["2.靶向药物/免疫用药提示解析"],
                    "fallback": ["靶向药物/免疫用药提示解析"],
                },
                "阅读说明": {"needles": ["3.阅读说明"]},
                "常见问题解答": {"needles": ["1.常见问题解答"]},
                "肺癌诊疗知识": {"needles": ["2.肺癌诊疗知识"]},
                "结直肠癌诊疗知识": {"needles": ["2.结直肠癌诊疗知识"]},
                "癌症相关信号通路": {"needles": ["3.癌症相关信号通路"]},
                # Appendix titles also occur in explanatory prose. Keep these
                # anchors tied to the numbered appendix headings so WPS/Word
                # PAGEREF refreshes and TOC clicks cannot jump to earlier text.
                "基因检测列表": {
                    "needles": ["4.基因检测列表"],
                    "fallback": ["GeneListforMLseq", "基因检测列表"],
                    "prefer_last": True,
                },
                "参考文献": {
                    "needles": ["5.参考文献"],
                    "fallback": ["参考文献"],
                    "prefer_last": True,
                },
            }

            def paragraph_text(elem: Any) -> str:
                return "".join(elem.xpath(".//w:t/text()", namespaces=ns))

            def is_inside_toc(elem: Any) -> bool:
                current = elem
                while current is not None:
                    if current is toc_sdt:
                        return True
                    current = current.getparent()
                return False

            def existing_bookmark_names(elem: Any) -> list[str]:
                return [
                    bookmark.get(qn("name")) or ""
                    for bookmark in elem.xpath(".//w:bookmarkStart", namespaces=ns)
                    if bookmark.get(qn("name"))
                ]

            def preferred_bookmark(names: list[str]) -> str | None:
                for name in names:
                    if name.startswith("_ReportGenToc_"):
                        return name
                return None

            def compact_target(text: str) -> str:
                text = re.sub(r"\s+", "", text or "")
                return (
                    text.replace("．", ".")
                    .replace("。", ".")
                    .replace("、", ".")
                    .replace("：", ":")
                )

            existing_bookmark_ids = [
                int(value)
                for value in root.xpath(".//w:bookmarkStart/@w:id", namespaces=ns)
                if str(value).isdigit()
            ]
            next_bookmark_id = max(existing_bookmark_ids, default=0) + 1

            def make_auto_bookmark_name(label: str) -> str:
                safe = re.sub(r"[^A-Za-z0-9_]+", "_", label)
                safe = safe.strip("_")[:24] or "toc"
                return f"_ReportGenToc_{safe}_{next_bookmark_id}"

            def add_bookmark_to_paragraph(elem: Any, label: str) -> str:
                nonlocal next_bookmark_id
                bookmark_name = make_auto_bookmark_name(label)
                bookmark_id = str(next_bookmark_id)
                next_bookmark_id += 1
                start = etree.Element(qn("bookmarkStart"))
                start.set(qn("id"), bookmark_id)
                start.set(qn("name"), bookmark_name)
                end = etree.Element(qn("bookmarkEnd"))
                end.set(qn("id"), bookmark_id)

                insert_at = 0
                if len(elem) and elem[0].tag == qn("pPr"):
                    insert_at = 1
                elem.insert(insert_at, start)
                elem.append(end)
                return bookmark_name

            def find_or_create_target_bookmark(label: str) -> str | None:
                paragraph_entries: list[tuple[Any, str, str]] = []
                for paragraph in root.xpath(".//w:p", namespaces=ns):
                    if is_inside_toc(paragraph):
                        continue
                    text = paragraph_text(paragraph)
                    text_norm = normalize_label(text)
                    text_compact = compact_target(text)
                    if text_norm or text_compact:
                        paragraph_entries.append((paragraph, text_norm, text_compact))

                rule = toc_target_rules.get(label)
                if rule:
                    exact = [
                        compact_target(str(value))
                        for value in rule.get("exact", [])
                        if compact_target(str(value))
                    ]
                    needles = [
                        compact_target(str(needle))
                        for needle in rule.get("needles", [])
                        if compact_target(str(needle))
                    ]
                    matches = [
                        paragraph
                        for paragraph, _text_norm, text_compact in paragraph_entries
                        if (
                            (exact and text_compact in exact)
                            or any(needle in text_compact for needle in needles)
                        )
                    ]
                    if not matches and rule.get("fallback"):
                        fallback_norms = [
                            normalize_label(str(needle))
                            for needle in rule.get("fallback", [])
                            if normalize_label(str(needle))
                        ]
                        matches = [
                            paragraph
                            for paragraph, text_norm, _text_compact in paragraph_entries
                            if any(needle in text_norm for needle in fallback_norms)
                        ]
                    if matches:
                        target = matches[-1] if rule.get("prefer_last") else matches[0]
                        names = existing_bookmark_names(target)
                        selected = preferred_bookmark(names)
                        if selected:
                            return selected
                        return add_bookmark_to_paragraph(target, label)

                candidate_labels = toc_target_aliases.get(label, [label])
                candidate_norms = [
                    normalize_label(candidate) for candidate in candidate_labels
                ]
                candidate_norms = [value for value in candidate_norms if value]

                fallback_para = None
                for paragraph, text_norm, _text_compact in paragraph_entries:
                    if not text_norm:
                        continue
                    if not any(candidate in text_norm for candidate in candidate_norms):
                        continue
                    names = existing_bookmark_names(paragraph)
                    selected = preferred_bookmark(names)
                    if selected:
                        return selected
                    if fallback_para is None:
                        fallback_para = paragraph

                if fallback_para is not None:
                    return add_bookmark_to_paragraph(fallback_para, label)
                return None

            def make_run(
                text: str | None = None,
                *,
                tab: bool = False,
                section: bool = False,
            ) -> Any:
                run = etree.Element(qn("r"))
                r_pr = etree.SubElement(run, qn("rPr"))
                fonts = etree.SubElement(r_pr, qn("rFonts"))
                fonts.set(qn("ascii"), font_name)
                fonts.set(qn("hAnsi"), font_name)
                fonts.set(qn("eastAsia"), font_name)
                fonts.set(qn("cs"), "Times New Roman")
                if section and section_bold or (not section and item_bold):
                    etree.SubElement(r_pr, qn("b"))
                    etree.SubElement(r_pr, qn("bCs"))
                color = etree.SubElement(r_pr, qn("color"))
                color.set(qn("val"), section_color if section else item_color)
                size = etree.SubElement(r_pr, qn("sz"))
                size.set(qn("val"), section_size if section else item_size)
                size_cs = etree.SubElement(r_pr, qn("szCs"))
                size_cs.set(qn("val"), section_size if section else item_size)
                if tab:
                    etree.SubElement(run, qn("tab"))
                else:
                    t = etree.SubElement(run, qn("t"))
                    t.text = text or ""
                return run

            def make_field_run(
                *,
                field_char_type: str | None = None,
                instruction: str | None = None,
                dirty: bool = False,
            ) -> Any:
                run = etree.Element(qn("r"))
                if field_char_type:
                    field_char = etree.SubElement(run, qn("fldChar"))
                    field_char.set(qn("fldCharType"), field_char_type)
                    if dirty:
                        field_char.set(qn("dirty"), "true")
                if instruction is not None:
                    instr = etree.SubElement(run, qn("instrText"))
                    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    instr.text = instruction
                return run

            def make_toc_ppr(section: bool, before_twips: int = 0) -> Any:
                p_pr = etree.Element(qn("pPr"))
                tabs = etree.SubElement(p_pr, qn("tabs"))
                tab = etree.SubElement(tabs, qn("tab"))
                tab.set(qn("val"), "right")
                tab.set(qn("pos"), "7700")
                etree.SubElement(p_pr, qn("adjustRightInd")).set(qn("val"), "0")
                etree.SubElement(p_pr, qn("snapToGrid")).set(qn("val"), "0")
                spacing = etree.SubElement(p_pr, qn("spacing"))
                if before_twips:
                    spacing.set(qn("before"), str(before_twips))
                spacing.set(qn("after"), "0")
                spacing.set(qn("line"), "312")
                spacing.set(qn("lineRule"), "auto")
                indent = etree.SubElement(p_pr, qn("ind"))
                indent.set(qn("left"), "1980")
                indent.set(qn("leftChars"), "900")
                if section and section_right_indent_twips:
                    # A long part title (第三部分…) may extend into the right
                    # margin like the reviewed Word TOC instead of wrapping.
                    indent.set(qn("right"), str(section_right_indent_twips))
                r_pr = etree.SubElement(p_pr, qn("rPr"))
                fonts = etree.SubElement(r_pr, qn("rFonts"))
                fonts.set(qn("ascii"), "Tahoma")
                fonts.set(qn("hAnsi"), "Tahoma")
                fonts.set(qn("eastAsia"), font_name)
                fonts.set(qn("cs"), "Times New Roman")
                if section and section_bold:
                    etree.SubElement(r_pr, qn("b"))
                    etree.SubElement(r_pr, qn("bCs"))
                    color = etree.SubElement(r_pr, qn("color"))
                    color.set(qn("val"), section_color)
                elif not section and item_color:
                    color = etree.SubElement(r_pr, qn("color"))
                    color.set(qn("val"), item_color)
                size = etree.SubElement(r_pr, qn("sz"))
                size.set(qn("val"), section_size if section else item_size)
                size_cs = etree.SubElement(r_pr, qn("szCs"))
                size_cs.set(qn("val"), section_size if section else item_size)
                lang = etree.SubElement(r_pr, qn("lang"))
                lang.set(qn("val"), "en-US")
                lang.set(qn("eastAsia"), "zh-CN")
                lang.set(qn("bidi"), "ar-SA")
                return p_pr

            def make_toc_paragraph(
                label: str,
                number: str | None,
                *,
                section: bool,
                before_twips: int = 0,
            ) -> Any:
                para = etree.Element(qn("p"))
                para.append(make_toc_ppr(section, before_twips=before_twips))
                anchor = None if section else find_or_create_target_bookmark(label)
                para.append(make_run(label, section=section))
                if number is not None:
                    para.append(make_run(tab=True))
                    if anchor:
                        para.append(make_field_run(field_char_type="begin", dirty=True))
                        para.append(
                            make_field_run(instruction=f" PAGEREF {anchor} \\h ")
                        )
                        para.append(make_field_run(field_char_type="separate"))
                        para.append(make_run(number))
                        para.append(make_field_run(field_char_type="end"))
                    else:
                        para.append(make_run(number))
                return para

            def make_page_break_paragraph() -> Any:
                para = etree.Element(qn("p"))
                run = etree.SubElement(para, qn("r"))
                br = etree.SubElement(run, qn("br"))
                br.set(qn("type"), "page")
                return para

            toc_content = toc_sdt.find(qn("sdtContent"))
            if toc_content is None:
                return False
            reviewed_section_break = None
            for child in toc_content:
                if child.xpath(".//w:sectPr", namespaces=ns):
                    reviewed_section_break = etree.Element(qn("p"))
                    p_pr = child.find(qn("pPr"))
                    if p_pr is not None:
                        reviewed_section_break.append(copy.deepcopy(p_pr))
                    break
            # LibreOffice round-trips can pull the body blocks that follow the
            # section boundary (the "第一部分：基本信息" heading box and the
            # "患者信息" label) into the TOC control. They are body content, not
            # TOC rows: move everything after the section-break child back out
            # after the control before rebuilding it.
            children = list(toc_content)
            boundary_index = next(
                (
                    index
                    for index, child in enumerate(children)
                    if child.xpath(".//w:sectPr", namespaces=ns)
                ),
                None,
            )
            if boundary_index is not None:
                anchor = toc_sdt
                for child in children[boundary_index + 1 :]:
                    toc_content.remove(child)
                    anchor.addnext(child)
                    anchor = child
            for child in list(toc_content):
                toc_content.remove(child)

            static_count = 0
            first_visible_toc_entry = True
            for section_label, item_labels in toc_groups:
                present_items = [
                    label
                    for label in item_labels
                    if normalize_label(label) in normalized_numbers
                ]
                if not present_items:
                    continue
                toc_content.append(
                    make_toc_paragraph(
                        section_label,
                        None,
                        section=True,
                        before_twips=(
                            content_top_padding_twips if first_visible_toc_entry else 0
                        ),
                    )
                )
                first_visible_toc_entry = False
                static_count += 1
                for label in present_items:
                    number = normalized_numbers[normalize_label(label)]
                    toc_content.append(make_toc_paragraph(label, number, section=False))
                    static_count += 1

            if not static_count:
                return False

            # The reviewed Word TOC keeps its next-section boundary inside the
            # SDT content. Rebuilding the SDT without restoring it lets
            # "第一部分：基本信息" flow onto the TOC page, crosses the vertical
            # decoration line, and makes footer page numbers count the TOC
            # itself. Preserve that boundary instead of replacing it with a
            # plain page break; only fall back to a page break for synthetic
            # test templates that do not carry section properties.
            if reviewed_section_break is not None:
                toc_content.append(reviewed_section_break)
            elif not has_external_section_break:
                toc_content.append(make_page_break_paragraph())

            patched_xml = etree.tostring(
                root,
                xml_declaration=True,
                encoding="UTF-8",
                standalone="yes",
            )

            fd, tmp_name = tempfile.mkstemp(
                suffix=".docx",
                prefix=f"{src.stem}_toc_",
                dir=str(src.parent),
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                with ZipFile(tmp_path, "w", ZIP_DEFLATED) as zout:
                    for item in zin.infolist():
                        if item.filename == "word/document.xml":
                            data = patched_xml
                        else:
                            data = zin.read(item.filename)
                        zout.writestr(item, data)
                shutil.move(str(tmp_path), str(src))
                self._set_update_fields(str(src))
            finally:
                if tmp_path.exists():
                    tmp_path.unlink()

        return True

    def _remove_update_fields_setting(self, settings_xml: bytes) -> bytes:
        """Disable automatic field refresh after static TOC page numbers are written."""
        try:
            from lxml import etree
        except Exception:
            return settings_xml

        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        root = etree.fromstring(settings_xml)
        changed = False
        for elem in root.xpath(".//w:updateFields", namespaces=ns):
            parent = elem.getparent()
            if parent is not None:
                parent.remove(elem)
                changed = True
        if not changed:
            return settings_xml
        return etree.tostring(
            root,
            xml_declaration=True,
            encoding="UTF-8",
            standalone="yes",
        )

    def _stabilize_pdf_layout_probe_settings(self, settings_xml: bytes) -> bytes:
        """Remove settings that make a disposable headless PDF probe unstable.

        ``usePrinterMetrics`` remains valuable in the delivered Word document,
        but headless LibreOffice on macOS can select different printer metrics
        across identical conversions.  The resulting one-page oscillation is
        a probe artifact, not a document change.  PDF probes therefore use
        LibreOffice's printer-independent layout while the delivery keeps the
        original Word compatibility contract.
        """
        settings_xml = self._remove_update_fields_setting(settings_xml)
        try:
            from lxml import etree
        except Exception:
            return settings_xml

        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        root = etree.fromstring(settings_xml)
        changed = False
        for elem in root.xpath(".//w:usePrinterMetrics", namespaces=ns):
            parent = elem.getparent()
            if parent is not None:
                parent.remove(elem)
                changed = True
        if not changed:
            return settings_xml
        return etree.tostring(
            root,
            xml_declaration=True,
            encoding="UTF-8",
            standalone="yes",
        )

    def _freeze_fields_for_pdf_layout_probe(self, file_path: str) -> None:
        """Freeze cached fields in the disposable DOCX used by the PDF probe.

        LibreOffice refreshes dirty ``PAGEREF`` fields while opening a DOCX,
        and its headless macOS printer metrics are not stable.  During TOC
        convergence either behavior can replace or shift the layout we are
        trying to measure.  The probe copy therefore removes automatic field
        refresh and ``usePrinterMetrics``, clears dirty flags and locks
        field-begin nodes.  It also pins explicit and theme CJK fonts so old
        families such as ``幼圆`` cannot select a different fallback face on
        each LibreOffice cold start.  This helper is deliberately called only
        for a temporary copy; the delivered report keeps dirty,
        reader-refreshable fields, reviewed font names and Word-compatible
        printer metrics.
        """
        import shutil
        from zipfile import ZIP_DEFLATED, ZipFile

        try:
            from lxml import etree
        except Exception as exc:
            raise RuntimeError("目录 PDF 探针无法冻结域：缺少 lxml") from exc

        word_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        ns = {"w": word_ns}
        source = Path(file_path)
        fd, tmp_name = tempfile.mkstemp(
            suffix=".docx",
            prefix=f"{source.stem}_field_probe_",
            dir=str(source.parent),
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with (
                ZipFile(source, "r") as zin,
                ZipFile(tmp_path, "w", compression=ZIP_DEFLATED) as zout,
            ):
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == "word/settings.xml":
                        data = self._stabilize_pdf_layout_probe_settings(data)
                    elif item.filename == "word/document.xml":
                        root = etree.fromstring(data)
                        for field_char in root.xpath(".//w:fldChar", namespaces=ns):
                            field_char.attrib.pop(f"{{{word_ns}}}dirty", None)
                        for field_begin in root.xpath(
                            './/w:fldChar[@w:fldCharType="begin"]',
                            namespaces=ns,
                        ):
                            field_begin.set(f"{{{word_ns}}}fldLock", "true")
                        data = etree.tostring(
                            root,
                            xml_declaration=True,
                            encoding="UTF-8",
                            standalone="yes",
                        )
                    zout.writestr(item, data)
            shutil.move(str(tmp_path), str(source))
        finally:
            if tmp_path.exists():
                tmp_path.unlink()
        stabilize_docx_fonts_for_libreoffice_render(
            source,
            require_available=False,
        )

    def _detect_toc_page_numbers_from_pdf_layout(
        self,
        *,
        file_path: str,
        soffice: str,
        pdftotext: str,
        pdfinfo: str,
    ) -> dict[str, int]:
        """Render DOCX to PDF and infer report-page numbers for TOC entries."""
        import re
        import shutil
        import subprocess
        import tempfile

        toc_entries: list[tuple[str, tuple[str, ...]]] = [
            ("患者及样本信息", ("第一部分：基本信息患者信息", "患者信息样本信息")),
            ("检测内容", ("第一部分：基本信息患者信息", "检测内容")),
            ("检测结果小结", ("1.检测结果小结",)),
            ("靶向药物相关检测结果", ("2.靶向药物相关检测结果",)),
            ("免疫治疗疗效评估", ("3.免疫治疗疗效评估",)),
            ("化疗药物相关检测结果", ("4.化疗药物相关检测结果",)),
            ("临床常用化疗药物评估及解析", ("4.临床常用化疗药物评估及解析",)),
            ("检测结果说明", ("4.检测结果说明", "5.检测结果说明", "检测结果说明")),
            ("本部分未启用", ("本项目肺癌专属知识当前未启用",)),
            ("基因变异解析", ("1.基因变异解析", "基因变异说明")),
            ("靶向药物/免疫用药提示解析", ("靶向药物/免疫用药提示解析",)),
            ("阅读说明", ("3.阅读说明",)),
            ("常见问题解答", ("1.常见问题解答",)),
            ("肺癌诊疗知识", ("2.肺癌诊疗知识",)),
            ("结直肠癌诊疗知识", ("2.结直肠癌诊疗知识",)),
            ("癌症相关信号通路", ("3.癌症相关信号通路",)),
            ("基因检测列表", ("4.基因检测列表", "GeneListforMLseq")),
            ("参考文献", ("5.参考文献",)),
        ]

        def normalize(text: str) -> str:
            return re.sub(r"\s+", "", text or "")

        with tempfile.TemporaryDirectory(prefix="reportgen_pdf_") as tmp_dir:
            tmp_dir_path = Path(tmp_dir)
            input_dir = tmp_dir_path / "input"
            output_dir = tmp_dir_path / "output"
            profile_dir = tmp_dir_path / "lo_profile"
            input_dir.mkdir(parents=True, exist_ok=True)
            output_dir.mkdir(parents=True, exist_ok=True)
            profile_dir.mkdir(parents=True, exist_ok=True)
            tmp_input = input_dir / "input.docx"
            shutil.copy2(file_path, tmp_input)
            self._freeze_fields_for_pdf_layout_probe(str(tmp_input))

            pdf_path = output_dir / "input.pdf"
            # Prefer the persistent UNO listener (same deterministic profile,
            # same engine): the pagination probe runs 2+ times per report and
            # each cold ``--convert-to`` start costs 10-30 s on a loaded host.
            from reportgen.utils.uno_pdf import convert_docx_to_pdf_via_listener

            converted_via_listener = convert_docx_to_pdf_via_listener(
                tmp_input,
                pdf_path,
                timeout_seconds=180,
            )
            if not converted_via_listener:
                initialize_libreoffice_profile(profile_dir, require_available=True)
                cmd = [
                    soffice,
                    f"-env:UserInstallation={profile_dir.as_uri()}",
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--nolockcheck",
                    "--nofirststartwizard",
                    "--norestore",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(output_dir),
                    str(tmp_input),
                ]
                try:
                    subprocess.run(
                        cmd,
                        check=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        timeout=180,
                    )
                except Exception as exc:
                    self.logger.debug(
                        "目录页码 PDF 渲染失败，跳过静态写回", error=str(exc)
                    )
                    return {}

            if not pdf_path.exists():
                return {}

            try:
                info = subprocess.run(
                    [pdfinfo, str(pdf_path)],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=30,
                ).stdout
                match = re.search(r"^Pages:\s+(\d+)", info, flags=re.MULTILINE)
                page_count = int(match.group(1)) if match else 0
            except Exception:
                page_count = 0
            if page_count <= 0:
                return {}

            page_texts: dict[int, str] = {}
            normalized_pages: dict[int, str] = {}
            # One whole-document pdftotext call: pages arrive separated by
            # form feeds (\f). The previous per-page -f/-l loop spawned one
            # subprocess per page (85+ per probe) which dominated probe time
            # on loaded hosts. Output parity: pdftotext emits the identical
            # -layout text per page either way.
            whole_text: str | None = None
            try:
                whole_text = subprocess.run(
                    [pdftotext, "-layout", str(pdf_path), "-"],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=120,
                ).stdout
            except Exception:
                whole_text = None

            split_pages: list[str] | None = None
            if whole_text is not None:
                candidate = whole_text.split("\f")
                # pdftotext terminates every page with \f, so a full read
                # yields page_count chunks plus one trailing empty chunk.
                if candidate and candidate[-1].strip() == "":
                    candidate = candidate[:-1]
                if len(candidate) == page_count:
                    split_pages = candidate

            if split_pages is not None:
                for page, text in enumerate(split_pages, start=1):
                    page_texts[page] = text
                    normalized_pages[page] = normalize(text)
            else:
                # Fallback: page-count mismatch or whole-read failure; keep the
                # authoritative per-page extraction.
                for page in range(1, page_count + 1):
                    try:
                        text = subprocess.run(
                            [
                                pdftotext,
                                "-layout",
                                "-f",
                                str(page),
                                "-l",
                                str(page),
                                str(pdf_path),
                                "-",
                            ],
                            check=True,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            timeout=30,
                        ).stdout
                    except Exception:
                        text = ""
                    page_texts[page] = text
                    normalized_pages[page] = normalize(text)

        report_page_numbers = {
            page: number
            for page, text in page_texts.items()
            if (number := self._extract_pdf_footer_page_number(text)) is not None
        }

        toc_page = next(
            (
                page
                for page, text in normalized_pages.items()
                if "目录" in text and "第一部分" in text and "参考文献" in text
            ),
            None,
        )
        if toc_page is None:
            return {}

        content_start = next(
            (
                page
                for page in range(toc_page + 1, page_count + 1)
                if "患者信息" in normalized_pages.get(page, "")
                and "检测内容" in normalized_pages.get(page, "")
            ),
            None,
        )
        if content_start is None:
            content_start = toc_page + 1

        page_numbers: dict[str, int] = {}
        for label, needles in toc_entries:
            found_page = None
            if label == "基因变异解析":
                # A summary or a running label can mention the gene section
                # before its heading. Only fall back to legacy body markers
                # when there is no standalone heading in the entire report.
                found_page = next((
                    page for page in range(content_start, page_count + 1)
                    if any(re.fullmatch(r"(?:1[.．、])?基因变异解析", normalize(line))
                           for line in page_texts[page].splitlines())
                ), None)
            for page in range(content_start, page_count + 1):
                if found_page is not None:
                    break
                page_text = normalized_pages.get(page, "")
                if any(normalize(needle) in page_text for needle in needles):
                    found_page = page
                    break
            if found_page is not None:
                page_numbers[label] = report_page_numbers.get(
                    found_page, found_page - content_start + 1
                )

        return page_numbers

    @staticmethod
    def _extract_pdf_footer_page_number(page_text: str) -> int | None:
        """Return the visible report-page footer number from one PDF text page."""
        import re

        lines = [
            line.strip() for line in (page_text or "").splitlines() if line.strip()
        ]
        for text in reversed(lines[-12:]):
            if re.fullmatch(r"\d{1,3}", text):
                return int(text)
        return None

    def _apply_gene_list_table_borders(
        self, doc: Any, context: dict | None = None
    ) -> int:
        """Apply explicit gene-list borders to an already loaded document."""
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        changed = 0
        content_cfg = self._report_content_config(context)
        style_cfg = content_cfg.get("gene_list_table_style")
        style_cfg = style_cfg if isinstance(style_cfg, dict) else {}
        border_color = self._hex_color_config(style_cfg.get("border_color"), "BEBEBE")
        border_size = self._int_text_config(style_cfg.get("border_size"), "4")

        for table in doc.tables:
            if not table.rows:
                continue
            header_text = " ".join(cell.text for cell in table.rows[0].cells)
            if (
                "Gene List for MLseq" not in header_text
                and "基因检测列表" not in header_text
            ):
                continue

            # The reviewed layout requires a visible outer frame and internal
            # grid. Do not rely on a named Word table style: template edits or
            # LibreOffice round-trips can drop that style while preserving the
            # table content.
            tbl_pr = table._tbl.tblPr
            borders = tbl_pr.find(qn("w:tblBorders"))
            if borders is None:
                borders = OxmlElement("w:tblBorders")
                tbl_pr.append(borders)
                changed += 1
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
                border = borders.find(qn(f"w:{edge}"))
                if border is None:
                    border = OxmlElement(f"w:{edge}")
                    borders.append(border)
                    changed += 1
                values = {
                    qn("w:val"): "single",
                    qn("w:sz"): border_size,
                    qn("w:space"): "0",
                    qn("w:color"): border_color,
                }
                for attr, value in values.items():
                    if border.get(attr) != value:
                        border.set(attr, value)
                        changed += 1

        return changed

    def _restore_gene_list_table_borders(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Restore borders lost during a native Word/LibreOffice refresh."""
        doc = Document(file_path)
        changed = self._apply_gene_list_table_borders(doc, context)
        if changed:
            doc.save(file_path)
            self.logger.debug("已恢复基因检测列表边框", changes=changed)

    def _compact_gene_list_tables(
        self, file_path: str, context: dict | None = None
    ) -> None:
        """Align static gene-list tables with the reviewed report layout."""
        from docx.enum.table import WD_ROW_HEIGHT_RULE
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml.ns import qn
        from docx.shared import Cm, Pt, Twips

        doc = Document(file_path)
        changed = self._apply_gene_list_table_borders(doc, context)
        content_cfg = self._report_content_config(context)
        legacy_style_cfg = content_cfg.get("gene_list_table_style")
        style_cfg = dict(legacy_style_cfg) if isinstance(legacy_style_cfg, dict) else {}
        # New panels own their layout tokens in rules/style.yaml. Preserve the
        # legacy report_content fallback for CRC, then let the active Panel
        # override only the gene-list values it explicitly declares.
        style_cfg.update(self._panel_style_config(context, "gene_list_table"))
        labels = style_cfg.get("display_labels") or {}
        if any(not symbol or symbol.upper() != label.upper() for symbol, label in labels.items()):
            raise ValueError("基因清单显示名只能调整大小写")
        row_heights = style_cfg.get("row_heights_twips") or {}
        row_height_cm = self._float_config(style_cfg.get("row_height_cm"), 0.88)
        header_row_height_cm = self._float_config(
            style_cfg.get("header_row_height_cm"),
            row_height_cm,
        )
        row_height_rule = (
            str(style_cfg.get("row_height_rule") or "at_least").strip().lower()
        )
        resolved_height_rule = (
            WD_ROW_HEIGHT_RULE.EXACTLY
            if row_height_rule in {"exact", "exactly"}
            else WD_ROW_HEIGHT_RULE.AT_LEAST
        )
        header_font_size = self._float_config(style_cfg.get("header_font_size"), 14.0)
        body_font_size = self._float_config(style_cfg.get("body_font_size"), 10.5)
        w_br = qn("w:br")
        w_type = qn("w:type")
        w_last_rendered_page_break = qn("w:lastRenderedPageBreak")

        for table in doc.tables:
            if not table.rows:
                continue
            header_text = " ".join(cell.text for cell in table.rows[0].cells)
            if (
                "Gene List for MLseq" not in header_text
                and "基因检测列表" not in header_text
            ):
                continue

            seen_title_paragraphs: set[int] = set()
            for row_idx, row in enumerate(table.rows):
                row.height_rule = resolved_height_rule
                row.height = (
                    Twips(row_heights[row_idx]) if row_idx in row_heights
                    else Cm(header_row_height_cm if row_idx == 0 else row_height_cm)
                )
                for cell in row.cells:
                    if row_idx and labels and cell.text.strip() in labels:
                        label = labels[cell.text.strip()]
                        # Keep formatting and bookmark boundaries when Word splits a symbol.
                        offset = 0
                        for node in cell._tc.iter(qn("w:t")):
                            word = (node.text or "").strip()
                            if word:
                                end = offset + len(word)
                                node.text = node.text.replace(word, label[offset:end])
                                offset = end
                    for paragraph in cell.paragraphs:
                        # The legacy merged title row carries an embedded page
                        # break in some templates. Section pagination is owned
                        # by the preceding exact heading's pageBreakBefore;
                        # retaining this second break can split the 358-gene
                        # table or leave its final row on an otherwise empty
                        # page. Merged cells expose the same paragraph multiple
                        # times, hence the identity guard.
                        paragraph_marker = id(paragraph._p)
                        if (
                            row_idx == 0
                            and paragraph_marker not in seen_title_paragraphs
                        ):
                            seen_title_paragraphs.add(paragraph_marker)
                            for node in list(paragraph._p.iter()):
                                if node.tag == w_br and node.get(w_type) == "page":
                                    parent = node.getparent()
                                    if parent is not None:
                                        parent.remove(node)
                                        changed += 1
                                elif node.tag == w_last_rendered_page_break:
                                    parent = node.getparent()
                                    if parent is not None:
                                        parent.remove(node)
                                        changed += 1
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        paragraph.paragraph_format.space_before = Pt(0)
                        paragraph.paragraph_format.space_after = Pt(0)
                        paragraph.paragraph_format.line_spacing = 1.0
                        for run in paragraph.runs:
                            run.font.size = Pt(
                                body_font_size if row_idx else header_font_size
                            )
                            run.font.underline = False
                            # 表体（基因格）统一不加粗——模板把首列基因加粗了，
                            # 正确版应与其它列一致（仅标题行 row 0 保持原样）。
                            if row_idx:
                                run.font.bold = False
                changed += 1

        if changed:
            doc.save(file_path)
            self.logger.debug("已对齐基因检测列表样式", rows=changed)

    def _normalize_quality_control_tables(self, file_path: str) -> None:
        """Prevent template-inherited underlines in the quality-control table."""
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Pt

        doc = Document(file_path)
        changed = 0
        for table in doc.tables:
            if not table.rows:
                continue
            header_text = " ".join(cell.text.strip() for cell in table.rows[0].cells)
            if "质控项" not in header_text or "质控结果" not in header_text:
                continue
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        paragraph.paragraph_format.space_before = Pt(0)
                        paragraph.paragraph_format.space_after = Pt(0)
                        for run in paragraph.runs:
                            run.font.underline = False
                            changed += 1

        if changed:
            doc.save(file_path)
            self.logger.debug("已修复质控表下划线继承", runs=changed)

    def _remove_trailing_hla_table(self, file_path: str) -> None:
        """移除文档尾部孤立的 HLA 表格。"""
        doc = Document(file_path)
        if not doc.tables:
            return

        last_table = doc.tables[-1]
        first_row_text = (
            " ".join(cell.text.strip() for cell in last_table.rows[0].cells)
            if last_table.rows
            else ""
        )
        if "HLA位点" not in first_row_text:
            return

        last_table._tbl.getparent().remove(last_table._tbl)
        doc.save(file_path)
        self.logger.debug("已移除文档尾部HLA表格")

    def _set_update_fields(self, file_path: str) -> None:
        """设置 docx 的 updateFields 属性，让 Word 打开时自动刷新目录/页码域。"""
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        settings = doc.settings.element

        # 添加 <w:updateFields w:val="true"/>
        update_fields = settings.find(qn("w:updateFields"))
        if update_fields is None:
            update_fields = OxmlElement("w:updateFields")
            settings.append(update_fields)
        update_fields.set(qn("w:val"), "true")

        doc.save(file_path)
        self.logger.debug("已设置 updateFields=true，Word 打开时将刷新目录")

    def _set_word_compat_pagination(self, file_path: str) -> None:
        """写入 Word 兼容分页标志，使 LibreOffice 的分页贴近 Word/WPS。

        LibreOffice 默认把内容压进比 Word 更少的页里。开启
        ``usePrinterMetrics`` 与
        ``doNotUseHTMLParagraphAutoSpacing`` 这两个 Word 兼容标志后，
        LibreOffice 的缓存排版会更接近 Word；打开文档后的精确页码仍由
        ``PAGEREF`` 按读者当前版式重算。这两个标志在 Word 中本就是默认行为，
        因此保留在交付的 docx 里是安全的。
        """
        from docx.oxml import OxmlElement
        from docx.oxml.ns import qn

        doc = Document(file_path)
        settings = doc.settings.element
        compat = settings.find(qn("w:compat"))
        if compat is None:
            compat = OxmlElement("w:compat")
            settings.append(compat)
        # 旧式兼容标志在 schema 中必须位于 <w:compatSetting> 之前。
        first_setting = compat.find(qn("w:compatSetting"))
        for tag in ("w:usePrinterMetrics", "w:doNotUseHTMLParagraphAutoSpacing"):
            if compat.find(qn(tag)) is None:
                element = OxmlElement(tag)
                if first_setting is not None:
                    first_setting.addprevious(element)
                else:
                    compat.append(element)
        doc.save(file_path)
        self.logger.debug(
            "已写入 Word 兼容分页标志(usePrinterMetrics)，目录页码将贴近 Word"
        )

    def _refresh_fields_with_native_engine(self, file_path: str) -> None:
        """优先使用可用的原生排版引擎刷新目录/页码域。"""
        import os
        import sys

        if not self._document_contains_toc(file_path):
            self.logger.debug("文档不包含 TOC 域，跳过目录刷新", output=file_path)
            return

        if sys.platform.startswith("linux"):
            self._refresh_fields_with_libreoffice(file_path)
            return

        if sys.platform == "darwin":
            use_word = (
                str(os.environ.get("REPORTGEN_REFRESH_WITH_WORD") or "").strip().lower()
            )
            if use_word in {"1", "true", "yes", "y", "on"}:
                try:
                    self._refresh_fields_with_word_macos(file_path)
                    return
                except Exception as exc:
                    self.logger.debug(
                        "Word 刷新目录失败，尝试回退",
                        output=file_path,
                        error=str(exc),
                    )
            # Word opened via AppleScript often triggers macOS sandbox prompts
            # for files on external volumes. LibreOffice is the non-interactive
            # default; Word refresh remains opt-in through REPORTGEN_REFRESH_WITH_WORD.
            self._refresh_fields_with_libreoffice(file_path)
            return

        self._refresh_fields_with_libreoffice(file_path)

    def _document_contains_toc(self, file_path: str) -> bool:
        """检查 docx 是否包含 TOC 域。"""
        from zipfile import ZipFile

        try:
            with ZipFile(file_path, "r") as zf:
                document_xml = zf.read("word/document.xml").decode("utf-8", "ignore")
        except Exception as exc:
            raise RuntimeError(f"读取文档目录域失败: {exc}") from exc

        return "TOC" in document_xml

    def _document_contains_toc_or_static_toc(self, file_path: str) -> bool:
        """Check whether a docx has a Word TOC field or ReportGen TOC rows."""
        from zipfile import ZipFile

        try:
            with ZipFile(file_path, "r") as zf:
                document_xml = zf.read("word/document.xml").decode("utf-8", "ignore")
        except Exception as exc:
            raise RuntimeError(f"读取文档目录域失败: {exc}") from exc

        if "TOC" in document_xml:
            return True
        # ReportGen rebuilds individual PAGEREF rows rather than a monolithic TOC
        # field, so retain the reviewed part-section marker fallback.
        return (
            "第一部分" in document_xml
            and "第四部分" in document_xml
            and "参考文献" in document_xml
        )

    def _refresh_fields_with_word_macos(self, file_path: str) -> None:
        """使用 macOS 上的 Microsoft Word 最佳努力刷新目录和页码域。"""
        import shutil
        import subprocess

        osascript = shutil.which("osascript")
        word_app = Path("/Applications/Microsoft Word.app")
        if not osascript or not word_app.exists():
            raise RuntimeError("未找到 Microsoft Word 或 osascript")

        script_lines = [
            'tell application "Microsoft Word"',
            "set display alerts to alerts none",
            "set wasRunning to running",
            "set preDocCount to count of documents",
            "set visible to false",
            f'open file name "{file_path}"',
            "delay 4",
            "try",
            "repeat with tocRef in (tables of contents of document 1)",
            "update tocRef",
            "update page numbers tocRef",
            "end repeat",
            "end try",
            "try",
            "save document 1",
            "end try",
            "delay 1",
            "set remainingDocs to 0",
            "try",
            "set remainingDocs to count of documents",
            "end try",
            "if (wasRunning is false) and (preDocCount = 0) and (remainingDocs = 0) then",
            "try",
            "quit saving no",
            "end try",
            "end if",
            "return remainingDocs",
            "end tell",
        ]
        command = [osascript, "-l", "AppleScript"]
        for line in script_lines:
            command.extend(["-e", line])

        try:
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=self.WORD_REFRESH_TIMEOUT_SECONDS,
                check=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                "Microsoft Word 刷新目录超时"
                f"（{self.WORD_REFRESH_TIMEOUT_SECONDS}秒），"
                "可能缺少 Apple Events 授权或 Word 首次启动未完成"
            ) from exc
        self.logger.debug(
            "已执行 Microsoft Word 目录刷新流程",
            output=file_path,
            log=result.stdout.strip(),
        )

    def _refresh_fields_with_libreoffice(self, file_path: str) -> None:
        """使用 LibreOffice 最佳努力刷新目录/页码域。

        仅在系统存在 `soffice`/`libreoffice` 且文档中包含 TOC 域时执行。
        失败时抛异常，由上层降级回 `updateFields=true`。
        """
        import shutil

        soffice = shutil.which("soffice") or shutil.which("libreoffice")
        if not soffice:
            self.logger.debug("未找到 LibreOffice 二进制", output=file_path)
            raise RuntimeError("未找到 LibreOffice，目录页码仅保留 updateFields 兜底")

        if not self._document_contains_toc(file_path):
            self.logger.debug(
                "文档不包含 TOC 域，跳过 LibreOffice 目录刷新", output=file_path
            )
            return

        try:
            self._refresh_fields_with_libreoffice_uno(file_path, soffice)
            return
        except Exception as exc:
            self.logger.debug(
                "LibreOffice UNO 刷新失败，回退 convert-to 路径",
                output=file_path,
                error=str(exc),
            )

        self._refresh_fields_with_libreoffice_convert(file_path, soffice)

    def _refresh_fields_with_libreoffice_uno(
        self, file_path: str, soffice: str
    ) -> None:
        """通过 LibreOffice UNO 显式更新目录索引并重新保存 docx。

        如果环境变量 ``REPORTGEN_LO_LISTENER_PORT`` 已设(由 web 端 lifespan
        启动的常驻 LibreOffice listener 注入),则跳过每次的 ``soffice`` 冷启
        和 socket port 探测,直接连那个常驻端口 —— 每次 refresh 大约省 5–8 秒。
        """
        import contextlib
        import os
        import shutil
        import socket
        import subprocess
        import tempfile
        import textwrap

        python_candidates = [
            Path("/usr/bin/python3"),
            Path(shutil.which("python3") or ""),
        ]
        uno_python = None
        for candidate in python_candidates:
            if not candidate or not str(candidate):
                continue
            if not candidate.exists():
                continue
            probe = subprocess.run(
                [str(candidate), "-c", "import uno"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if probe.returncode == 0:
                uno_python = str(candidate)
                break
        if not uno_python:
            raise RuntimeError("未找到支持 python3-uno 的系统 Python")

        persistent_port_raw = os.environ.get("REPORTGEN_LO_LISTENER_PORT", "")
        persistent_port = (
            int(persistent_port_raw) if persistent_port_raw.isdigit() else None
        )

        with (
            tempfile.TemporaryDirectory(prefix="reportgen_lo_") as tmp_dir,
            contextlib.ExitStack() as stack,
        ):
            input_dir = Path(tmp_dir) / "input"
            output_dir = Path(tmp_dir) / "output"
            input_dir.mkdir(parents=True, exist_ok=True)
            output_dir.mkdir(parents=True, exist_ok=True)

            tmp_input = input_dir / "input.docx"
            refreshed = output_dir / "refreshed.docx"
            shutil.copy2(file_path, tmp_input)

            if persistent_port is not None:
                port = persistent_port
                profile_dir = None
                lock_path = Path(
                    os.environ.get(
                        "REPORTGEN_LO_LOCK_FILE",
                        "/tmp/reportgen_lo_listener.lock",
                    )
                )
                stack.enter_context(exclusive_file_lock(lock_path))
            else:
                profile_dir = stack.enter_context(
                    tempfile.TemporaryDirectory(prefix="reportgen_lo_profile_")
                )
                initialize_libreoffice_profile(
                    Path(profile_dir), require_available=True
                )
                probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                probe_sock.bind(("127.0.0.1", 0))
                port = probe_sock.getsockname()[1]
                probe_sock.close()

            uno_script = Path(tmp_dir) / "refresh_with_uno.py"
            uno_script.write_text(
                textwrap.dedent(
                    """
                    import sys
                    import time
                    import uno
                    from com.sun.star.beans import PropertyValue

                    def prop(name, value):
                        item = PropertyValue()
                        item.Name = name
                        item.Value = value
                        return item

                    input_path, output_path, port = sys.argv[1], sys.argv[2], sys.argv[3]
                    local_ctx = uno.getComponentContext()
                    resolver = local_ctx.ServiceManager.createInstanceWithContext(
                        "com.sun.star.bridge.UnoUrlResolver",
                        local_ctx,
                    )

                    ctx = None
                    last_error = None
                    deadline = time.time() + 30
                    while time.time() < deadline:
                        try:
                            ctx = resolver.resolve(
                                f"uno:socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext"
                            )
                            break
                        except Exception as exc:
                            last_error = exc
                            time.sleep(0.5)

                    if ctx is None:
                        raise RuntimeError(f"UNO 连接失败: {last_error}")

                    desktop = ctx.ServiceManager.createInstanceWithContext(
                        "com.sun.star.frame.Desktop",
                        ctx,
                    )
                    load_props = (
                        prop("Hidden", True),
                        prop("ReadOnly", False),
                        prop("UpdateDocMode", 1),
                    )
                    doc = desktop.loadComponentFromURL(
                        uno.systemPathToFileUrl(input_path),
                        "_blank",
                        0,
                        load_props,
                    )
                    try:
                        doc.refresh()
                    except Exception:
                        pass
                    try:
                        doc.TextFields.refresh()
                    except Exception:
                        pass
                    try:
                        indexes = doc.getDocumentIndexes()
                        for idx in range(indexes.getCount()):
                            indexes.getByIndex(idx).update()
                    except Exception:
                        pass
                    time.sleep(1)
                    doc.storeAsURL(
                        uno.systemPathToFileUrl(output_path),
                        (prop("FilterName", "Office Open XML Text"),),
                    )
                    doc.close(True)
                    """
                ).strip(),
                encoding="utf-8",
            )

            listener = None
            if persistent_port is None:
                listener_cmd = [
                    soffice,
                    f"-env:UserInstallation=file://{Path(profile_dir).as_posix()}",
                    "--headless",
                    "--nologo",
                    "--nolockcheck",
                    "--nodefault",
                    f"--accept=socket,host=127.0.0.1,port={port};urp;StarOffice.ComponentContext",
                ]
                listener = subprocess.Popen(
                    listener_cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
            try:
                result = subprocess.run(
                    [
                        uno_python,
                        str(uno_script),
                        str(tmp_input),
                        str(refreshed),
                        str(port),
                    ],
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=180,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("LibreOffice 刷新目录超时") from exc
            except subprocess.CalledProcessError as exc:
                log = "\n".join(
                    part
                    for part in [(exc.stdout or "").strip(), (exc.stderr or "").strip()]
                    if part
                )
                raise RuntimeError(f"LibreOffice UNO 刷新失败: {log or exc}") from exc
            finally:
                if listener is not None:
                    listener.terminate()
                    try:
                        listener.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        listener.kill()
                        listener.wait(timeout=5)

            if not refreshed.exists():
                log = "\n".join(
                    part
                    for part in [
                        (result.stdout or "").strip(),
                        (result.stderr or "").strip(),
                    ]
                    if part
                )
                raise RuntimeError(f"LibreOffice UNO 未生成刷新后的文档: {log}")

            try:
                Document(refreshed)
            except Exception as exc:
                raise RuntimeError(f"LibreOffice UNO 生成的文档不可读: {exc}") from exc

            shutil.copy2(refreshed, file_path)
            log = "\n".join(
                part
                for part in [
                    (result.stdout or "").strip(),
                    (result.stderr or "").strip(),
                ]
                if part
            )
            self.logger.info(
                "已使用 LibreOffice 刷新目录/页码",
                output=file_path,
                engine=Path(soffice).name,
                log=log,
            )

    def _refresh_fields_with_libreoffice_convert(
        self, file_path: str, soffice: str
    ) -> None:
        """回退路径：通过 LibreOffice convert-to 重写 docx。"""
        import shutil
        import subprocess
        import tempfile

        with (
            tempfile.TemporaryDirectory(prefix="reportgen_lo_") as tmp_dir,
            tempfile.TemporaryDirectory(prefix="reportgen_lo_profile_") as profile_dir,
        ):
            input_dir = Path(tmp_dir) / "input"
            output_dir = Path(tmp_dir) / "output"
            input_dir.mkdir(parents=True, exist_ok=True)
            output_dir.mkdir(parents=True, exist_ok=True)
            initialize_libreoffice_profile(Path(profile_dir), require_available=True)

            tmp_input = input_dir / "input.docx"
            shutil.copy2(file_path, tmp_input)

            cmd = [
                soffice,
                f"-env:UserInstallation=file://{Path(profile_dir).as_posix()}",
                "--headless",
                "--nologo",
                "--nolockcheck",
                "--nodefault",
                "--convert-to",
                "docx:Office Open XML Text",
                "--outdir",
                str(output_dir),
                str(tmp_input),
            ]
            try:
                result = subprocess.run(
                    cmd,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=180,
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("LibreOffice convert-to 刷新目录超时") from exc
            except subprocess.CalledProcessError as exc:
                log = "\n".join(
                    part
                    for part in [(exc.stdout or "").strip(), (exc.stderr or "").strip()]
                    if part
                )
                raise RuntimeError(
                    f"LibreOffice convert-to 刷新目录失败: {log or exc}"
                ) from exc

            refreshed = output_dir / "input.docx"
            if not refreshed.exists():
                log = "\n".join(
                    part
                    for part in [
                        (result.stdout or "").strip(),
                        (result.stderr or "").strip(),
                    ]
                    if part
                )
                raise RuntimeError(f"LibreOffice convert-to 未生成刷新后的文档: {log}")

            try:
                Document(refreshed)
            except Exception as exc:
                raise RuntimeError(
                    f"LibreOffice convert-to 生成的文档不可读: {exc}"
                ) from exc

            shutil.copy2(refreshed, file_path)
            log = "\n".join(
                part
                for part in [
                    (result.stdout or "").strip(),
                    (result.stderr or "").strip(),
                ]
                if part
            )
            self.logger.info(
                "已使用 LibreOffice 刷新目录/页码",
                output=file_path,
                engine=Path(soffice).name,
                log=log,
            )
