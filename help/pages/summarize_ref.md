# Reference Summarizer

从主页打开 **Reference Summarizer**。工具批量汇总厂商 REF 测量文件，生成审核产物，也可以把多个汇总结果载入同一个 Wafer Alignment 工作区。

## 汇总测量文件

1. 选择 **KLA、NOVA、PMISH 或 CDSEM1**。使用 **Choose files…** 或 **Choose folders…** 添加来源，勾选本次要处理的文件。各厂商可用的扩展名以窗口提示为准，Excel 输入读取首张表。
2. 在 **Output location** 检查保存位置，可用 **Change…** 选择其他目录。
3. 点击 **Run summary**。可用 **Cancel** 停止本次汇总。
4. 在 **Output** 栏选择生成的测量 CSV，检查摘要、文件数和记录数。打开输出目录核对测量数据及相应的 Excel 审计报告。

NOVA 的测量文件名为 `Summary.csv`，其中保留原始 `*_LBH` 列，整行去重时也比较这些列。批次的 Excel 审计报告名为 `_reports.xlsx`。

旧工作流中的 TXT 会被跳过。旧版按 PAD 分工作表的 Excel 和前 100 行的表格预览，改为新版的测量 CSV、摘要与审计产物。若后续模板依赖旧的工作表名，应按生成的 CSV 列和记录重新核对。

## 晶圆对齐与保存

在 **Wafer Alignment** 中载入 Ref 输出，添加对应的 Raw 数据，核对 wafer 标识、位点坐标、配对记录和图表。工作区保存为 `.ref`，重新打开后可继续调整配对、选择和图表。Match Workbook 的独立 **Export REF…** 仍可按当前 Raw Data 行顺序导出 REF Excel。

[返回欢迎页](welcome.md)
