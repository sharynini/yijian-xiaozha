# 实验：抠图对 AI 衣物识别准确率的影响

**问题**：上传的衣物照片先用 rembg 去掉背景、裁到衣物本身，再交给视觉大模型识别，
类型 / 颜色 / 季节 / 场合的识别准确率是否比直接识别原图更高？对背景干净和背景复杂的照片，效果是否不同？

## 方法

| 项目 | 设置 |
|---|---|
| 样本 | `cloth-pictures` 中的衣物照片（白底商品图 + 生活场景照片），人工标注后剔除非衣物 / 看不清的 |
| 标注 | `label.html`：类型单选；颜色、季节、场合可多选「答了也算对」的选项，颜色第一个选的为主色；背景分「干净 / 复杂」。标注时不看 AI 结果，避免被带偏 |
| 自变量 | 原图（按上传接口预处理）vs 抠图后（rembg `isnet-general-use` → 保留主体 → 裁边 → 透明 PNG）；抠图失败按线上逻辑退回原图 |
| 模型 | 通义千问 VL（`QWEN_VL_MODEL`，默认 `qwen3-vl-plus`），temperature = 0，与线上完全相同的提示词与后端校验 |
| 设计 | 同一张照片两种条件各识别一次（配对设计），消除「照片本身难易」对比较的影响 |
| 指标 | 各字段准确率、颜色严格准确率（必须等于主色）、四项全对率（核对时无需修改的比例）；按背景、按类别分组；类型混淆矩阵；耗时 |
| 统计 | 准确率附 95% Wilson 置信区间；两种条件的差异用精确 McNemar 检验（配对二分类结果），p < 0.05 视为显著 |

## 运行

```bash
# 1. 标注：用浏览器打开 label.html，选择 cloth-pictures 文件夹，标完导出 labels.csv 放到本目录
# 2. 识别（在 server/ 目录、激活 venv；先 --limit 5 试跑）
cd ../../server && source venv/bin/activate
python ../experiments/ai_eval/run_eval.py --images ../../cloth-pictures --limit 5
python ../experiments/ai_eval/run_eval.py --images ../../cloth-pictures
# 3. 统计，生成 report.md
python ../experiments/ai_eval/analyze.py
```

`run_eval.py` 结果逐条写入 `results.jsonl`，中断后重新运行会跳过已完成的。

## 局限

- 样本来自作者本人衣橱与网络商品图，类别分布不均，结论适用于本系统的典型使用场景，不代表通用衣物识别能力。
- 颜色、季节、场合带有主观性，由一人标注；用「可接受集合」缓解，但未做多人一致性检验。
- 模型版本会更新，结果对应报告中记录的模型名与实验日期。

## 结果

待生成：跑完 `analyze.py` 后产出 `report.md`（当前实验尚未运行，`labels.csv` / `results.jsonl` 亦为运行后才产生）。
