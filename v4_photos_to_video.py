"""
V4 - Photo to Video (GUI 版 + 防闪烁)
功能：
  左：【照片标注】选择 API → 批量标注照片（天气图标 + 农历 + 时间戳）
  右：【视频合成】选择照片范围 + 是否标注 + 防闪烁 + 输出名称
  ★ V4 新增：合成时自动对前后各 10 张做亮度平滑，消除闪烁
依赖：ffmpeg, pillow, numpy, requests, tkinter (内置)
用法：python v4_photos_to_video.py
"""

import os, sys, re, json, subprocess, shutil, tempfile, time, threading, math
from pathlib import Path
from datetime import datetime, timedelta, timezone
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
from PIL.ExifTags import TAGS
import requests
import tkinter as tk
from tkinter import ttk, scrolledtext, filedialog, messagebox

# ===== 全局配置 =====
ROOT_FOLDER = Path(__file__).parent
ORIGINAL_FOLDER = ROOT_FOLDER / "原版照片"
ANNOTATED_FOLDER = ROOT_FOLDER / "标注照片"
CONFIG_FILE = ROOT_FOLDER / ".v4_config.json"

WEATHER_CACHE_FILE = ROOT_FOLDER / ".weather_cache.json"
LUNAR_CACHE_FILE = ROOT_FOLDER / ".lunar_cache.json"
SUN_CACHE_FILE = ROOT_FOLDER / ".sun_cache.json"

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif"}
FILENAME_TIME_PATTERN = re.compile(r"(\d{8})_(\d{6})")

FPS = 24
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"
FONT_SIZE_RATIO = 1 / 60; MARGIN_RATIO = 0.03
TEXT_COLOR = (255, 255, 255); SHADOW_COLOR = (0, 0, 0)

# 防闪烁
SMOOTH_WINDOW = 10

KNOWN_FFMPEG_PATHS = [
    Path("H:/APP_Lite/ffmpeg-master-latest-win64-gpl-shared/bin/ffmpeg.exe"),
    Path.home() / "AppData/Local/Programs/xiezuo/resources/ffmpeg/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/backup/ffmpeg.exe",
]

DEFAULT_LAT = 36.586125; DEFAULT_LNG = 116.9662; TIMEZONE_OFFSET = 8

WEATHER_SUN = 0; WEATHER_PARTLY = 1; WEATHER_CLOUD = 2
WEATHER_FOG = 3; WEATHER_RAIN = 4; WEATHER_SNOW = 5; WEATHER_THUNDER = 6

_WMO_MAP = {
    0:(WEATHER_SUN,"晴"),1:(WEATHER_PARTLY,"少云"),2:(WEATHER_PARTLY,"多云"),3:(WEATHER_CLOUD,"阴"),
    45:(WEATHER_FOG,"雾"),48:(WEATHER_FOG,"雾凇"),51:(WEATHER_RAIN,"小毛毛雨"),53:(WEATHER_RAIN,"毛毛雨"),
    55:(WEATHER_RAIN,"大毛毛雨"),56:(WEATHER_RAIN,"冻毛毛雨"),57:(WEATHER_RAIN,"大冻毛毛雨"),
    61:(WEATHER_RAIN,"小雨"),63:(WEATHER_RAIN,"中雨"),65:(WEATHER_RAIN,"大雨"),
    66:(WEATHER_RAIN,"冻雨"),67:(WEATHER_RAIN,"大冻雨"),71:(WEATHER_SNOW,"小雪"),73:(WEATHER_SNOW,"中雪"),
    75:(WEATHER_SNOW,"大雪"),77:(WEATHER_SNOW,"雪粒"),80:(WEATHER_RAIN,"阵雨"),81:(WEATHER_RAIN,"中阵雨"),
    82:(WEATHER_RAIN,"大阵雨"),85:(WEATHER_SNOW,"小阵雪"),86:(WEATHER_SNOW,"大阵雪"),
    95:(WEATHER_THUNDER,"雷暴"),96:(WEATHER_THUNDER,"冰雹雷暴"),99:(WEATHER_THUNDER,"大冰雹雷暴"),
}

# ========== 工具函数 ==========

def fmt_time(sec):
    m, s = divmod(int(sec), 60)
    return f"{m:02d}:{s:02d}"

def auto_orient(img):
    try: return ImageOps.exif_transpose(img)
    except Exception: return img

def get_exif_datetime(image_path):
    try:
        img = Image.open(image_path); exif = img._getexif()
        if exif:
            for tid, val in exif.items():
                tn = TAGS.get(tid, tid)
                if tn in ("DateTimeOriginal", "DateTime"):
                    return datetime.strptime(val, "%Y:%m:%d %H:%M:%S")
        img.close()
    except Exception: pass
    return None

def get_filename_datetime(filepath):
    m = FILENAME_TIME_PATTERN.search(Path(filepath).stem)
    if m:
        ds, ts = m.groups()
        try: return datetime.strptime(f"{ds}_{ts}", "%Y%m%d_%H%M%S")
        except ValueError: pass
    return None

def get_file_mtime(filepath):
    return datetime.fromtimestamp(os.path.getmtime(filepath))

def get_photo_time(filepath):
    dt = get_exif_datetime(filepath)
    if dt: return dt
    dt = get_filename_datetime(filepath)
    if dt: return dt
    return get_file_mtime(filepath)

def find_ffmpeg():
    for p in KNOWN_FFMPEG_PATHS:
        if p.is_file(): return str(p)
    if shutil.which("ffmpeg"): return "ffmpeg"
    for root in [Path.home()/"AppData", Path("C:/Program Files"), Path("C:/Program Files (x86)")]:
        if not root.exists(): continue
        for f in root.rglob("ffmpeg.exe"): return str(f)
    return None

# ========== 天气 API ==========

def fetch_weather(lat, lng, start, end):
    ck = f"om_{lat:.2f}_{lng:.2f}_{start}_{end}"
    if WEATHER_CACHE_FILE.exists():
        try:
            cache = json.loads(WEATHER_CACHE_FILE.read_text(encoding="utf-8"))
            if ck in cache and time.time()-cache[ck]["ts"]<86400:
                return cache[ck]["data"]
        except Exception: pass
    try:
        resp = requests.get("https://archive-api.open-meteo.com/v1/archive", params={
            "latitude":lat,"longitude":lng,"start_date":start,"end_date":end,
            "hourly":"temperature_2m,weather_code","timezone":"Asia/Shanghai"}, timeout=30)
        resp.raise_for_status()
        d = resp.json()["hourly"]
        result = {}
        for ts, tp, cd in zip(d["time"],d["temperature_2m"],d["weather_code"]):
            wt,desc = _WMO_MAP.get(cd,(WEATHER_CLOUD,"未知"))
            result[ts] = (wt, desc, round(tp,1))
        c = {} if not WEATHER_CACHE_FILE.exists() else json.loads(WEATHER_CACHE_FILE.read_text(encoding="utf-8"))
        c[ck] = {"ts":time.time(),"data":result}
        WEATHER_CACHE_FILE.write_text(json.dumps(c,ensure_ascii=False),encoding="utf-8")
        return result
    except Exception: return None

# ========== 农历 API ==========

def fetch_lunar_day(date_str):
    if LUNAR_CACHE_FILE.exists():
        try:
            cache = json.loads(LUNAR_CACHE_FILE.read_text(encoding="utf-8"))
            if date_str in cache: return cache[date_str]
        except Exception: pass
    try:
        resp = requests.get(f"https://api.suol.cc/v1/nongli.php?date={date_str}", timeout=10)
        resp.raise_for_status()
        d = resp.json()
        lm, ld = d.get("lunar_month",""), d.get("lunar_day","")
        jq = d.get("jie_qi","null")
        jie_qi = jq if jq and jq!="null" else ""
        week_day = d.get("week_day","")
        holiday = d.get("holiday","")
        if isinstance(holiday,dict): holiday = holiday.get("name","")
        result = {"lunar":f"{lm}{ld}","jie_qi":jie_qi,"week":week_day,"holiday":str(holiday) if holiday else ""}
        c = {} if not LUNAR_CACHE_FILE.exists() else json.loads(LUNAR_CACHE_FILE.read_text(encoding="utf-8"))
        c[date_str] = result
        LUNAR_CACHE_FILE.write_text(json.dumps(c,ensure_ascii=False),encoding="utf-8")
        return result
    except Exception:
        return {"lunar":"?","jie_qi":"","week":"?","holiday":""}

def build_lunar_line(li):
    parts = [li["lunar"]]
    if li["jie_qi"]: parts.append(li["jie_qi"])
    if li["holiday"]: parts.append(li["holiday"])
    parts.append(li["week"])
    return "，".join(parts)

# ========== 日出日落 ==========

def query_sun_times(lat, lng, date_str):
    try:
        resp = requests.get("https://api.sunrise-sunset.org/json",
                           params={"lat":lat,"lng":lng,"date":date_str,"formatted":0},timeout=10)
        resp.raise_for_status()
        d = resp.json()
        if d.get("status")!="OK": return None
        r = d["results"]
        sr_utc = datetime.fromisoformat(r["sunrise"].replace("Z","+00:00"))
        ss_utc = datetime.fromisoformat(r["sunset"].replace("Z","+00:00"))
        tz = timezone(timedelta(hours=TIMEZONE_OFFSET))
        return {"sunrise":sr_utc.astimezone(tz).replace(tzinfo=None),
                "sunset":ss_utc.astimezone(tz).replace(tzinfo=None)}
    except Exception: return None

def get_all_sun_times(lat, lng, dates):
    cache = {} if not SUN_CACHE_FILE.exists() else json.loads(SUN_CACHE_FILE.read_text(encoding="utf-8"))
    result = {}; need = []
    for d in dates:
        key = d.strftime("%Y-%m-%d")
        if key in cache: result[key]=cache[key]
        else: need.append(d)
    if need:
        for d in need:
            key = d.strftime("%Y-%m-%d")
            st = query_sun_times(lat,lng,key)
            v = {"sunrise":st["sunrise"].isoformat(),"sunset":st["sunset"].isoformat()} if st else \
                {"sunrise":d.replace(hour=5,minute=30).isoformat(),"sunset":d.replace(hour=18,minute=30).isoformat()}
            cache[key]=v; result[key]=v
        SUN_CACHE_FILE.write_text(json.dumps(cache,ensure_ascii=False),encoding="utf-8")
    return result

def filter_night_photos(photo_info, sun_times):
    st = {}
    for k,v in sun_times.items():
        st[k] = {"sunrise":datetime.fromisoformat(v["sunrise"]),
                 "sunset":datetime.fromisoformat(v["sunset"])}
    all_dates = sorted(set(dt.strftime("%Y-%m-%d") for dt,_ in photo_info))
    keep = set()
    for ds in all_dates:
        if ds not in st: continue
        sr,ss = st[ds]["sunrise"],st[ds]["sunset"]
        day = [(dt,fp) for dt,fp in photo_info if dt.strftime("%Y-%m-%d")==ds]
        if not day: continue
        before = [(dt,fp) for dt,fp in day if dt<sr]
        lb = before[-1] if before else day[0]
        after = [(dt,fp) for dt,fp in day if dt>ss]
        fa = after[0] if after else day[-1]
        start,end = min(lb[0],fa[0]),max(lb[0],fa[0])
        for dt,fp in day:
            if start<=dt<=end: keep.add(fp)
    return [(dt,fp) for dt,fp in photo_info if fp in keep]

# ========== 防闪烁 ==========

def calculate_brightness(img_array: np.ndarray) -> float:
    luminance = (0.299*img_array[:,:,0].astype(np.float64) +
                 0.587*img_array[:,:,1].astype(np.float64) +
                 0.114*img_array[:,:,2].astype(np.float64))
    return float(np.mean(luminance))

def smooth_brightness(brightness_list, window=SMOOTH_WINDOW):
    n = len(brightness_list)
    smoothed = [0.0] * n
    for i in range(n):
        start = max(0, i - window)
        end = min(n, i + window + 1)
        smoothed[i] = sum(brightness_list[start:end]) / (end - start)
    return smoothed

def apply_exposure_correction(img_array, orig_b, target_b):
    if abs(orig_b - target_b) < 0.5:
        return img_array
    ratio = target_b / max(orig_b, 1.0)
    ratio = max(0.5, min(2.0, ratio))
    return (img_array.astype(np.float64) * ratio).clip(0, 255).astype(np.uint8)

# ========== 天气图标绘制 ==========

def _draw_sun(dr,cx,cy,r):
    dr.ellipse([cx-r,cy-r,cx+r,cy+r],fill=(255,220,50))
    for ag in range(0,360,45):
        rd=math.radians(ag); r2=int(r*1.35)
        dr.line([cx+int((r+2)*math.cos(rd)),cy+int((r+2)*math.sin(rd)),
                 cx+int(r2*math.cos(rd)),cy+int(r2*math.sin(rd))],fill=(255,220,50),width=max(2,r//5))
def _draw_cloud(dr,cx,cy,r,color=(180,190,200)):
    dr.ellipse([cx-r,cy-r//2,cx+r,cy+r//2],fill=color)
    dr.ellipse([cx-r//2,cy-r,cx+r//2,cy+r//3],fill=color)
    dr.ellipse([cx-r//3,cy-r*2//3,cx+r*2//3,cy],fill=color)
def _draw_rain(dr,cx,cy,r,color=(80,160,255)):
    w,h=max(1,r//6),max(2,r//3); sp=r*2//4
    for i in range(4): dx=cx-r+int(sp*(i+.5)); dr.line([dx,cy-h,dx,cy+h],fill=color,width=w)
def _draw_snow(dr,cx,cy,r,color=(200,220,240)):
    rr=max(2,r//5)
    for ox in[-r//2,-r//6,r//6,r//2]: dr.ellipse([cx+ox-rr,cy-rr,cx+ox+rr,cy+rr],fill=color)
def _draw_lightning(dr,cx,cy,r,color=(255,220,40)):
    dr.polygon([(cx+r//3,cy-r),(cx-r//6,cy-r//4),(cx+r//10,cy-r//4),
                (cx-r//3,cy+r),(cx+r//6,cy+r//4),(cx-r//10,cy+r//4)],fill=color)
def _draw_fog(dr,cx,cy,r,color=(170,175,180)):
    w=max(1,r//10)
    for i in range(3): dr.line([cx-r,cy+(i-1)*r//2,cx+r,cy+(i-1)*r//2],fill=color,width=w)

def draw_weather_icon(img, wtype, x, y, size):
    dr = ImageDraw.Draw(img); r=size//2; cx,cy=x+r,y+r
    if wtype==WEATHER_SUN: _draw_sun(dr,cx,cy,r)
    elif wtype==WEATHER_PARTLY: _draw_sun(dr,cx-r//3,cy-r//4,r*2//3); _draw_cloud(dr,cx+r//3,cy+r//4,r*2//3)
    elif wtype==WEATHER_CLOUD: _draw_cloud(dr,cx,cy,r)
    elif wtype==WEATHER_FOG: _draw_cloud(dr,cx,cy-r//4,r,(185,190,195)); _draw_fog(dr,cx,cy+r//2,r)
    elif wtype==WEATHER_RAIN: _draw_cloud(dr,cx,cy-r//3,r); _draw_rain(dr,cx,cy+r//3,r)
    elif wtype==WEATHER_SNOW: _draw_cloud(dr,cx,cy-r//3,r); _draw_snow(dr,cx,cy+r//3,r)
    elif wtype==WEATHER_THUNDER: _draw_cloud(dr,cx,cy-r//3,r,(150,150,160)); _draw_lightning(dr,cx,cy+r//3,r)
    return size

def _load_font(size):
    for fp in["C:/Windows/Fonts/msyh.ttc","C:/Windows/Fonts/simsun.ttc","C:/Windows/Fonts/arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf","/System/Library/Fonts/PingFang.ttc"]:
        if os.path.isfile(fp):
            try: return ImageFont.truetype(fp,size)
            except Exception: continue
    return ImageFont.load_default()

def draw_overlay(img, wtype, wdesc, temp, lunar_line, dt_str, width, height):
    dr = ImageDraw.Draw(img)
    fs = max(12,int(width*FONT_SIZE_RATIO)); font=_load_font(fs)
    icon_sz = int(fs*1.2)
    wline = f"{wdesc} {temp}°C"
    lines = [wline, lunar_line, dt_str]
    metrics = [(dr.textbbox((0,0),ln,font=font)[2]-dr.textbbox((0,0),ln,font=font)[0],
                dr.textbbox((0,0),ln,font=font)[3]-dr.textbbox((0,0),ln,font=font)[1]) for ln in lines]
    lh = max(h for _,h in metrics); gap=lh//4
    th = sum(h for _,h in metrics)+gap*(len(lines)-1)
    mx,my=int(width*MARGIN_RATIO),int(height*MARGIN_RATIO); so=max(1,fs//24)
    y0=height-th-my
    ie=icon_sz+gap
    base_x=width-(ie+metrics[0][0])-mx; base_y=y0
    draw_weather_icon(img,wtype,base_x,base_y+(lh-icon_sz)//2,icon_sz)
    dr.text((base_x+ie+so,base_y+so),lines[0],fill=SHADOW_COLOR,font=font)
    dr.text((base_x+ie,base_y),lines[0],fill=TEXT_COLOR,font=font)
    for i in range(1,3):
        w2=metrics[i][0]; x2=width-w2-mx; y2=y0+i*(lh+gap)
        dr.text((x2+so,y2+so),lines[i],fill=SHADOW_COLOR,font=font)
        dr.text((x2,y2),lines[i],fill=TEXT_COLOR,font=font)
    return img

# ========== ffmpeg 编码 ==========

def run_ffmpeg(fexe, args, total_frames, log_callback=None):
    cmd = [fexe]+args
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    last = -1; t0 = time.perf_counter()
    def reader():
        nonlocal last
        try:
            for line in proc.stderr:
                m = re.search(r"frame=\s*(\d+)", line)
                if m: last = int(m.group(1))
        except Exception: pass
    threading.Thread(target=reader, daemon=True).start()
    while proc.poll() is None:
        el = time.perf_counter()-t0
        if last>0:
            pct = min(last/total_frames*100,100)
            eta = (el/last)*(total_frames-last) if last else 0
            msg = f"  编码: {last}/{total_frames} ({pct:.0f}%) | 耗时:{fmt_time(el)} | 剩余:{fmt_time(eta)}"
        else:
            msg = f"  编码: 初始化中... | 耗时:{fmt_time(el)}"
        if log_callback: log_callback(msg)
        time.sleep(0.5)
    proc.wait(); el = time.perf_counter()-t0
    if proc.returncode != 0:
        try:
            for line in (proc.stderr.read() or "").strip().split("\n")[-5:]:
                if log_callback: log_callback(f"  错误:{line}")
        except Exception: pass
        raise RuntimeError("ffmpeg 编码失败")
    return el

# ========== GUI 应用 ==========

class App:
    def __init__(self, root):
        self.root = root
        self.root.title("V4 - Photo to Video (防闪烁)")
        self.root.geometry("920x720")
        self.root.resizable(True, True)

        style = ttk.Style(); style.theme_use("clam")

        main_frame = ttk.Frame(root, padding=10)
        main_frame.pack(fill="both", expand=True)

        left_frame = ttk.LabelFrame(main_frame, text="照片标注", padding=10)
        left_frame.pack(side="left", fill="both", expand=True, padx=(0,5))

        right_frame = ttk.LabelFrame(main_frame, text="视频合成 (V4: 防闪烁)", padding=10)
        right_frame.pack(side="right", fill="both", expand=True, padx=(5,0))

        # ---- 左栏 ----
        row = 0
        ttk.Label(left_frame, text="天气 API:").grid(row=row, column=0, sticky="w", pady=2)
        self.weather_api_var = tk.StringVar(value="Open-Meteo")
        ttk.Combobox(left_frame, textvariable=self.weather_api_var,
                     values=["Open-Meteo"], state="readonly", width=20).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        ttk.Label(left_frame, text="坐标 (lat,lng):").grid(row=row, column=0, sticky="w", pady=2)
        cf = ttk.Frame(left_frame); cf.grid(row=row, column=1, sticky="w", pady=2)
        self.lat_var = tk.StringVar(value=str(DEFAULT_LAT))
        self.lng_var = tk.StringVar(value=str(DEFAULT_LNG))
        ttk.Entry(cf, textvariable=self.lat_var, width=10).pack(side="left")
        ttk.Label(cf, text=" , ").pack(side="left")
        ttk.Entry(cf, textvariable=self.lng_var, width=10).pack(side="left")
        row += 1

        ttk.Label(left_frame, text="农历 API:").grid(row=row, column=0, sticky="w", pady=2)
        self.lunar_api_var = tk.StringVar(value="慕名 (suol.cc)")
        ttk.Combobox(left_frame, textvariable=self.lunar_api_var,
                     values=["慕名 (suol.cc)"], state="readonly", width=20).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        ttk.Label(left_frame, text="标注范围:").grid(row=row, column=0, sticky="w", pady=2)
        self.annotate_range_var = tk.StringVar(value="未标注照片")
        ttk.Combobox(left_frame, textvariable=self.annotate_range_var,
                     values=["全部照片", "未标注照片"], state="readonly", width=20).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        ttk.Label(left_frame, text="输出文件夹:").grid(row=row, column=0, sticky="w", pady=2)
        of = ttk.Frame(left_frame); of.grid(row=row, column=1, sticky="w", pady=2)
        self.annotate_output_var = tk.StringVar(value=str(ANNOTATED_FOLDER))
        ttk.Entry(of, textvariable=self.annotate_output_var, width=25).pack(side="left")
        ttk.Button(of, text="...", width=3, command=self.browse_annotate_output).pack(side="left", padx=2)
        row += 1

        ttk.Separator(left_frame, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1

        self.annotate_btn = ttk.Button(left_frame, text="开始标注", command=self.start_annotation)
        self.annotate_btn.grid(row=row, column=0, columnspan=2, pady=5)
        row += 1

        self.annotate_progress = scrolledtext.ScrolledText(left_frame, height=12, width=40, state="disabled", font=("Consolas",9))
        self.annotate_progress.grid(row=row, column=0, columnspan=2, sticky="ew", pady=5)
        left_frame.columnconfigure(1, weight=1)

        # ---- 右栏 ----
        row = 0
        ttk.Label(right_frame, text="照片范围:").grid(row=row, column=0, sticky="w", pady=2)
        self.range_var = tk.StringVar(value="白天")
        ttk.Combobox(right_frame, textvariable=self.range_var,
                     values=["全部", "白天"], state="readonly", width=15).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        ttk.Label(right_frame, text="照片来源:").grid(row=row, column=0, sticky="w", pady=2)
        self.source_var = tk.StringVar(value="标注文件夹")
        ttk.Combobox(right_frame, textvariable=self.source_var,
                     values=["标注文件夹", "原版文件夹"], state="readonly", width=15).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        ttk.Label(right_frame, text="输出视频名称:").grid(row=row, column=0, sticky="w", pady=2)
        self.output_name_var = tk.StringVar(value=self.load_last_output_name())
        ttk.Entry(right_frame, textvariable=self.output_name_var, width=25).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        ttk.Label(right_frame, text="坐标 (lat,lng):").grid(row=row, column=0, sticky="w", pady=2)
        cf2 = ttk.Frame(right_frame); cf2.grid(row=row, column=1, sticky="w", pady=2)
        self.vlat_var = tk.StringVar(value=str(DEFAULT_LAT))
        self.vlng_var = tk.StringVar(value=str(DEFAULT_LNG))
        ttk.Entry(cf2, textvariable=self.vlat_var, width=10).pack(side="left")
        ttk.Label(cf2, text=" , ").pack(side="left")
        ttk.Entry(cf2, textvariable=self.vlng_var, width=10).pack(side="left")
        row += 1

        ttk.Separator(right_frame, orient="horizontal").grid(row=row, column=0, columnspan=2, sticky="ew", pady=10)
        row += 1

        self.compose_btn = ttk.Button(right_frame, text="合成视频 (含防闪烁)", command=self.start_compose)
        self.compose_btn.grid(row=row, column=0, columnspan=2, pady=5)
        row += 1

        self.compose_progress = scrolledtext.ScrolledText(right_frame, height=12, width=42, state="disabled", font=("Consolas",9))
        self.compose_progress.grid(row=row, column=0, columnspan=2, sticky="ew", pady=5)
        right_frame.columnconfigure(1, weight=1)

        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(root, textvariable=self.status_var, relief="sunken", anchor="w").pack(side="bottom", fill="x")

    # ========== 辅助 ==========

    def load_last_output_name(self):
        if CONFIG_FILE.exists():
            try: return json.loads(CONFIG_FILE.read_text(encoding="utf-8")).get("last_output_name","")
            except Exception: pass
        return ""

    def save_last_output_name(self, name):
        cfg = {}
        if CONFIG_FILE.exists():
            try: cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except Exception: pass
        cfg["last_output_name"] = name
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    def log_annotate(self, msg):
        self.annotate_progress.configure(state="normal")
        self.annotate_progress.insert("end", msg + "\n")
        self.annotate_progress.see("end")
        self.annotate_progress.configure(state="disabled")
        self.root.update_idletasks()

    def log_compose(self, msg):
        self.compose_progress.configure(state="normal")
        self.compose_progress.insert("end", msg + "\n")
        self.compose_progress.see("end")
        self.compose_progress.configure(state="disabled")
        self.root.update_idletasks()

    def set_status(self, msg):
        self.status_var.set(msg)
        self.root.update_idletasks()

    def browse_annotate_output(self):
        folder = filedialog.askdirectory(initialdir=self.annotate_output_var.get())
        if folder: self.annotate_output_var.set(folder)

    # ========== 标注流程 (同 V3) ==========

    def start_annotation(self):
        self.annotate_btn.configure(state="disabled")
        self.annotate_progress.configure(state="normal")
        self.annotate_progress.delete("1.0", "end")
        self.annotate_progress.configure(state="disabled")
        threading.Thread(target=self._do_annotation, daemon=True).start()

    def _do_annotation(self):
        try:
            self.set_status("标注中...")
            output_dir = Path(self.annotate_output_var.get())
            output_dir.mkdir(parents=True, exist_ok=True)
            lat = float(self.lat_var.get()); lng = float(self.lng_var.get())

            originals = sorted(f for f in ORIGINAL_FOLDER.iterdir()
                               if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS)
            if not originals:
                self.log_annotate("[错误] 原版照片文件夹为空"); return

            range_val = self.annotate_range_var.get()
            to_annotate = []
            for f in originals:
                dest = output_dir / f.name
                if range_val == "未标注照片" and dest.exists():
                    continue
                to_annotate.append(f)

            if not to_annotate:
                self.log_annotate("[信息] 所有照片已标注"); self.set_status("就绪"); return

            self.log_annotate(f"待标注: {len(to_annotate)}/{len(originals)} 张")
            self.log_annotate("解析拍摄时间...")
            info = [(get_photo_time(f), f) for f in to_annotate]; info.sort(key=lambda x: x[0])
            ss = info[0][0].strftime("%Y-%m-%d"); es = info[-1][0].strftime("%Y-%m-%d")

            self.log_annotate(f"查询天气 ({ss}~{es})...")
            wdata = fetch_weather(lat, lng, ss, es)
            if wdata is None: self.log_annotate("[错误] 天气查询失败"); return
            self.log_annotate(f"天气: {len(wdata)}h 记录")

            unique_dates = sorted(set(dt.strftime("%Y-%m-%d") for dt, _ in info))
            lunar_map = {d: fetch_lunar_day(d) for d in unique_dates}
            self.log_annotate(f"农历: {len(unique_dates)} 天已加载")

            with Image.open(info[0][1]) as im:
                im = auto_orient(im); w, h = im.size
            self.log_annotate(f"尺寸: {w}x{h}")

            self.log_annotate("开始标注...")
            t0 = time.perf_counter(); total = len(info)
            for idx, (dt, fp) in enumerate(info, 1):
                hk = dt.strftime("%Y-%m-%dT%H:00"); wi = wdata.get(hk)
                if wi is None:
                    prev = (dt - timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
                    wi = wdata.get(prev, (WEATHER_CLOUD, "未知", 999))
                wtype, wdesc, wtmp = wi
                ds = dt.strftime("%Y-%m-%d")
                li = lunar_map.get(ds, {"lunar":"?","jie_qi":"","week":"?","holiday":""})
                lunar_line = build_lunar_line(li)
                with Image.open(fp) as im:
                    im = auto_orient(im)
                    if im.size != (w, h): im = im.resize((w, h), Image.LANCZOS)
                    im = im.convert("RGB")
                    im = draw_overlay(im, wtype, wdesc, wtmp, lunar_line, dt.strftime(TIMESTAMP_FORMAT), w, h)
                    im.save(output_dir / fp.name, "JPEG", quality=95)
                if idx % 20 == 0 or idx == total:
                    el = time.perf_counter() - t0; pct = idx/total*100
                    eta = (el/idx)*(total-idx) if idx else 0
                    self.log_annotate(f"  标注: {idx}/{total} ({pct:.0f}%) | 耗时:{fmt_time(el)} | 剩余:{fmt_time(eta)}")
            el = time.perf_counter() - t0
            self.log_annotate(f"[完成] {total} 张 → {output_dir} | 总耗时: {fmt_time(el)}")
            self.set_status(f"标注完成 — {total} 张 | {fmt_time(el)}")
        except Exception as e:
            self.log_annotate(f"[异常] {e}"); self.set_status(f"失败: {e}")
        finally:
            self.root.after(0, lambda: self.annotate_btn.configure(state="normal"))

    # ========== 合成流程 (V4: +防闪烁) ==========

    def start_compose(self):
        self.compose_btn.configure(state="disabled")
        self.compose_progress.configure(state="normal")
        self.compose_progress.delete("1.0", "end")
        self.compose_progress.configure(state="disabled")
        threading.Thread(target=self._do_compose, daemon=True).start()

    def _do_compose(self):
        try:
            self.set_status("合成中...")
            self.log_compose("=" * 50)
            self.log_compose("  V4 视频合成 (防闪烁)")
            self.log_compose("=" * 50)

            use_annotated = (self.source_var.get() == "标注文件夹")
            daytime_only = (self.range_var.get() == "白天")
            output_name = (self.output_name_var.get().strip() or "output_v4").strip()
            if not output_name.endswith(".mp4"): output_name += ".mp4"
            self.save_last_output_name(output_name)
            output_path = ROOT_FOLDER / output_name
            lat = float(self.vlat_var.get()); lng = float(self.vlng_var.get())

            source_folder = ANNOTATED_FOLDER if use_annotated else ORIGINAL_FOLDER
            if not source_folder.exists() or not any(
                f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS for f in source_folder.iterdir()
            ):
                self.log_compose(f"[错误] {'标注' if use_annotated else '原版'}文件夹没有照片")
                return

            files = sorted(f for f in source_folder.iterdir()
                           if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS)
            self.log_compose(f"来源: {'标注' if use_annotated else '原版'} ({len(files)} 张)")

            self.log_compose("解析拍摄时间...")
            info = [(get_photo_time(f), f) for f in files]; info.sort(key=lambda x: x[0])
            self.log_compose(f"时间: {info[0][0].strftime('%Y-%m-%d %H:%M')} ~ {info[-1][0].strftime('%Y-%m-%d %H:%M')}")

            # 白天过滤
            if daytime_only:
                unique_dates = sorted(set(dt.strftime("%Y-%m-%d") for dt, _ in info))
                date_objs = [datetime.strptime(d, "%Y-%m-%d") for d in unique_dates]
                sun_times = get_all_sun_times(lat, lng, date_objs)
                orig_count = len(info)
                info = filter_night_photos(info, sun_times)
                self.log_compose(f"白天过滤: {len(info)}/{orig_count} 张 (移除 {orig_count-len(info)})")

            if not info: self.log_compose("[错误] 过滤后无照片"); return
            total = len(info)
            self.log_compose(f"总帧数: {total} | 预计: {total/FPS:.1f}s @{FPS}fps")

            # 参考尺寸
            with Image.open(info[0][1]) as im:
                w, h = auto_orient(im).size
            self.log_compose(f"尺寸: {w}x{h}")

            # ffmpeg
            fexe = find_ffmpeg()
            if fexe is None: self.log_compose("[错误] 未找到 ffmpeg"); return
            self.log_compose(f"ffmpeg: {fexe}")

            # ===== V4 防闪烁 =====
            self.log_compose(f"\n防闪烁: 窗口 ±{SMOOTH_WINDOW} 张")
            self.log_compose("  阶段1: 计算各帧亮度...")
            tb0 = time.perf_counter()
            original_brightness = []
            for idx, (dt, fp) in enumerate(info, 1):
                with Image.open(fp) as im:
                    im = auto_orient(im)
                    if im.size != (w, h): im = im.resize((w, h), Image.LANCZOS)
                    arr = np.array(im.convert("RGB"))
                original_brightness.append(calculate_brightness(arr))
                if idx % 40 == 0 or idx == total:
                    self.log_compose(f"    亮度: {idx}/{total} ({idx*100//total}%)")

            self.log_compose("  阶段2: 滑动窗口平滑...")
            smoothed = smooth_brightness(original_brightness)
            orig_std = float(np.std(original_brightness))
            diff_std = float(np.std(np.array(smoothed) - np.array(original_brightness)))
            self.log_compose(f"    原亮度 σ: {orig_std:.1f} → 偏差 σ: {diff_std:.2f} "
                             f"({'闪烁减少' if diff_std<orig_std*0.5 else '亮度较均'})")
            t_b = time.perf_counter() - tb0
            self.log_compose(f"  防闪烁耗时: {fmt_time(t_b)}")

            # 准备序列 + 曝光校正
            tmp = Path(tempfile.mkdtemp(prefix="osnap_v4_"))
            try:
                self.log_compose("\n准备图片序列 (曝光校正)...")
                digits = max(4, len(str(total)))
                td0 = time.perf_counter()
                for idx, (dt, fp) in enumerate(info, 1):
                    with Image.open(fp) as im:
                        im = auto_orient(im)
                        if im.size != (w, h): im = im.resize((w, h), Image.LANCZOS)
                        arr = np.array(im.convert("RGB"))
                        # 曝光校正
                        orig_b = original_brightness[idx-1]
                        target_b = smoothed[idx-1]
                        if abs(orig_b - target_b) > 1.0:
                            arr = apply_exposure_correction(arr, orig_b, target_b)
                        im = Image.fromarray(arr)
                        im.save(tmp / f"seq_{idx:0{digits}d}.jpg", "JPEG", quality=95)
                    if idx % 40 == 0 or idx == total:
                        el = time.perf_counter()-td0
                        self.log_compose(f"  准备: {idx}/{total} ({idx*100//total}%)")
                t_prep = time.perf_counter() - td0
                self.log_compose(f"准备耗时: {fmt_time(t_prep)}")

                self.log_compose("\nffmpeg 编码中...")
                pat = str(tmp / f"seq_%0{digits}d.jpg")
                args = ["-y", "-framerate", str(FPS), "-i", pat,
                        "-c:v", "libx264", "-preset", "medium", "-crf", "23",
                        "-pix_fmt", "yuv420p", str(output_path)]

                def log_cb(msg):
                    self.root.after(0, lambda: self.log_compose(msg))
                t_e = run_ffmpeg(fexe, args, total, log_callback=log_cb)
                self.log_compose(f"编码耗时: {fmt_time(t_e)}")

            finally:
                shutil.rmtree(tmp, ignore_errors=True)

            if output_path.exists():
                mb = output_path.stat().st_size / (1024*1024)
                self.log_compose("=" * 50)
                self.log_compose(f"  [完成] {output_path.name}")
                self.log_compose(f"  帧:{total} | 时长:{total/FPS:.1f}s | 大小:{mb:.1f}MB")
                self.log_compose(f"  防闪烁: 窗口±{SMOOTH_WINDOW} | σ {orig_std:.1f}→{diff_std:.2f}")
                self.set_status(f"完成 — {output_path.name}")
            else:
                self.log_compose("[错误] 输出文件未生成"); self.set_status("合成失败")

        except Exception as e:
            self.log_compose(f"[异常] {e}"); self.set_status(f"失败: {e}")
        finally:
            self.root.after(0, lambda: self.compose_btn.configure(state="normal"))

# ========== 入口 ==========

def main():
    root = tk.Tk()
    App(root)
    root.mainloop()

if __name__ == "__main__":
    main()