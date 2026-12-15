# 肺癌 588 靶药关联与客户终版核对

2026 年 12 月 15 日

## 报告组如何核对

1. 在基准报告库按项目和病例编号登记该例的客户终版。已有启用基准时，常规生成会自动对比。临时检查可在任务详情选择正确报告 DOCX。只有另行通过脱敏契约校验的基准才能用于正式金标准模式。
2. 在预览或任务详情展开“核对来源”。未匹配可用规则的位点保留在小结。若基因、转录本及版本、核苷酸、蛋白变化和分级完全满足来源记录，会显示待审线索和待核对原因。这里展示的是文献核对入口，不改变 Word 药物列、相关位点数、商品名或治疗建议。
3. 在任务详情打开“报告对比”。先看靶药小结的终版和生成稿，再核对变化的位点、获益栏、慎用栏及等级。位点集合相同时会标明顺序发生变化的行号。商品名有差异时可展开两份清单，或下载对比摘要。旧版图片引用为 NULL 时会用临时副本继续核对文本，原始基准仍不通过完整性检查。
4. 查看综合质检。第三部分按每个项目的受限词及工作簿来源隔离，生成后独立复扫病例解析。隔离记录仍需复核。缺少对应终版时应记录未对比，不能将程序内部计数一致当作终版一致。

## 证据使用范围

肺癌 588 加 PD-L1 的小结及 2.1 详表完整显示获益和慎用栏中的药物，取消每格仅显示前五项的限制。商品名按表内实际出现的通用名匹配，组合用药分项核对。相同基因下，只有内容相同的相邻单元格才合并。核对时要分别检查转录本、药物列和商品名，不能只看总数。

| 来源 | 允许用途 | 限制 |
|---|---|---|
| [DailyMed GILOTRIF 第 1.1、14.1 节和表 6](https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=fd638e5e-8032-e7ca-0179-95e96ab5d387) | EGFR L861Q 待审资料索引 | 临床条件、本地适用范围、证据等级和二审均需确认 |
| [NCI-MATCH S1/S2](https://pubmed.ncbi.nlm.nih.gov/37053535/) | 核查 NF1 研究人群及结果 | 不将跨肿瘤研究当作该肺癌变异的直接用药依据 |
| [HRAS 头颈部鳞癌研究](https://pubmed.ncbi.nlm.nih.gov/33750196/) | 核查 HRAS 文献的癌种边界 | 不迁移至肺癌药物规则 |
| [NCI 药物词典](https://www.cancer.gov/publications/dictionaries/cancer-drug/def/tipifarnib)、[FDA 名称资料](https://www.fda.gov/drugs/drug-trials-snapshots/drug-trials-snapshots-gomekli) | 核对当前药物栏已出现名称的别名 | 名称不代表获批适应证。包含别名时使用中性标题 |

面板包中的 `review_only_associations` 仅用于定位待审来源。治疗规则另由 `targeted_drug_rules` 及临床条件约束。新增规则需明确癌种、转录本版本、位点与分级，核对病理、分期、线次、检测条件、证据出处和审核记录。回归时同时验证匹配、相邻位点、错误转录本、输入不全和不同癌种。禁止把客户截图的药物清单当作全基因默认值。

## 开发复测

Web 单例、批量和命令行的客户对比统一使用 1.1 格式。它保留 1.0 的六个检查项，并对靶药小结单独判定。历史金标准仍按原来签核的 1.0 格式核验所有稳定字段。历史偏差签核不适用于本次客户对比，不能让不一致的客户报告通过。

用两份 Word 直接比对，结果写到指定私有目录。命令返回非零时查看 `report_diff.json` 中的 `sections.targeted` 以及整体问题清单。报表和对照材料可能含患者信息，应留在授权的本地目录。

```sh
python -m reportgen.cli qa diff --reference "$REFERENCE_DOCX" --candidate "$GENERATED_DOCX" --output-dir "$PRIVATE_DIFF_DIR"
python -m pytest -q backend/tests/test_targeted_reference_diff.py backend/tests/test_reference_report_service.py backend/tests/test_lung588_feedback.py backend/tests/test_part3_cross_cancer_policy.py
```

仅有截图时可按日期和图号核对截图中看得见的数字及位点。该检查不能代替缺失的整份 Word 对比。六个肺癌项目的隔离策略见[历史知识适用范围](historical-knowledge-scope.md)。
