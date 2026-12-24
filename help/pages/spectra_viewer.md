# Spectra Viewer

通过 **File → Load Spectra…** 导入光谱来源，可一次选多个目录。已有数据时用 **Add Spectra…** 追加。勾选要参与显示和分析的光谱，用 **Color By** 按 wafer、组或文件夹着色，在地图和图例中选点检查对应曲线。

用 **Options → Plot Mode → Wafer Average** 查看按 wafer 汇总的平均谱。**Spectra Info** 提供源记录、Test Flag 和 XY 数据。由 Match Workbook 打开时，**Data → Copy WKB Selection** 可复制当前参与选择。

在 **Options → Spec Save Type** 中选择内嵌数据或路径模式。路径模式依靠原始文件，重新打开之前保留来源目录和文件。

## 晶圆编号与 Spectra Info

从 Type2 工作簿打开时，光谱按原始 Raw Data 的 Wafer ID、Lot、PAD、Die 及 FIELD X/Y 关联源行。默认还会校验 SME 时间和 Raw 文件路径中的时间戳。若光谱已经改用新 ID，程序在身份唯一时也能识别。Reference 使用映射后的 ID 和工作簿指定的匹配条件。**Wafer ID** 导出原始编号，在 **Columns** 中可另选 **New Wafer ID**。三个页签分别显示基础报告、带 Test Flag 的报告以及 XY 坐标。

## Mark2 分组与平均谱

1. 在工作簿内，先启用 Mark2 并完成标签分配，再到光谱窗口点 **Groups → Copy WKB Groups**。此操作复制当前分组、匹配到的 Test Flag 和已启用的 Mark2 标签，后续修改需要重新复制。
2. 第一次制作标签时，先加载光谱，选 **Groups → Export Mark2 Excel…**。导出包含全部已加载光谱，未勾选的也会列出。保留 A 至 H 列身份信息和空白的 I 列，从 J 列开始填写标签，首行可将 Mark2 改为 Tool、PRODUCT 等字段名，也可向右增加标签列。已有标签时会导出全部字段。填写后选 **Groups → Import Mark2…** 读取 Excel 首个工作表。确认匹配数量后应用。未匹配光谱显示为 Unassigned。
3. **Groups → Mark2 settings…** 可勾选字段并拖动排序。例如只选 Tool 可比较设备，同时勾选 Tool 和 PRODUCT 可比较设备与产品组合。在 **Filter By** 或 **Color By** 中选 **Mark2**，按该组合浏览或着色。切换视图保留原有勾选。
4. **Groups → Filter by Mark2…** 将勾选范围替换为指定标签，可撤销。**Options → Plot Mode → Mark2 Average** 按所选标签组合和通道计算已勾选光谱的平均值，可能合并多个 wafer。保存 .spec 或所属 WKB 时保留标签与显示设置。

## 导出光谱

从 **File → Export Statistical Spectra…** 或光谱列表右键 **Export Checked Spectra…** 进入。可以同时选择 Mean 和 3Sigma，并选择 SE3.5 或 SE3.3。程序按原始 Wafer、Lot、PAD、Tool SN 分开，保留各通道。勾选 **Separate Mark2 folders and statistics** 后，每片晶圆内再按标签拆分。输出使用组内最早有效时间，缺失时使用 2000 年 1 月 1 日零时。Mean 使用 Die0，3Sigma 使用 Die999999，两者的 C0/R0 都是虚拟位置。

只统计精确相同波长的有限数值。3Sigma 等于样本标准差的三倍，至少需要两个有效样本。文件不包含缺失值占位，无法写出的波长、样本不足或通道结构不一致会在导出报告中提示。程序回读核对数值，遇到同名文件追加序号。SE 版本选项面向本阅读器，尚未验证原厂软件兼容性。

按标签归档单条光谱时，右键 **Export Checked Spectra… → Mark2 Folder (original files)** 复制原文件。原文件已移动但工作簿包含采样数据时，可选 **Mark2 Folder (rebuild SE3.5 from samples)…**。重建文件保存在 Rebuilt 子目录，不保留原设备的全部二进制头信息。
