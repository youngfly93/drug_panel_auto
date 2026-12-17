# 肺癌 588 加 PD-L1 评审稿的来源与显示规则

2026-12-12

本次以报告组 12 月 9 日问题清单和 24 张对照图为依据。交接材料没有修改版 Word，版式沿用项目内已登记的 `lung_588_pdl1_final_v2`。模板文件保持原样。新增规则只支持评审，产品的临床放行状态保持阻断。

## 单份报告如何核对来源

1. 上传 NGS 工作簿，核对项目和送检编号。在“PD-L1 免疫组化”选择送样表，也可填入逐病例原始结果。选择送样表会把普通肺癌 588 切到同一基因数的加 PD-L1 项目。
2. 送样表须为 xlsx，包含送检编号、检测项目、PDL1检测结果。可另列抗体克隆号、实验室编号、报告日期。系统按送检编号和 PD-L1 项目跨工作表匹配一条记录，保留原始比较符、零值和未分层的阳性。仅移除编号的 MLJY- 前缀并统一字符形式。出现多条、未找到、主表编号冲突或手填结果冲突时停止生成。不要用姓名或表格顺序选人。
3. 在病例图片控件单独选择图片。图像沿用现有上传校验与用户绑定流程，上传期间暂停生成。更换主文件或修改已有样本编号会清除原图绑定。更换送样表会使旧预览失效。
4. 预览和任务详情的“核对来源”列出工作表序号、行号、抗体和评分。QA 的 `ihc_source` 保留工作簿摘要和导入字段。后台任务只保存匹配行所需字段和来源凭据，不保存整份多病例送样表。批量生成仍禁止跨病例共享 IHC 记录。
5. 2026 年 12 月 15 日修订后默认隔离待审历史解析。核对[知识适用范围和 CNV 来源](historical-knowledge-scope.md)。下载草稿后仍需看 QA 和正式交付阻断原因。

## 12 月截图核对记录

| 截图 | 处理和复测要点 |
| --- | --- |
| 1–6 | 封面姓名、编号和两项日期使用固定制表位，刷新目录后恢复四条横线。导读、致信和正文沿用登记模板。样本类型只在展示时把石蜡包埋组织简写为组织，保留组合样本的其余部分。 |
| 7–9 | Ⅰ、Ⅱ类位点在小结展示。未匹配的显示“--”并进入 `targeted_evidence_gaps`。药物计数只统计有获益或慎用药物的行。商品名从小结两个完整药物列匹配，药名与商品名均加粗。正文水印来自同包已校验的单色图样。 |
| 10–12 | 588 终版的固定参考表共 11 行。补充或调整 EGFR、ALK、ROS1、KRAS、ERBB2、MET+EGFR 和 NRG1。最后一列仍从检测数据产生。没有融合记录时保留来源提示。329 和 588 旧版保留原表。 |
| 13–15 | PD-L1 取本病例原始结果。HLA 小结、分型表共用评估值。化疗表取列表字段，避免重复引导语。 |
| 16–17 | 获益或慎用药物中含 A 级证据的行优先，同组延续按基因分组的频率排序。2.2 从固定表中按完整药名移除与上文重复的整行，后面的 PD-L1 药物介绍表独立保留。 |
| 18–20 | 检查历史 NCCN 2022 V3 和 CSCO 2022 固定版块、TMB 结论加粗及固定说明。这些历史版块不代表已完成现行指南复核。 |
| 21–22 | 显示抗体列、TPS、CPS、判定、定性判定说明和药物介绍。原始送样表明确记录 22C3 时显示该克隆。未给出克隆时不补写。 |
| 23–24 | MSI 结论保留两字符缩进和固定解释。HLA-A、B、C 均为 HET 显示杂合，均为 HOM 显示纯合，混合显示部分纯合。缺少、重复或异常的基因座提示待核对，完全未提供则显示未提供。 |

## 参考表与用药依据的边界

固定表的修改位于 `rules/guideline_tables.yaml` 的 `template_revisions`。它要求项目和模板同时匹配，逐项记录来源，禁止在新增行中预填检测结果。固定表不向靶药小结、2.1 或商品名汇总提供用药匹配。

新增名称来自交接对照图。补充核对了 [EGFR 安达艾替尼资料](https://www.avistonebio.com/news_details/112.html)、[氟申艾替尼上市公告](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0827/2026082701786_c.pdf)、[康特替尼公告](https://m.cnpharm.com/c/2026-06-11/1099138.shtml)、[Neladalkib 资料](https://www.fda.gov/drugs/cancer-approvals/fda-grants-accelerated-approval-neladalkib-previously-treated-locally-advanced-or-metastatic-alk)、[Zidesamtinib 标签](https://www.accessdata.fda.gov/drugsatfda_docs/label/2026/220185s000lbl.pdf)、[KRAS 资料](https://www.zhongliujie.com/index.php/news/show/id/1918.shtml)、[ERBB2 资料](https://www.fda.gov/drugs/cancer-approvals/fda-grants-accelerated-approval-sevabertinib-locally-advanced-or-metastatic-non-squamous-non-small)、[赛沃替尼公示文件](https://www.nhsa.gov.cn/attach/Ypsn2025/YPSN202500179/YPSN202500179.pdf)及 [NRG1 资料](https://www.fda.gov/drugs/drug-trials-snapshots/drug-trials-snapshots-bizengri)。适用地区、病理条件、分期及治疗线次仍需逐项复核。

- EGFR L861Q 的公开资料见 [DailyMed 说明书第 14.1 节表 6](https://www.dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=fd638e5e-8032-e7ca-0179-95e96ab5d387)。已登记在 `medical_candidates.yaml` 的离线文献清单中，未赋予运行时药物或证据等级。NF1 的异癌种、异位点内容继续隔离。
- 截图要求固定 22C3、照抄阈值并按阴阳性输出个体药物匹配度。当前 `pdl1_product_contract.yaml` 仅支持原值转录。克隆号本身无法确认染色平台与检测方案。当前评审稿保留定性说明和参考药物表，按来源显示评分与原判定，不根据通用阈值重新分级，也不自动推断匹配度高低。
- 本地直接下载和后台队列下载均以合成或受控输入复测。历史线上故障缺少当时的请求和错误码，不能据此判定其原因。

## 回归入口

从仓库根目录运行。用真实材料复核时只使用隔离环境，输出目录不纳入版本控制。

```bash
python -m pytest -q backend/tests/test_lung588_feedback.py backend/tests/test_lung588_contract.py
python scripts/validate_lung588_pilot_boundary_suite.py \
  --output-dir .work/lung588-current --require-visual --dpi 96 --isolate-historical-knowledge
python scripts/audit_historical_knowledge.py \
  --qa-dir .work/lung588-current --output-dir .work/lung588-observed \
  --baseline backend/tests/baselines/historical_workbook_20261212.json
```

部署前应确认后端实际提供的是本次构建的前端静态文件。单独执行前端构建只更新 `frontend/dist`，后端使用 `backend/static`。在浏览器检查送样表和病例图片两个入口，依次验证预览、移除、手填零值、样本切换和异步下载。
