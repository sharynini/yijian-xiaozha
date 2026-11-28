# -*- coding: utf-8 -*-
"""
AI 识别准确率实验 · 第 2 步：对每张已标注的照片分别用「原图」和「抠图后」调用识别模型

和线上流程保持一致：
  原图条件：按上传接口的规则预处理（转正、最长边 ≤ 2048、JPEG 质量 88）后直接识别
  抠图条件：同样预处理 → 最长边缩到 1024 → rembg 去背景 → 只保留主体 → 裁到衣物 → 透明 PNG → 识别
          （抠图失败时和线上一样退回原图识别，记为 cutout_failed）
直接调用后端的 AiService / CutoutService 内部方法，不走 HTTP，所以不受每小时 / 每天的 AI 次数限制。

每个照片文件夹是一个数据集，文件按文件夹名区分：
    标注 labels-<文件夹名>.csv（label.html 导出）→ 结果 results-<文件夹名>.jsonl
结果逐条追加写入；中途断网、关机都没关系，重新运行会跳过已完成的。

用法（在 server/ 目录、激活 venv 后）：
    python ../experiments/ai_eval/run_eval.py --images ../../cloth-real --limit 5      # 先试 5 张
    python ../experiments/ai_eval/run_eval.py --images ../../cloth-real
    python ../experiments/ai_eval/run_eval.py --images ../../cloth-pictures
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVER_ROOT = HERE.parents[1] / 'server'
sys.path.insert(0, str(SERVER_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(SERVER_ROOT / '.env', override=True)

from PIL import Image, ImageOps  # noqa: E402

from app import create_app  # noqa: E402
from app.common.errors import ApiError  # noqa: E402
from app.modules.ai.services import AiService, CutoutService  # noqa: E402

CONDITIONS = ('original', 'cutout')


def load_labels(path: Path) -> list[dict]:
    with open(path, encoding='utf-8-sig') as f:
        return [r for r in csv.DictReader(f) if r.get('skip') != '1' and r.get('type')]


def done_keys(path: Path) -> set:
    keys = set()
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('error_kind') != 'network':          # 网络错误的下次重跑
                keys.add((r['filename'], r['condition']))
    return keys


def preprocess_upload(path: Path) -> Image.Image:
    """模拟上传接口：转正、去 EXIF、最长边 ≤ 2048、JPEG 88"""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert('RGB')
        im.thumbnail((2048, 2048))
        buf = io.BytesIO()
        im.save(buf, 'JPEG', quality=88, optimize=True)
    return Image.open(io.BytesIO(buf.getvalue())).convert('RGB')


def to_data_url(im: Image.Image, fmt: str) -> str:
    buf = io.BytesIO()
    if fmt == 'PNG':
        im.save(buf, 'PNG', optimize=True)
        mime = 'image/png'
    else:
        im.convert('RGB').save(buf, 'JPEG', quality=88, optimize=True)
        mime = 'image/jpeg'
    return f'data:{mime};base64,{base64.b64encode(buf.getvalue()).decode()}'


def make_cutout(im: Image.Image, cache: Path) -> Image.Image:
    if cache.exists():
        return Image.open(cache).convert('RGBA')
    small = im.copy()
    small.thumbnail((1024, 1024))
    result = CutoutService._remove_background(small).convert('RGBA')
    result = CutoutService._keep_main_subject(result)
    result = CutoutService._crop_to_content(result)
    cache.parent.mkdir(parents=True, exist_ok=True)
    result.save(cache, 'PNG', optimize=True)
    return result


def recognize(api_key: str, data_url: str, retries: int = 2) -> tuple[dict, str]:
    """返回 (解析后的结果, 模型原始回复)；解析失败时结果为空字典"""
    last = None
    for attempt in range(retries + 1):
        try:
            raw = AiService._call_model(api_key, data_url)
            break
        except ApiError as e:
            last = e
            time.sleep(2 * (attempt + 1))
    else:
        raise last
    try:
        return AiService._parse_result(raw), raw
    except ApiError:
        return {}, raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--images', required=True, help='照片文件夹（cloth-pictures）')
    ap.add_argument('--labels', help='默认 labels-<文件夹名>.csv')
    ap.add_argument('--out', help='默认 results-<文件夹名>.jsonl')
    ap.add_argument('--limit', type=int, default=0, help='只跑前 N 张，用于试跑')
    ap.add_argument('--sleep', type=float, default=0.5, help='每次调用模型后的间隔秒数')
    args = ap.parse_args()

    images = Path(args.images).resolve()
    dataset = images.name
    out = Path(args.out) if args.out else HERE / f'results-{dataset}.jsonl'
    label_path = Path(args.labels) if args.labels else HERE / f'labels-{dataset}.csv'
    if not label_path.exists():
        sys.exit(f'找不到标注文件 {label_path}：先用 label.html 标注并导出，放到 {HERE}')
    labels = load_labels(label_path)
    if args.limit:
        labels = labels[:args.limit]
    done = done_keys(out)
    cache_dir = HERE / 'cache' / dataset

    app = create_app(os.getenv('FLASK_CONFIG', 'default'))
    with app.app_context():
        api_key = (app.config.get('DASHSCOPE_API_KEY') or '').strip()
        if not api_key:
            sys.exit('没有配置 DASHSCOPE_API_KEY（server/.env），无法调用识别模型')
        model = app.config.get('QWEN_VL_MODEL') or 'qwen3-vl-plus'
        todo = [(r, c) for r in labels for c in CONDITIONS if (r['filename'], c) not in done]
        print(f'模型 {model}；已标注 {len(labels)} 张，待运行 {len(todo)} 次（已完成的会跳过）')

        with open(out, 'a', encoding='utf-8') as fout:
            for n, (row, cond) in enumerate(todo, 1):
                name = row['filename']
                rec = {'filename': name, 'condition': cond, 'model': model}
                try:
                    base = preprocess_upload(images / name)
                    if cond == 'original':
                        data_url = to_data_url(base, 'JPEG')
                    else:
                        t0 = time.perf_counter()
                        try:
                            cut = make_cutout(base, cache_dir / (Path(name).stem + '.png'))
                            rec['cutout_ms'] = round((time.perf_counter() - t0) * 1000)
                            data_url = to_data_url(cut, 'PNG')
                        except ApiError as e:
                            # 和线上批量页一致：抠图失败就用原图识别，并记下来单独统计
                            rec['cutout_failed'] = e.msg
                            data_url = to_data_url(base, 'JPEG')
                    t0 = time.perf_counter()
                    pred, raw = recognize(api_key, data_url)
                    rec['recognize_ms'] = round((time.perf_counter() - t0) * 1000)
                    rec.update({'pred': pred, 'raw': raw[:500]})
                except ApiError as e:
                    rec.update({'pred': {}, 'error': e.msg, 'error_kind': 'network'})
                except FileNotFoundError:
                    rec.update({'pred': {}, 'error': '找不到图片文件', 'error_kind': 'missing'})
                fout.write(json.dumps(rec, ensure_ascii=False) + '\n')
                fout.flush()
                p = rec.get('pred') or {}
                print(f'[{n}/{len(todo)}] {cond:8s} {name}  →  {p.get("type")} {p.get("color")} '
                      f'{p.get("season")} {p.get("occasion")}  {rec.get("error", "")}')
                time.sleep(args.sleep)
    print(f'完成，结果在 {out}')


if __name__ == '__main__':
    main()
