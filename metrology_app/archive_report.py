"""Human-readable companion to a verified Archive Builder export."""
from collections import Counter
from datetime import datetime
import os
import tempfile


def archive_report(summary, entries, *, mode, blank_report=(), skipped=0):
    names = summary.parameter_names
    lines = [
        f"Archive  |  {summary.path.name}  |  {summary.jp_version}",
        f"保存时间  {datetime.now():%Y-%m-%d %H:%M:%S}",
        f"导出方式  {mode}    跳过不可用样本 {skipped}",
        f"光谱样本 {len(entries)}    通道记录 {summary.record_count}    参数 {len(names)}",
        "每个测量点计为一个光谱样本，各 AZI 通道分别计入通道记录。",
        f"Train {summary.train_count}    Test {summary.test_count}",
    ]
    for name, mean in zip(names, summary.parameter_means):
        lines.append(f"参数均值  {name}    {mean:.8g}")
    for index, count, cut in blank_report:
        lines.append(f"Inner 置空  {names[index]}    原有 {count}，低端、高端各 {cut}")
    for label, flag in (("Train", 1), ("Test", 0)):
        rows = [row for row in entries if int(row.test_flag) == flag]
        records = sum(len(row.channels) or 1 for row in rows)
        lines += ["", "=" * 58, f"{label}  |  TestFlag={flag}    光谱样本 {len(rows)}    通道记录 {records}"]
        if not rows:
            lines.append("无样本")
            continue
        tools = {}
        lots = {}
        channels = Counter()
        for row in rows:
            tool = row.tool_sn or "未填写"
            tools.setdefault(tool, Counter())[row.ref_type or "未填写"] += 1
            lots.setdefault(row.lot or "未填写", Counter())[row.wafer or "未填写"] += 1
            for ch in row.channels:
                channels[(ch.instrument, ch.label, ch.aoi, ch.azi)] += 1
        lines.append(f"Tool 明细（{len(tools)} 台，按光谱样本统计）")
        for tool, kinds in sorted(tools.items()):
            detail = " / ".join(f"{kind} {n}" for kind, n in sorted(kinds.items()))
            lines.append(f"  {tool}    合计 {sum(kinds.values())}    {detail}")
        lines.append(f"Lot {len(lots)}    Wafer {sum(map(len, lots.values()))}（按 Lot + Wafer 区分）")
        for lot, wafers in sorted(lots.items()):
            lines.append(f"  {lot}    " + "  ".join(f"{w} ({n})" for w, n in sorted(wafers.items())))
        if channels:
            lines.append("通道明细")
            for (instrument, channel, aoi, azi), n in channels.items():
                angles = "".join(f"  {key}={v:g}" for key, v in (("AOI", aoi), ("AZI", azi)) if v is not None)
                lines.append(f"  {instrument}  {channel}{angles}    {n} 条")
        lines.append("REF 参数（以实际导出值为准）")
        values = [row.parameter_values(len(names)) for row in rows]
        for name, column in zip(names, zip(*values)):
            valid = [x for x in column if x is not None]
            bounds = f"    范围 {min(valid):.8g} ~ {max(valid):.8g}" if valid else ""
            lines.append(f"  {name}    有效 {len(valid)}    空白 {len(rows)-len(valid)}{bounds}")
    lines += ["", f"已回读校验    {summary.size_bytes:,} bytes", f"SHA256  {summary.sha256}", ""]
    return "\n".join(lines)


def save_report(path, text):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w",
                                         encoding="utf-8-sig", newline="\r\n") as output:
            temp = output.name
            output.write(text)
        os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            os.unlink(temp)
