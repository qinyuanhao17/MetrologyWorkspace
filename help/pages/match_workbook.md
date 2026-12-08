# Match Workbook

新建工作簿时先选择 Type1 或 Type2。粘贴 Reference 与 Raw Data，配置参与分析的参数后运行 **Run analysis**。Type1 新工作簿可在 Parameter Mapping 中用 **+** 增加映射。Type2 可用组合 ID 配对，或在两表等行数时显式按行配对。打开旧工作簿时会恢复已保存的映射、分析阶段和设置。

Type1 的 **Wafer Mean / Sigma** 显示 wafer 的均值、总体标准差和 Raw 减 Reference 的差值。Type2 使用 **Statistical Chart**，可选择 wafer 或 Mark2 分组，查看有效配对的均值、样本标准差和拟合指标。

在 **Export Excel** 或 **Export Matplotlib** 中选择目标文件，单击工作表名称查看图表，勾选需要的工作表。可调整 Trend / Bias 图宽并选择是否添加 Bias %。Type2 的原生 Excel 报表使用 **Mean&STD** 导出 Statistical Chart 中选中的指标。选中工作表依赖的计算源会留在文件的隐藏表中。**Export REF…** 可按当前 Raw Data 顺序生成 REF Excel。

子章节：[Type1](match_type1.md) · [Type2](match_type2.md)
