# 报告生成、复核与交付验收

## 报告组如何使用

上传工作簿，确认项目、模板和补录内容。修改任一项，旧结果会从界面消失。页面用当前选择刷新预览。若任务提示版本发生变化，刷新后核对新结果。下载草稿不需要先审核。明确 QA 失败的文件仅允许有权限的人员下载排查稿。

审核人为当前版本登记“已审核”或“退回修改”。确认目录页码提示时要填写核对意见。批量审核一次覆盖全部文件，每份都有独立凭据。只有发布范围允许、内容和质控证据都有效、当前版本已审核，才允许标记已交付。仅供评审的产品即使已审核，下载仍带草稿标识。旧任务可查阅，缺少病例凭据的文件需重新生成并复核后才能正式交付。

反馈入口在任务列表。批量任务先选文件，再选择章节或输入表格及行号，填写实际、期望结果。可直接提交文字，也保留旧的附件入口。不要在测试库或 Git 中提交患者工作簿、原始反馈文件或含患者信息的截图。

## 哪些数据由哪一层负责

- 项目、模板和发布范围来自项目包。预览、同步与异步文件生成共用项目冲突判定、表单补录和附件归属校验。浏览器不再独立推导 TMB。生成复算后核对预览编号。未传编号的旧接口仍可生成草稿。
- 核心生成器先读工作簿，校验表名和列，再做映射、范围筛选、项目规则与标志物校验。CaseResult 冻结映射和规则执行后的结果。Word、摘要与 QA 使用副本，模板排版不得回写业务结果。预览、摘要、字段来源和 QA 保留同一版本编号。表单和原始数据按摘要值关联，不在版本记录额外保存整份原文。
- 检出集合、主报告集合、2.1 展示行、药物相关集合、药物或免疫相关并集分别记录。记录标识沿用基因、核酸变化和蛋白变化的既有匹配规则。总数沿用项目筛选后的检出记录口径，药物相关与第三部分按各自身份去重。一个变异关联多种药物不会按药物数量计数。
- 来源状态分别表达未提供、解析失败、模块未启用、规则未命中、明确阴性、数值零和有值。阴性必须有明确原始值。必检项缺失或无法解析时阻断生成。原有产品的医学阈值、用药规则和已审核正文保持原口径。
- 在 Word 最后一次写入后执行 QA。引用计数的模板必须能在成品中定位该计数，重复出现时逐处核对。交付重新读取每份 Word 和 QA，核对 SHA-256，并核对当前项目、模板、配置、规则及知识库版本。批次行不全、重复、失败，QA 缺失、矛盾、非排版风险或未知警告均阻止交付。指定金标对照时还需核对 Diff 和 Linux 全页视觉结果。
- 审核保存逐文件凭据及整批摘要。同任务的审核写入使用文件锁和原子替换。退回即撤销当前确认。文件、QA 或对照证据有变化时需重新审核。旧的强制下载参数没有正式交付权限。文件摘要用于发现版本不一致，不提供数字签名或防篡改存储能力。

## 兼容决策

肺癌 329、588 加 PD-L1 的历史模板 2.3 节都使用通用检测结果表。旧规则表声明为空，实际由共享代码补出 32 行。移除这个回退会让两份成品丢行。现将这 32 行作为原版展示定义保存在 588 的 guideline_tables.yaml 1.2.2 中。329 沿用原有显式继承关系。分别校验两个产品的可报告基因清单。小 Panel 构建器不复制此表。该调整没有扩大任何产品的临床发布范围。

历史配置文件仍可声明 CRC358Enhancer 作为兼容入口。运行时只有 CRC 358 和 301 使用该类。其他共用表格处理的产品加载自己的规则包，未声明的项目不能自动采用 CRC 规则。各产品已有的专用处理程序继续生效。

## 本轮复现的模板差异

| 触发条件 | 原因与处理 | 验证重点 |
| --- | --- | --- |
| 实体瘤 733 加 PD-L1 和 MSI，空表或长表 | 一句替代说明继承了旧章节的另起一页设置。将说明接在上一段后面，同步处理结构相同的两份 1350 草稿模板及构建脚本。 | 不改变原始母版和分节，保留下一章的起始位置。 |
| 卵巢癌 HRD 空表，实体瘤 66 加 PD-L1 | 主文献可能位于第 3、4、5 节。按完整标题定位主文献，从下一节开始保留附录或检测方法。空文献时允许后文接排。 | “参考文献：”等局部标注不触发整段替换。有引用的长报告与空表分别测试。 |
| 实体瘤 6、66、66 加 PD-L1 和肺癌 20 | 短模板采用不同的解读标题，找不到标题时原检查会回退至全文。构建时从解读占位符两侧提取标题，并写入项目的扫描范围。 | 同样的词放在固定附录中不会触发病例解读告警，放进实际解读段落仍然触发。固定内容的适用性另审。 |
| 肺癌 588 加 PD-L1 终版，长页眉、多条变异、长免疫说明或空的负相关药物小节 | 表格之后独立的分页段落可能占满一页。变异条数还会改变后续长表的可用空间。将分页放在指定标题上，长表从新页开始，空的负相关小节可与阅读说明同页。 | 保留“无。”，避免删除书签和分节。刷新目录后再次检查表格末行和页码。 |
| 肺癌 588 加 PD-L1 的复测脚本 | 旧脚本统一寻找药物列后缀。终版规则取消了这个后缀，模板要求整份报告带有“报告组评审候选稿（非临床交付）”。 | 按模板版本检查对应标记。禁用临床交付、跨癌种内容和 CNV 来源的检查各自独立。 |

### 如何解读一次验证

模板登记和样式校验覆盖当前项目清单。四类版式各选代表模板，分别验证空表与 36 条合成长表。每个扩展项目还验证单条输入和两份工作簿之间的数据隔离。这个范围不能证明每个历史模板版本的所有输入组合均已通过。

肺癌试运行脚本中的页渲染结果只说明版面是否符合工程检查。第三部分检出跨癌种历史叙述时，现有项目策略要求原文保留供评审，QA 记录告警，边界复测仍判为未通过。遇到此类问题应定位原有知识条目并按产品审核，不能通过改阈值、删词或更换测试样本消除告警。来源不完整的 CNV 输入也需单独核对。

## 复测清单

| 编号 | 重点 | 可重跑的测试或脚本 |
| --- | --- | --- |
| D01、D05 | 缺 QA、解析错误、失败、强制放行 | test_report_integrity.py 中的 test_d01_d05_missing_invalid_or_failed_qa |
| D02、D03 | 待审、退回、文件改变、规则改变、关键风险、排版意见 | test_report_integrity.py 中的审核、版本与提示测试 |
| D04、R01 | 签名后校验、切换模板、修改表单、预览与成品一致 | test_d04_r01_preview_final_word_and_qa_share_one_case、scripts/web_smoke.py |
| D06、D07 | 批次缺行、逐文件核对、试用和草稿状态 | test_d06_batch_reads_each_file、test_d07_review_only_even_after_review |
| R02 | 长短模板措辞、必填计数丢失、正文出现两个相反数值 | test_r02_required_summary_counts、test_drug_count_in_short_family_templates |
| R03 | 解析失败、空值、零、明确阴性、规则与模块状态 | test_r03_zero_is_neither_missing_nor_negative、test_failed_assay_read_is_not_silently_replaced_by_a_form_value |
| R04 | 变异归属、重复用药行、单独统计免疫并集 | test_r04_scope_and_variant_identity_for_multi_drug_rows、test_lung_small_panel_contract.py |
| R05 | 隔离规则、显式继承、两种有效空表 | test_r05_non_crc_package_cannot_inherit_crc、test_lung_section_23_has_own_rows_and_no_out_of_scope_genes、test_lung_input_fidelity.py |
| L01 | 空表、长表、长文本、图片、签名、目录与空白页 | test_template_family_edges.py、test_expansion_panels.py、test_lung_draft_document_qa.py、test_report_regression.py、scripts/validate_lung588_pilot_boundary_suite.py |
| F01 | 批次反馈、缺记录、跳过或重复不能关闭 | test_preview_file_and_feedback_evidence_for_batch、test_feedback_regression.py |

## 开发侧验证

在项目根目录使用安装了工程依赖的解释器。视觉检查需要 LibreOffice 和 PDF 页面工具。全页渲染对本机与目标环境分别留存结果。

```bash
export PYTHONPATH="$PWD:$PWD/backend"
export RG_WEB_UPSTREAM_ROOT="$PWD"
python -m pytest -q backend/tests/test_report_integrity.py backend/tests/test_feedback_regression.py
REPORTGEN_FAMILY_RENDER=all python -m pytest -q backend/tests/test_template_family_edges.py
python -m pytest -q backend/tests --junitxml=.work/regression.xml
(cd frontend && npm run lint && npm test && npm run build)
```

在 Linux 隔离工作区运行肺癌 588 的七份边界输入。逐份对照输出目录中的 `validation.json` 和对应的 `*.qa.json`。核对 `output_sha256` 后，再判断是病例内容、版式、图片还是模板版本标记未满足要求。

```bash
python scripts/validate_lung588_pilot_boundary_suite.py \
  --output-dir .work/lung588-boundary --require-visual --dpi 96
```

每条反馈在受控目录中保留原始记录。开发人员构造脱敏复现输入。在旧版和修复版分别运行 pytest 并保存 JUnit XML。指定测试使用 JUnit 中的 classname 和 name 组成。关闭命令只更改本地反馈元数据，保留测试标识与两个结果文件的摘要。用例是否确实对应反馈、是否覆盖相邻产品仍需开发人员确认。

```bash
python scripts/close_report_feedback.py "$META" --before "$OLD_XML" --after "$NEW_XML" \
  --regression "$REPRO" --control "$CONTROL" --neighbor "$ADJACENT"
```

本清单用于工程回归。历史终稿对照、当前受控病例核对、医学批准和生产发布分别登记。未完成临床验收的项目保持原有评审限制。
