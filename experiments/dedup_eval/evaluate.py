# -*- coding: utf-8 -*-
"""
重复图片检测评测（可复现）

评测对象：server/app/common/image_fingerprint.py 的真实算法（不重新实现）
评测方法（与 image_fingerprint.py 注释一致）：
  正样本：同一张照片做「缩小一半 + JPEG 质量 60 + 裁边 2%」生成变换副本
  负样本：不同照片两两组合
  判定阈值：dHash <= 10 且颜色平均差 <= 16（即 is_similar 的项目默认值）

数据处理：
  server/uploads/ 里存在同一件衣服的 JPG 原图 + PNG 抠图版（铺白底后指纹几乎相同），
  若不合并会让「负样本」里混入本应判为重复的对，虚增误报。
  本脚本先用严格阈值（dHash <= 8 且颜色差 <= 8）做同源聚类，每个聚类保留一张代表图。

只读项目文件；变换副本写到系统临时目录，运行完自动清理。不改任何现有代码或数据。

运行：python3 experiments/dedup_eval/evaluate.py
"""
import json
import os
import sys
import tempfile
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from PIL import Image, ImageOps

# 导入项目真实算法
HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]                      # secret/
sys.path.insert(0, str(ROOT / "server" / "app" / "common"))
import image_fingerprint as fp              # noqa: E402

UPLOADS = ROOT / "server" / "uploads"
OUT_DIR = HERE.parent
EXTS = (".jpg", ".jpeg", ".png", ".webp")

# 项目判定阈值（image_fingerprint.py 模块注释）
MAX_HASH, MAX_COLOR = 10, 16.0
# 同源合并阈值（比判定阈值严格，避免把真误报合并掉）
MERGE_HASH, MERGE_COLOR = 8, 8.0


class DSU:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, x):
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def load_fingerprints():
    """用项目真实 compute() 计算所有图片的指纹"""
    items = []
    for name in sorted(os.listdir(UPLOADS)):
        if not name.lower().endswith(EXTS):
            continue
        path = str(UPLOADS / name)
        sig = fp.compute(path)
        if sig:
            items.append({"name": name, "path": path, "sig": sig,
                          "ext": os.path.splitext(name)[1].lower()})
    return items


def merge_duplicates(items, max_hash, max_color):
    """同源聚类：返回每个聚类的代表图索引（优先 JPG，其次按文件名）"""
    dsu = DSU(len(items))
    merged_pairs = 0
    for i, j in combinations(range(len(items)), 2):
        d = fp.distance(items[i]["sig"], items[j]["sig"])
        if d and d[0] <= max_hash and d[1] <= max_color:
            dsu.union(i, j)
            merged_pairs += 1

    groups = defaultdict(list)
    for i in range(len(items)):
        groups[dsu.find(i)].append(i)

    reps = []
    for members in groups.values():
        # 优先 JPG 代表（更接近真实用户上传），同类型按文件名排序
        members.sort(key=lambda i: (0 if items[i]["ext"] in (".jpg", ".jpeg") else 1,
                                    items[i]["name"]))
        reps.append(members[0])
    return reps, merged_pairs, groups


def make_variant(path, tmp_dir, idx):
    """模拟重复上传：缩小一半 + JPEG 质量 60 + 裁边 2%"""
    with Image.open(path) as raw:
        im = ImageOps.exif_transpose(raw)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            im = bg.convert("RGB")
        else:
            im = im.convert("RGB")
        w, h = im.size
        im = im.resize((max(1, w // 2), max(1, h // 2)), Image.LANCZOS)
        cw, ch = im.size
        dx, dy = int(cw * 0.02), int(ch * 0.02)
        if dx > 0 and dy > 0 and cw > 2 * dx + 1 and ch > 2 * dy + 1:
            im = im.crop((dx, dy, cw - dx, ch - dy))
        out = os.path.join(tmp_dir, f"variant_{idx}.jpg")
        im.save(out, "JPEG", quality=60)
    return out


def evaluate(items, reps):
    """返回 (检出数, 代表图数, 误报对数, 负样本总对数)"""
    detected = total_pos = 0
    false_pos = total_neg = 0
    with tempfile.TemporaryDirectory(prefix="yijian_dedup_eval_") as tmp:
        for k, i in enumerate(reps):
            # 正样本：变换副本是否仍被判为重复
            variant = make_variant(items[i]["path"], tmp, k)
            vf = fp.compute(variant)
            total_pos += 1
            if fp.is_similar(items[i]["sig"], vf, MAX_HASH, MAX_COLOR):
                detected += 1
            os.remove(variant)

        # 负样本：不同代表图两两组合
        for a, b in combinations(reps, 2):
            total_neg += 1
            if fp.is_similar(items[a]["sig"], items[b]["sig"], MAX_HASH, MAX_COLOR):
                false_pos += 1
    return detected, total_pos, false_pos, total_neg


def main():
    items = load_fingerprints()
    print(f"可计算指纹的图片: {len(items)} 张")
    print(f"扩展名分布: {dict(Counter(i['ext'] for i in items))}\n")

    print("=== 同源合并阈值敏感性分析 ===")
    print(f"{'合并阈值':>12} {'合并对数':>8} {'代表图数':>8} {'检出率':>10} {'误报对':>8} {'负样本对':>10} {'误报率':>10}")
    results = []
    for mh, mc in [(4, 4.0), (6, 6.0), (8, 8.0), (10, 10.0)]:
        reps, merged, _ = merge_duplicates(items, mh, mc)
        det, npos, fpairs, nneg = evaluate(items, reps)
        dr = det / npos if npos else 0
        fr = fpairs / nneg if nneg else 0
        results.append({"merge_hash": mh, "merge_color": mc,
                        "merged_pairs": merged, "representatives": len(reps),
                        "detected": det, "positive_total": npos,
                        "false_positives": fpairs, "negative_total": nneg,
                        "detection_rate": round(dr, 4), "false_positive_rate": round(fr, 6)})
        print(f"{f'h<={mh},c<={mc:.0f}':>12} {merged:>8} {len(reps):>8} "
              f"{dr*100:>9.1f}% {fpairs:>8} {nneg:>10,} {fr*100:>9.4f}%")
        if (mh, mc) == (MERGE_HASH, MERGE_COLOR):
            main_result = results[-1]

    payload = {
        "algorithm": "image_fingerprint.compute / is_similar",
        "decision_threshold": {"max_hash": MAX_HASH, "max_color": MAX_COLOR},
        "transform": "resize 1/2 + JPEG quality 60 + crop 2%",
        "image_count": len(items),
        "extension_counts": dict(Counter(i["ext"] for i in items)),
        "sensitivity": results,
        "primary": main_result,
    }
    (OUT_DIR / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    p = main_result
    md = f"""# 重复图片检测评测结果

- 运行时间：见 results.json 生成时间
- 算法：直接调用 `server/app/common/image_fingerprint.py` 的 `compute` / `is_similar`
- 判定阈值：dHash ≤ {MAX_HASH} 且颜色平均差 ≤ {MAX_COLOR}
- 正样本模拟：同一张照片缩小一半 + JPEG 质量 60 + 裁边 2%
- 图片总数：{len(items)} 张
- 同源合并阈值：dHash ≤ {MERGE_HASH} 且颜色差 ≤ {MERGE_COLOR}（合并 {p['merged_pairs']} 对，得到 {p['representatives']} 张代表图）

## 主结果（h≤{MERGE_HASH}, c≤{MERGE_COLOR}）

| 指标 | 数值 |
|---|---|
| 重复检出率 | {p['detected']}/{p['positive_total']} = **{p['detection_rate']*100:.1f}%** |
| 不同照片误判数 | **{p['false_positives']}** 对 |
| 负样本总数 | {p['negative_total']:,} 对 |
| 误报率 | {p['false_positive_rate']*100:.4f}% |

## 阈值敏感性分析

| 同源合并阈值 | 合并对数 | 代表图数 | 检出率 | 误报对 | 负样本对 | 误报率 |
|---|---:|---:|---:|---:|---:|---:|
"""
    for r in results:
        md += (f"| h≤{r['merge_hash']}, c≤{r['merge_color']:.0f} | {r['merged_pairs']} | "
               f"{r['representatives']} | {r['detection_rate']*100:.1f}% | "
               f"{r['false_positives']} | {r['negative_total']:,} | "
               f"{r['false_positive_rate']*100:.4f}% |\n")
    md += """
## 说明

- 同源合并是为了排除「同一件衣服的 JPG 原图 + PNG 抠图版」被错当负样本的情况。
  合并阈值比判定阈值严格，避免把真正的误报一并合并掉。
- 检出率的正样本由程序自动生成，不需要额外提供照片。
- 结果随阈值变化，写文书时建议用主结果并说明评测口径。
"""
    (OUT_DIR / "results.md").write_text(md, encoding="utf-8")
    print(f"\n结果已写入: {OUT_DIR / 'results.json'}")
    print(f"           {OUT_DIR / 'results.md'}")


if __name__ == "__main__":
    main()
