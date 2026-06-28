"""
V0 - Photos to Video (ffmpeg 版)
功能：将当前文件夹内的所有照片按拍摄时间先后顺序合成视频
帧率：24 fps（每张照片 1 帧）
增强：右下角显示 YYYY-MM-DD hh:mm 拍摄时间戳，实时显示进度及耗时
依赖：ffmpeg (自动查找), pillow (pip install pillow)
"""

import os
import sys
import re
import subprocess
import shutil
import tempfile
import time
from pathlib import Path
from datetime import datetime
from PIL import Image, ImageDraw, ImageFont, ImageOps
from PIL.ExifTags import TAGS

# ===== 配置 =====
FOLDER_PATH = Path(__file__).parent
FPS = 24
OUTPUT_VIDEO = FOLDER_PATH / "output_v0.mp4"
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif"}

FILENAME_TIME_PATTERN = re.compile(r"(\d{8})_(\d{6})")

# Timestamp 样式
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"
TIMESTAMP_FONT_SIZE = 64          # 相对于 4K 的基础字号，会根据分辨率缩放
TIMESTAMP_MARGIN_RATIO = 0.03     # 距离右下角的边距比例
TIMESTAMP_COLOR = (255, 255, 255) # 白色文字
TIMESTAMP_SHADOW_COLOR = (0, 0, 0) # 黑色阴影

# ffmpeg 查找优先级
KNOWN_FFMPEG_PATHS = [
    Path("H:/APP_Lite/ffmpeg-master-latest-win64-gpl-shared/bin/ffmpeg.exe"),
    Path.home() / "AppData/Local/Programs/xiezuo/resources/ffmpeg/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/backup/ffmpeg.exe",
]


# ========== 时间提取 ==========

def auto_orient(img: Image.Image) -> Image.Image:
    """根据 EXIF Orientation 标签自动旋转图片"""
    try:
        return ImageOps.exif_transpose(img)
    except Exception:
        return img


def get_exif_datetime(image_path: Path) -> datetime | None:
    try:
        img = Image.open(image_path)
        exif_data = img._getexif()
        if exif_data:
            for tag_id, value in exif_data.items():
                tag_name = TAGS.get(tag_id, tag_id)
                if tag_name in ("DateTimeOriginal", "DateTime"):
                    return datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
        img.close()
    except Exception:
        pass
    return None


def get_filename_datetime(filepath: Path) -> datetime | None:
    match = FILENAME_TIME_PATTERN.search(filepath.stem)
    if match:
        date_str, time_str = match.groups()
        try:
            return datetime.strptime(f"{date_str}_{time_str}", "%Y%m%d_%H%M%S")
        except ValueError:
            pass
    return None


def get_file_mtime(filepath: Path) -> datetime:
    return datetime.fromtimestamp(os.path.getmtime(filepath))


def get_photo_time(filepath: Path) -> datetime:
    dt = get_exif_datetime(filepath)
    if dt:
        return dt
    dt = get_filename_datetime(filepath)
    if dt:
        return dt
    return get_file_mtime(filepath)


# ========== ffmpeg 查找 ==========

def find_ffmpeg() -> str | None:
    for p in KNOWN_FFMPEG_PATHS:
        if p.is_file():
            return str(p)
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    search_roots = [
        Path.home() / "AppData",
        Path("C:/Program Files"),
        Path("C:/Program Files (x86)"),
    ]
    for root in search_roots:
        if not root.exists():
            continue
        for found in root.rglob("ffmpeg.exe"):
            return str(found)
    return None


def check_ffmpeg() -> str | None:
    ffmpeg_path = find_ffmpeg()
    if ffmpeg_path is None:
        return None
    try:
        result = subprocess.run(
            [ffmpeg_path, "-version"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            return ffmpeg_path
    except Exception:
        pass
    return None


# ========== 时间戳绘制 ==========

def _load_font(size: int) -> ImageFont.FreeTypeFont:
    """跨平台加载字体，优先使用系统自带中文字体"""
    font_paths = [
        # Windows
        "C:/Windows/Fonts/msyh.ttc",       # 微软雅黑
        "C:/Windows/Fonts/simsun.ttc",     # 宋体
        "C:/Windows/Fonts/arial.ttf",
        # Linux
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    for fp in font_paths:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    # fallback: PIL 默认字体（可能不支持中文）
    return ImageFont.load_default()


def draw_timestamp(img: Image.Image, dt: datetime, width: int, height: int) -> Image.Image:
    """在图片右下角绘制 YYYY-MM-DD hh:mm 时间戳（带阴影）"""
    draw = ImageDraw.Draw(img)
    text = dt.strftime(TIMESTAMP_FORMAT)

    # 按分辨率缩放字号
    base_resolution = 3840  # 以 4K 宽度为基准
    font_size = max(12, int(TIMESTAMP_FONT_SIZE * width / base_resolution))
    font = _load_font(font_size)

    # 计算文字尺寸和位置
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    margin_x = int(width * TIMESTAMP_MARGIN_RATIO)
    margin_y = int(height * TIMESTAMP_MARGIN_RATIO)
    x = width - text_w - margin_x
    y = height - text_h - margin_y

    # 阴影
    shadow_offset = max(1, font_size // 24)
    draw.text((x + shadow_offset, y + shadow_offset), text,
              fill=TIMESTAMP_SHADOW_COLOR, font=font)
    # 主体文字
    draw.text((x, y), text, fill=TIMESTAMP_COLOR, font=font)

    return img


# ========== 进度条 ==========

def fmt_time(seconds: float) -> str:
    """格式化秒数为 mm:ss"""
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def run_ffmpeg_with_progress(ffmpeg_exe: str, cmd_parts: list[str], total_frames: int):
    """实时输出 ffmpeg 编码进度"""
    cmd = [ffmpeg_exe] + cmd_parts

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
    )

    last_frame = -1
    start = time.perf_counter()

    # 在子线程中读取并解析 stderr
    import threading

    def read_stderr():
        nonlocal last_frame
        for line in proc.stderr:
            line = line.strip()
            if "frame=" in line:
                # 提取 frame= 后的数字
                m = re.search(r"frame=\s*(\d+)", line)
                if m:
                    last_frame = int(m.group(1))

    reader = threading.Thread(target=read_stderr, daemon=True)
    reader.start()

    # 主线程轮询进度
    while proc.poll() is None:
        elapsed = time.perf_counter() - start
        if last_frame > 0:
            pct = min(last_frame / total_frames * 100, 100)
            eta = (elapsed / last_frame) * (total_frames - last_frame) if last_frame > 0 else 0
            print(f"\r  编码进度: {last_frame}/{total_frames} ({pct:.0f}%) | "
                  f"耗时: {fmt_time(elapsed)} | 预计剩余: {fmt_time(eta)}", end="")
        else:
            print(f"\r  编码进度: 初始化中... | 耗时: {fmt_time(elapsed)}", end="")
        time.sleep(0.5)

    proc.wait()
    elapsed = time.perf_counter() - start
    print(f"\r  编码完成: {total_frames}/{total_frames} (100%) | 总耗时: {fmt_time(elapsed)}  ")

    if proc.returncode != 0:
        stderr_text = proc.stderr.read() if proc.stderr else ""
        if stderr_text:
            lines = stderr_text.strip().split("\n")
            print("[错误] ffmpeg stderr (最后 10 行):")
            for line in lines[-10:]:
                print(f"  {line}")
        sys.exit(1)

    return elapsed


# ========== 主流程 ==========

def main():
    t_start = time.perf_counter()
    print("=" * 60)
    print("  V0 - 照片转视频 (ffmpeg)")
    print("=" * 60)

    # 0. ffmpeg
    t0 = time.perf_counter()
    ffmpeg_exe = check_ffmpeg()
    if ffmpeg_exe is None:
        print("[错误] 未找到 ffmpeg。请确保 ffmpeg.exe 位于以下路径之一：")
        for p in KNOWN_FFMPEG_PATHS:
            print(f"    - {p}")
        sys.exit(1)
    t_ffmpeg = time.perf_counter() - t0
    print(f"ffmpeg: {ffmpeg_exe}")
    print(f"查找 ffmpeg 耗时: {t_ffmpeg:.1f}s")

    # 1. 收集图片
    t1 = time.perf_counter()
    image_files = sorted(
        f for f in FOLDER_PATH.iterdir()
        if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    if not image_files:
        print(f"[错误] 未找到支持的图片 ({', '.join(SUPPORTED_EXTENSIONS)})")
        sys.exit(1)
    t_collect = time.perf_counter() - t1
    print(f"找到 {len(image_files)} 张图片 (扫描耗时: {t_collect:.1f}s)")

    # 2. 解析时间并排序
    t2 = time.perf_counter()
    print("正在解析拍摄时间...")
    photo_info = []
    for f in image_files:
        dt = get_photo_time(f)
        source = "EXIF" if get_exif_datetime(f) else (
            "文件名" if get_filename_datetime(f) else "文件时间"
        )
        photo_info.append((dt, f, source))
    photo_info.sort(key=lambda x: x[0])
    t_parse = time.perf_counter() - t2

    total = len(photo_info)
    print(f"时间范围: {photo_info[0][0].strftime('%Y-%m-%d %H:%M:%S')} ~ "
          f"{photo_info[-1][0].strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"解析耗时: {t_parse:.1f}s | 预计视频: {total/FPS:.1f}s @ {FPS}fps")

    # 3. 获取参考尺寸
    t3 = time.perf_counter()
    with Image.open(photo_info[0][1]) as img:
        img = auto_orient(img)
        width, height = img.size
    t_size = time.perf_counter() - t3
    print(f"图片尺寸: {width}x{height} (读取耗时: {t_size:.1f}s)")

    # 4. 准备带时间戳的图片序列
    tmpdir = Path(tempfile.mkdtemp(prefix="osnap_v0_"))
    try:
        print("\n" + "-" * 60)
        print("正在绘制时间戳并准备图片序列...")
        digits = max(4, len(str(total)))
        ext = photo_info[0][1].suffix.lower()

        t_draw_start = time.perf_counter()
        for idx, (dt, filepath, source) in enumerate(photo_info, 1):
            # 打开图片 → 缩放至统一尺寸 → 绘制时间戳 → 保存
            with Image.open(filepath) as pil_img:
                pil_img = auto_orient(pil_img)
                if pil_img.size != (width, height):
                    pil_img = pil_img.resize((width, height), Image.LANCZOS)
                pil_img = pil_img.convert("RGB")
                pil_img = draw_timestamp(pil_img, dt, width, height)

                seq_name = f"seq_{idx:0{digits}d}.jpg"
                dst = tmpdir / seq_name
                pil_img.save(dst, "JPEG", quality=95)

            if idx % 20 == 0 or idx == total:
                elapsed = time.perf_counter() - t_draw_start
                pct = idx / total * 100
                eta = (elapsed / idx) * (total - idx) if idx > 0 else 0
                print(f"  绘制进度: {idx}/{total} ({pct:.0f}%) | "
                      f"耗时: {fmt_time(elapsed)} | 预计剩余: {fmt_time(eta)}")

        t_draw = time.perf_counter() - t_draw_start
        print(f"时间戳绘制总耗时: {fmt_time(t_draw)}")

        # 5. 调用 ffmpeg
        print("\n" + "-" * 60)
        print("正在调用 ffmpeg 编码...")
        pattern = str(tmpdir / f"seq_%0{digits}d.jpg")

        ffmpeg_args = [
            "-y",
            "-framerate", str(FPS),
            "-i", pattern,
            "-c:v", "libx264",
            "-preset", "medium",
            "-crf", "23",
            "-pix_fmt", "yuv420p",
            str(OUTPUT_VIDEO),
        ]

        t_encode = run_ffmpeg_with_progress(ffmpeg_exe, ffmpeg_args, total)

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # 6. 收尾
    t_total = time.perf_counter() - t_start
    out = OUTPUT_VIDEO
    print("\n" + "=" * 60)
    if out.exists():
        size_mb = out.stat().st_size / (1024 * 1024)
        print(f"  [完成] {out.name}")
        print(f"  帧数: {total} | 时长: {total/FPS:.1f}s | 大小: {size_mb:.1f} MB")
        print(f"  " + "-" * 40)
        print(f"  各阶段耗时:")
        print(f"    ffmpeg 查找  : {t_ffmpeg:.1f}s")
        print(f"    图片扫描      : {t_collect:.1f}s")
        print(f"    时间解析      : {t_parse:.1f}s")
        print(f"    时间戳绘制    : {fmt_time(t_draw)}")
        print(f"    ffmpeg 编码   : {fmt_time(t_encode)}")
        print(f"    总耗时        : {fmt_time(t_total)}")
    else:
        print("  [错误] 输出文件未生成")
        sys.exit(1)


if __name__ == "__main__":
    main()