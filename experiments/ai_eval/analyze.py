# -*- coding: utf-8 -*-
"""
AI 识别准确率实验 · 第 3 步：统计 results.jsonl，生成 report.md

只用 Python 标准库，在 server 的 venv 里或系统 python3 都能跑：
    python3 analyze.py cloth-real          # 读 labels-cloth-real.csv + results-cloth-real.jsonl → report-cloth-real.md
    python3 analyze.py cloth-pictures

判定规则（标注时每项可以多选「答了也算对」的选项）：
  - 类型：必须和标注一致
  - 颜色（宽松）：落在标注的可接受颜色里即算对；颜色（严格）：必须等于主色 ★
  - 季节 / 场合：落在标注的可接受选项里即算对
  - 模型没给出（null）或调用失败，一律算错
  - 「四项全对」= 类型 + 颜色（宽松）+ 季节 + 场合都对，即用户核对时什么都不用改
"""
from __future__ import annotations

import csv
import json
import sys
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
TYPES = ['上装', '下装', '连衣裙', '外套', '鞋子', '包包', '帽子', '配饰']
FIELDS = [('type', '类型'), ('color', '颜色（宽松）'), ('color_strict', '颜色（严格）'),
          ('season', '季节'), ('occasion', '场合'), ('all4', '四项全对')]
COND_NAME = {'original': '原图', 'cutout': '抠图后'}


# ---------------- 统计工具 ----------------
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """比例的 95% Wilson 置信区间：样本不大时比「正态近似」更可靠"""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def mcnemar_exact(b: int, c: int) -> float:
    """
    配对比较的精确 McNemar 检验（双侧）。
    b = 原图对、抠图错的张数；c = 原图错、抠图对的张数。两种条件都对或都错的照片不提供差异信息。
    若两种条件其实一样好，b 和 c 应该差不多（像抛硬币），p 值是「至少这么不平衡」的概率。
    """
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def pct(x: float) -> str:
    return f'{x * 100:.1f}%'


# ---------------- 读数据 ----------------
DATASET = ''


def load_labels() -> dict:
    with open(HERE / f'labels-{DATASET}.csv', encoding='utf-8-sig') as f:
        rows = [r for r in csv.DictReader(f) if r.get('skip') != '1' and r.get('type')]
    split = lambda s: [x for x in (s or '').split('|') if x]
    return {r['filename']: {'type': r['type'], 'colors': split(r['colors']), 'seasons': split(r['seasons']),
                            'occasions': split(r['occasions']), 'bg': r['background']} for r in rows}


def load_results() -> dict:
    res = {}
    for line in (HERE / f'results-{DATASET}.jsonl').read_text(encoding='utf-8').splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get('error_kind') == 'network':
            continue
        res[(r['filename'], r['condition'])] = r      # 同一张重复跑时取最后一次
    return res


def judge(label: dict, pred: dict) -> dict:
    ok = {
        'type': pred.get('type') == label['type'],
        'color': pred.get('color') in label['colors'],
        'color_strict': bool(label['colors']) and pred.get('color') == label['colors'][0],
        'season': pred.get('season') in label['seasons'],
        'occasion': pred.get('occasion') in label['occasions'],
    }
    ok['all4'] = ok['type'] and ok['color'] and ok['season'] and ok['occasion']
    return ok


# ---------------- 报告 ----------------
def main():
    labels = load_labels()
    results = load_results()
    names = sorted(n for n in labels if all((n, c) in results for c in COND_NAME))
    if not names:
        raise SystemExit('还没有两种条件都跑完的照片，先运行 run_eval.py')

    J = {c: {n: judge(labels[n], results[(n, c)].get('pred') or {}) for n in names} for c in COND_NAME}
    out = []
    w = out.append
    bg_count = Counter(labels[n]['bg'] for n in names)
    model = results[(names[0], 'original')].get('model', '')
    w(f'# AI 衣物识别准确率实验报告 · {DATASET}\n')
    w(f'- 模型：`{model}`，temperature = 0')
    w(f'- 样本：{len(names)} 张已标注照片（背景干净 {bg_count.get("干净", 0)} 张，复杂 {bg_count.get("复杂", 0)} 张），'
      f'每张分别以「原图」「抠图后」识别一次，配对比较')
    fails = [n for n in names if results[(n, 'cutout')].get('cutout_failed')]
    w(f'- 抠图失败退回原图：{len(fails)} 张\n')

    def table(subset: list[str], title: str):
        w(f'## {title}（n = {len(subset)}）\n')
        w('| 指标 | 原图 | 抠图后 | 差值 | 原图对→抠图错 | 原图错→抠图对 | McNemar p |')
        w('|---|---|---|---|---|---|---|')
        for key, label in FIELDS:
            a = sum(J['original'][n][key] for n in subset)
            b_ = sum(J['cutout'][n][key] for n in subset)
            worse = sum(J['original'][n][key] and not J['cutout'][n][key] for n in subset)
            better = sum(not J['original'][n][key] and J['cutout'][n][key] for n in subset)
            la, ha = wilson(a, len(subset))
            lb, hb = wilson(b_, len(subset))
            p = mcnemar_exact(worse, better)
            w(f'| {label} | {pct(a / len(subset))} [{pct(la)}–{pct(ha)}] | {pct(b_ / len(subset))} '
              f'[{pct(lb)}–{pct(hb)}] | {(b_ - a) / len(subset) * 100:+.1f} pp | {worse} | {better} | '
              f'{p:.3f}{" *" if p < 0.05 else ""} |')
        w('\n方括号为 95% Wilson 置信区间；* 表示 p < 0.05（差异不太可能是偶然）。\n')

    table(names, '总体')
    for bg in ('干净', '复杂'):
        sub = [n for n in names if labels[n]['bg'] == bg]
        if sub:
            table(sub, f'背景{bg}')

    # 按类别的类型准确率
    w('## 各类别的类型识别准确率\n')
    w('| 类别 | 张数 | 原图 | 抠图后 |')
    w('|---|---|---|---|')
    for t in TYPES:
        sub = [n for n in names if labels[n]['type'] == t]
        if sub:
            w(f'| {t} | {len(sub)} | {pct(sum(J["original"][n]["type"] for n in sub) / len(sub))} | '
              f'{pct(sum(J["cutout"][n]["type"] for n in sub) / len(sub))} |')
    w('')

    # 混淆矩阵
    for c in COND_NAME:
        w(f'## 类型混淆矩阵（{COND_NAME[c]}，行 = 真实，列 = 预测）\n')
        cols = TYPES + ['未给出']
        w('| 真实 \\ 预测 | ' + ' | '.join(cols) + ' |')
        w('|---' * (len(cols) + 1) + '|')
        m = defaultdict(Counter)
        for n in names:
            m[labels[n]['type']][(results[(n, c)].get('pred') or {}).get('type') or '未给出'] += 1
        for t in TYPES:
            if m[t]:
                w(f'| {t} | ' + ' | '.join(str(m[t][x] or '') for x in cols) + ' |')
        w('')

    # 耗时
    w('## 耗时（毫秒，中位数）\n')
    rec_o = [results[(n, 'original')].get('recognize_ms') for n in names if results[(n, 'original')].get('recognize_ms')]
    rec_c = [results[(n, 'cutout')].get('recognize_ms') for n in names if results[(n, 'cutout')].get('recognize_ms')]
    cut = [results[(n, 'cutout')].get('cutout_ms') for n in names if results[(n, 'cutout')].get('cutout_ms')]
    w(f'- 识别（原图）：{median(rec_o) if rec_o else "-"}')
    w(f'- 识别（抠图后）：{median(rec_c) if rec_c else "-"}')
    w(f'- 抠图（本地 CPU，不含首次加载模型；命中缓存的不计）：{median(cut) if cut else "-"}\n')

    # 变化明细，方便写论文里的案例分析
    for key, label in (('type', '类型'), ('color', '颜色')):
        changed = [n for n in names if J['original'][n][key] != J['cutout'][n][key]]
        if not changed:
            continue
        w(f'## {label}：两种条件结果不同的照片\n')
        w('| 照片 | 背景 | 标注 | 原图预测 | 抠图后预测 | 变化 |')
        w('|---|---|---|---|---|---|')
        for n in changed:
            gold = labels[n]['type'] if key == 'type' else '/'.join(labels[n]['colors'])
            po = (results[(n, 'original')].get('pred') or {}).get(key)
            pc = (results[(n, 'cutout')].get('pred') or {}).get(key)
            w(f'| {n} | {labels[n]["bg"]} | {gold} | {po} | {pc} | '
              f'{"✅ 抠图后变对" if J["cutout"][n][key] else "❌ 抠图后变错"} |')
        w('')

    report = HERE / f'report-{DATASET}.md'
    report.write_text('\n'.join(out), encoding='utf-8')
    print('\n'.join(out[:40]))
    print(f'\n完整报告：{report}')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('用法：python3 analyze.py <照片文件夹名>，例如 python3 analyze.py cloth-real')
    DATASET = sys.argv[1].rstrip('/').split('/')[-1]
    main()
