# Dynamic

1. 导入重复量测数据，选择 Cycle、可选的 Die 列、wafer 和分析参数。检查原始数据及缺测位置。
2. 在重复性图表中查看逐 Die Cycle Trend 和 3 Sigma。需要消除跨周期的趋势时，开启去趋势并重新绘制。
3. 评估 GRR 时，选择符合格式的 Excel `.xlsx` 模板。每个参数需提供前 9 个 Cycle 与前 13 个 Die 的完整有限数值，结果读取模板中合并区域 `M96:R98` 的 `M96`。
4. 从 Match Workbook 保存时先写入工作簿，再生成同目录的 `GRR_*.xlsx`。如果 Excel 正占用目标报告，关闭目标报告后重试。

GRR 公式由本机 Microsoft Excel 计算。请使用正式量测流程提供的模板。
