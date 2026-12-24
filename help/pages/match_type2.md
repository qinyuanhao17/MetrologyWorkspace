# Match Workbook · Type2

新建 **Type2** 时可选择 **Baseline**（默认）或 **TEM**。创建后模式固定，旧版 Type2 自动按 Baseline 打开。

## TEM Match

1. 点击右上角 **Organize TEM**，新建量测或打开独立的 `.tem.json`。在 Site Summary 检查各点读数，再点 **Copy to WKB**。已有 TEM Data 时先核对覆盖数量，确认后可在表内用 Ctrl+Z 撤销。也可直接向 TEM Data 粘贴自备表格。
2. Preview 与 Final 共用 TEM Data，各自粘贴 Raw Data。点数不等时使用组合匹配，例如依次勾选 TEM 的 Wafer ID、Site 以及 Raw 的 Wafer ID、Die Seq。核对参数映射并运行分析。
3. 展开 **Expand matching settings**，在 **Parameter mapping** 的 **Raw Data column** 右侧为每个参数选择 **PosError** 和 **NegError**。两列均来自 TEM Data，填写非负误差幅度，任一侧都可选 **None**。同一个 TEM Data 列映射到多个 Raw Data 列时共用误差设置。表格下方的 **Show TEM Error Bars** 控制 Trend 误差条。
4. 在 Trend 上拖动框选后右键选择 **Exclude from Fitting**，或在 TEM Data 的 Mean 单元格上右键操作。用 **Include in Fitting** 恢复。排除仅影响所选参数，叉号保留在 Trend 和 TEM Radius。**Uncheck Selection** 排除整行。
5. 在 **TEM Radius → Coordinate Settings** 选实际毫米坐标列，或粘贴与完整 Raw Data 同序的两列 X、Y。手动坐标不会随 Raw Data 换序。行数不等时暂停绘图和该页导出，行数相同也需自行确认顺序。Preview 使用 Card，Final 使用原始 OCD 值。用 **Plot Settings** 单独开启误差条和设置配色。
6. 保存工作簿会分别保留原始量测和 TEM Data。原始读数修改后，需再次 **Copy to WKB** 才更新统计表。**Save As** 在 Organize TEM 中另存独立副本。
7. **Export Excel** 仅默认勾选已有的 **TEM Measurement**、**TEM Summary**、**Match Original (W Card)**、**TEM Radius (W Card)** 和各个 Wafer Map 工作表。没有 Final 数据时不会自动改选 WO Card，可手动勾选所需工作表。

## Baseline

分别粘贴 Reference 和 Raw Data。配置两表的 Wafer ID 和坐标等匹配字段，核对匹配覆盖和未配对记录，再在 **Parameter Mapping** 选择量测参数。

两表等行且顺序已确认时，可在匹配条件中启用 **Match by row position**。该选项使用当前阶段的行位置。Raw 表的顺序与输入文本会随工作簿保存，未配对的 Reference 值显示为空。

使用 **Wafer ID mapping** 时，可以粘贴两列 ID 对照表。改映射或切换分析阶段后重新核对有效配对数。需要导出原始顺序的 REF 时，使用 **Export REF…**，并按业务需要选择是否应用 Mark2 Offset。

## 比较多组散点和拟合线

展开 **Expand matching settings**，在 **Card source** 选择 **Group / label**，指定基准组或 Mark2 字段和标签。点击 **Run analysis** 后，勾选同一行的 **Multi-series scatter plot** 即可切换显示。Preview 和 Final 分别记住开关，默认关闭。

**All parameter plots** 的 Match 图按基础 Group 或所选 Mark2 字段的各个标签分别绘制。组合组不会重复画点。横轴是未经 Card 或 Offset 修正的 PMISH，纵轴是 Reference。每组用全部有效配对独立拟合，粗线表示选为 Card 来源的单个系列。有效配对不足两个或横坐标全部相同时只显示散点。

取消图例中的勾选可以临时隐藏该系列，点击 **Enlarge** 可放大查看。切换显示不改变实际 Card、Trend 或 Bias。

**Export Excel** 会在该阶段的 Match Original、Match Wafer 和 Group 汇总页中生成多系列原生散点图。每个可拟合系列的方程和 R² 颜色与系列一致，可在 Excel 内拖动调整。隐藏的 `_Plot data` 按导出时的分组引用 Match Original 的 PMISH 和 Reference 数值。数值编辑会联动图表，变更分组需要重新导出。单组页仍只显示对应组。

使用 **Export Excel** 时，如果 Raw Data 超过 3000 行或系列超过 5 个，程序会询问是否继续。选择 No 可取消导出，关闭多系列选项后可重新导出单系列图。

**Export Matplotlib** 也会在 Match Original、Match Wafer 和 Group 汇总页中按相同分组绘图。每个系列的名称、方程和 R² 与散点及趋势线同色，基准系列以粗线标出。导出的 Excel 工作簿中嵌入的是静态图片，修改单元格后需重新导出才能更新图片。

[Mark2 分类](mark2.md) · [返回 Match Workbook](match_workbook.md)
