"""阶段4 评估中心（gold 映射 / 指标 / 实验矩阵）

模块划分：
- ``metrics``：纯函数指标（章节级 + chunk 级，k=1/3/5/6）
- ``gold``：把评测集 gold_sections 映射到 collection 里的 section/chunk id
- ``retrieval``：可配置检索打分（向量召回 → 重排 → 痕迹全留）
- ``runner``：实验组定义与批跑，产物落 ``eval/results/{run_id}/``
- ``report``：Markdown 表格（论文表 6-1 / 6-2 口径）
"""