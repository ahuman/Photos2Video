"""
V3.1 - Photo to Video (GUI 版)
功能：在 V3 基础上增加日历日期时间范围选择
  左：【照片标注】选择 API → 日历点选日期时间起止范围 → 批量标注照片
  右：【视频合成】选择照片范围 + 日历点选日期时间起止范围 + 输出名称 → 合成视频
依赖：ffmpeg, pillow, requests, tkcalendar, tkinter (内置)
用法：pip install tkcalendar && python v3_1_photos_to_video.py
"""

import os, sys, re, json, subprocess, shutil, tempfile, time, threading, math
from pathlib import Path
from datetime import datetime, timedelta, timezone
from PIL import Image, ImageDraw, ImageFont, ImageOps
from PIL.ExifTags import TAGS
import requests
import tkinter as tk
from tkinter import ttk, scrolledtext, filedialog, messagebox
from tkcalendar import DateEntry

# ===== 全局配置 =====
ROOT_FOLDER = Path(__file__).parent
ORIGINAL_FOLDER = ROOT_FOLDER / "原版照片"
ANNOTATED_FOLDER = ROOT_FOLDER / "标注照片"
CONFIG_FILE = ROOT_FOLDER / ".v3_1_config.json"

WEATHER_CACHE_FILE = ROOT_FOLDER / ".weather_cache.json"
LUNAR_CACHE_FILE = ROOT_FOLDER / ".lunar_cache.json"
SUN_CACHE_FILE = ROOT_FOLDER / ".sun_cache.json"

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif"}
FILENAME_TIME_PATTERN = re.compile(r"(\d{8})_(\d{6})")

FPS = 24
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"
FONT_SIZE_RATIO = 1 / 60
MARGIN_RATIO = 0.03
TEXT_COLOR = (255, 255, 255)
SHADOW_COLOR = (0, 0, 0)

KNOWN_FFMPEG_PATHS = [
    Path("E:/APP_Lite/ffmpeg-master-latest-win64-gpl-shared/bin/ffmpeg.exe"),
    Path.home() / "AppData/Local/Programs/xiezuo/resources/ffmpeg/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/backup/ffmpeg.exe",
]

DEFAULT_LAT = 36.586125
DEFAULT_LNG = 116.9662
TIMEZONE_OFFSET = 8

# 天气 / WMO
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
    cache = {}
    if SUN_CACHE_FILE.exists():
        try: cache = json.loads(SUN_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception: pass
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
        try: SUN_CACHE_FILE.write_text(json.dumps(cache,ensure_ascii=False),encoding="utf-8")
        except Exception: pass
    return result

def filter_daytime_photos(photo_info, sun_times):
    """保留「日出前最后一张」到「日落后第一张」之间的照片（夜间+过渡）"""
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
            msg = f"编码: {last}/{total_frames} ({pct:.0f}%) | 耗时:{fmt_time(el)} | 剩余:{fmt_time(eta)}"
        else:
            msg = f"编码: 初始化中... | 耗时:{fmt_time(el)}"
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
        self.root.title("V3.1 - Photo to Video (日历选择)")
        self.root.geometry("960x800")
        self.root.resizable(True, True)

        # 样式
        style = ttk.Style()
        style.theme_use("clam")

        # 主容器
        main_frame = ttk.Frame(root, padding=10)
        main_frame.pack(fill="both", expand=True)

        # 分左右两栏
        left_frame = ttk.LabelFrame(main_frame, text="照片标注", padding=10)
        left_frame.pack(side="left", fill="both", expand=True, padx=(0,5))

        right_frame = ttk.LabelFrame(main_frame, text="视频合成", padding=10)
        right_frame.pack(side="right", fill="both", expand=True, padx=(5,0))

        # ---- 左栏：照片标注 ----
        row = 0

        # 天气 API
        ttk.Label(left_frame, text="天气 API:").grid(row=row, column=0, sticky="w", pady=2)
        self.weather_api_var = tk.StringVar(value="Open-Meteo")
        ttk.Combobox(left_frame, textvariable=self.weather_api_var,
                     values=["Open-Meteo"], state="readonly", width=20).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        # 坐标
        ttk.Label(left_frame, text="坐标 (lat,lng):").grid(row=row, column=0, sticky="w", pady=2)
        coord_frame = ttk.Frame(left_frame)
        coord_frame.grid(row=row, column=1, sticky="w", pady=2)
        self.lat_var = tk.StringVar(value=str(DEFAULT_LAT))
        self.lng_var = tk.StringVar(value=str(DEFAULT_LNG))
        ttk.Entry(coord_frame, textvariable=self.lat_var, width=10).pack(side="left")
        ttk.Label(coord_frame, text=" , ").pack(side="left")
        ttk.Entry(coord_frame, textvariable=self.lng_var, width=10).pack(side="left")
        row += 1

        # 农历 API
        ttk.Label(left_frame, text="农历 API:").grid(row=row, column=0, sticky="w", pady=2)
        self.lunar_api_var = tk.StringVar(value="慕名 (suol.cc)")
        ttk.Combobox(left_frame, textvariable=self.lunar_api_var,
                     values=["慕名 (suol.cc)"], state="readonly", width=20).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        # 标注方式
        ttk.Label(left_frame, text="标注范围:").grid(row=row, column=0, sticky="w", pady=2)
        self.annotate_range_var = tk.StringVar(value="未标注照片")
        ttk.Combobox(left_frame, textvariable=self.annotate_range_var,
                     values=["全部照片", "未标注照片"], state="readonly", width=20).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        # ---- V3.1: 日历日期时间范围选择（标注） ----
        ttk.Label(left_frame, text="时间范围:").grid(row=row, column=0, sticky="w", pady=2)
        time_frame = ttk.Frame(left_frame)
        time_frame.grid(row=row, column=1, sticky="w", pady=2)

        self.annotate_time_enable_var = tk.BooleanVar(value=False)
        self.annotate_time_cb = ttk.Checkbutton(
            time_frame, text="启用", variable=self.annotate_time_enable_var,
            command=self._on_annotate_time_toggle)
        self.annotate_time_cb.pack(side="left", padx=(0, 8))

        # 起始日期控件
        ttk.Label(time_frame, text="起:").pack(side="left")
        self.annotate_start_date = DateEntry(time_frame, width=10, date_pattern="yyyy-mm-dd",
                                              state="disabled", locale="zh_CN")
        self.annotate_start_date.pack(side="left", padx=2)
        # 起始时间下拉
        self.annotate_start_hour_var = tk.StringVar(value="00")
        self.annotate_start_hour = ttk.Combobox(time_frame, textvariable=self.annotate_start_hour_var,
                                                 values=[f"{h:02d}" for h in range(24)], width=3, state="disabled")
        self.annotate_start_hour.pack(side="left")
        ttk.Label(time_frame, text=":").pack(side="left")
        self.annotate_start_min_var = tk.StringVar(value="00")
        self.annotate_start_min = ttk.Combobox(time_frame, textvariable=self.annotate_start_min_var,
                                                values=[f"{m:02d}" for m in range(0, 60, 5)], width=3, state="disabled")
        self.annotate_start_min.pack(side="left", padx=(0, 10))

        # 截止日期控件
        ttk.Label(time_frame, text="止:").pack(side="left")
        self.annotate_end_date = DateEntry(time_frame, width=10, date_pattern="yyyy-mm-dd",
                                            state="disabled", locale="zh_CN")
        self.annotate_end_date.pack(side="left", padx=2)
        self.annotate_end_hour_var = tk.StringVar(value="23")
        self.annotate_end_hour = ttk.Combobox(time_frame, textvariable=self.annotate_end_hour_var,
                                               values=[f"{h:02d}" for h in range(24)], width=3, state="disabled")
        self.annotate_end_hour.pack(side="left")
        ttk.Label(time_frame, text=":").pack(side="left")
        self.annotate_end_min_var = tk.StringVar(value="59")
        self.annotate_end_min = ttk.Combobox(time_frame, textvariable=self.annotate_end_min_var,
                                              values=[f"{m:02d}" for m in range(0, 60, 5)], width=3, state="disabled")
        self.annotate_end_min.pack(side="left")
        row += 1

        # 标注文件夹
        ttk.Label(left_frame, text="输出文件夹:").grid(row=row, column=0, sticky="w", pady=2)
        oframe = ttk.Frame(left_frame)
        oframe.grid(row=row, column=1, sticky="w", pady=2)
        self.annotate_output_var = tk.StringVar(value=str(ANNOTATED_FOLDER))
        ttk.Entry(oframe, textvariable=self.annotate_output_var, width=25).pack(side="left")
        ttk.Button(oframe, text="...", width=3, command=self.browse_annotate_output).pack(side="left", padx=2)
        row += 1

        ttk.Separator(left_frame, orient="horizontal").grid(row=row, column=0, columnspan=3, sticky="ew", pady=10)
        row += 1

        self.annotate_btn = ttk.Button(left_frame, text="开始标注", command=self.start_annotation)
        self.annotate_btn.grid(row=row, column=0, columnspan=3, pady=5)
        row += 1

        # 标注进度
        self.annotate_progress = scrolledtext.ScrolledText(left_frame, height=12, width=44, state="disabled", font=("Consolas",9))
        self.annotate_progress.grid(row=row, column=0, columnspan=3, sticky="ew", pady=5)
        left_frame.columnconfigure(1, weight=1)
        row += 1

        # ---- 右栏：视频合成 ----
        row = 0

        # 照片范围
        ttk.Label(right_frame, text="照片范围:").grid(row=row, column=0, sticky="w", pady=2)
        self.range_var = tk.StringVar(value="白天")
        ttk.Combobox(right_frame, textvariable=self.range_var,
                     values=["全部", "白天"], state="readonly", width=15).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        # 是否标注
        ttk.Label(right_frame, text="照片来源:").grid(row=row, column=0, sticky="w", pady=2)
        self.source_var = tk.StringVar(value="标注文件夹")
        ttk.Combobox(right_frame, textvariable=self.source_var,
                     values=["标注文件夹", "原版文件夹"], state="readonly", width=15).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        # ---- V3.1: 日历日期时间范围选择（合成） ----
        ttk.Label(right_frame, text="时间范围:").grid(row=row, column=0, sticky="w", pady=2)
        vtime_frame = ttk.Frame(right_frame)
        vtime_frame.grid(row=row, column=1, sticky="w", pady=2)

        self.compose_time_enable_var = tk.BooleanVar(value=False)
        self.compose_time_cb = ttk.Checkbutton(
            vtime_frame, text="启用", variable=self.compose_time_enable_var,
            command=self._on_compose_time_toggle)
        self.compose_time_cb.pack(side="left", padx=(0, 8))

        ttk.Label(vtime_frame, text="起:").pack(side="left")
        self.compose_start_date = DateEntry(vtime_frame, width=10, date_pattern="yyyy-mm-dd",
                                             state="disabled", locale="zh_CN")
        self.compose_start_date.pack(side="left", padx=2)
        self.compose_start_hour_var = tk.StringVar(value="00")
        self.compose_start_hour = ttk.Combobox(vtime_frame, textvariable=self.compose_start_hour_var,
                                                values=[f"{h:02d}" for h in range(24)], width=3, state="disabled")
        self.compose_start_hour.pack(side="left")
        ttk.Label(vtime_frame, text=":").pack(side="left")
        self.compose_start_min_var = tk.StringVar(value="00")
        self.compose_start_min = ttk.Combobox(vtime_frame, textvariable=self.compose_start_min_var,
                                               values=[f"{m:02d}" for m in range(0, 60, 5)], width=3, state="disabled")
        self.compose_start_min.pack(side="left", padx=(0, 10))

        ttk.Label(vtime_frame, text="止:").pack(side="left")
        self.compose_end_date = DateEntry(vtime_frame, width=10, date_pattern="yyyy-mm-dd",
                                           state="disabled", locale="zh_CN")
        self.compose_end_date.pack(side="left", padx=2)
        self.compose_end_hour_var = tk.StringVar(value="23")
        self.compose_end_hour = ttk.Combobox(vtime_frame, textvariable=self.compose_end_hour_var,
                                              values=[f"{h:02d}" for h in range(24)], width=3, state="disabled")
        self.compose_end_hour.pack(side="left")
        ttk.Label(vtime_frame, text=":").pack(side="left")
        self.compose_end_min_var = tk.StringVar(value="59")
        self.compose_end_min = ttk.Combobox(vtime_frame, textvariable=self.compose_end_min_var,
                                             values=[f"{m:02d}" for m in range(0, 60, 5)], width=3, state="disabled")
        self.compose_end_min.pack(side="left")
        row += 1

        # 输出视频名称
        ttk.Label(right_frame, text="输出视频名称:").grid(row=row, column=0, sticky="w", pady=2)
        self.output_name_var = tk.StringVar(value=self.load_last_output_name())
        ttk.Entry(right_frame, textvariable=self.output_name_var, width=25).grid(row=row, column=1, sticky="w", pady=2)
        row += 1

        # 坐标（合成用）
        ttk.Label(right_frame, text="坐标 (lat,lng):").grid(row=row, column=0, sticky="w", pady=2)
        cf2 = ttk.Frame(right_frame)
        cf2.grid(row=row, column=1, sticky="w", pady=2)
        self.vlat_var = tk.StringVar(value=str(DEFAULT_LAT))
        self.vlng_var = tk.StringVar(value=str(DEFAULT_LNG))
        ttk.Entry(cf2, textvariable=self.vlat_var, width=10).pack(side="left")
        ttk.Label(cf2, text=" , ").pack(side="left")
        ttk.Entry(cf2, textvariable=self.vlng_var, width=10).pack(side="left")
        row += 1

        ttk.Separator(right_frame, orient="horizontal").grid(row=row, column=0, columnspan=3, sticky="ew", pady=10)
        row += 1

        self.compose_btn = ttk.Button(right_frame, text="合成视频", command=self.start_compose)
        self.compose_btn.grid(row=row, column=0, columnspan=3, pady=5)
        row += 1

        # 合成进度
        self.compose_progress = scrolledtext.ScrolledText(right_frame, height=12, width=44, state="disabled", font=("Consolas",9))
        self.compose_progress.grid(row=row, column=0, columnspan=3, sticky="ew", pady=5)
        right_frame.columnconfigure(1, weight=1)

        # 状态栏
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(root, textvariable=self.status_var, relief="sunken", anchor="w").pack(side="bottom", fill="x")

    # ========== V3.1 时间范围启用/禁用切换 ==========

    def _set_widgets_state(self, widgets, state):
        """批量设置控件状态"""
        for w in widgets:
            try:
                w.configure(state=state)
            except Exception:
                pass

    def _on_annotate_time_toggle(self):
        """切换标注时间范围日历控件的启用状态"""
        widgets = [
            self.annotate_start_date, self.annotate_start_hour, self.annotate_start_min,
            self.annotate_end_date, self.annotate_end_hour, self.annotate_end_min,
        ]
        if self.annotate_time_enable_var.get():
            self._set_widgets_state(widgets, "normal")
            self.annotate_start_hour.configure(state="readonly")
            self.annotate_start_min.configure(state="readonly")
            self.annotate_end_hour.configure(state="readonly")
            self.annotate_end_min.configure(state="readonly")
            self.annotate_start_date.configure(state="normal")
            self.annotate_end_date.configure(state="normal")
        else:
            self._set_widgets_state(widgets, "disabled")

    def _on_compose_time_toggle(self):
        """切换合成时间范围日历控件的启用状态"""
        widgets = [
            self.compose_start_date, self.compose_start_hour, self.compose_start_min,
            self.compose_end_date, self.compose_end_hour, self.compose_end_min,
        ]
        if self.compose_time_enable_var.get():
            self._set_widgets_state(widgets, "normal")
            self.compose_start_hour.configure(state="readonly")
            self.compose_start_min.configure(state="readonly")
            self.compose_end_hour.configure(state="readonly")
            self.compose_end_min.configure(state="readonly")
            self.compose_start_date.configure(state="normal")
            self.compose_end_date.configure(state="normal")
        else:
            self._set_widgets_state(widgets, "disabled")

    # ========== 获取日历选择的时间 ==========

    def _get_datetime_from_pickers(self, date_entry, hour_var, min_var):
        """从日历控件和时间下拉框获取 datetime 对象"""
        try:
            date_str = date_entry.get()
            hour_str = hour_var.get()
            min_str = min_var.get()
            if not date_str:
                return None
            return datetime.strptime(f"{date_str} {hour_str}:{min_str}", "%Y-%m-%d %H:%M")
        except Exception:
            return None

    # ========== 辅助方法 ==========

    def load_last_output_name(self):
        if CONFIG_FILE.exists():
            try:
                cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                return cfg.get("last_output_name", "")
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
        if msg.startswith("\r"):
            content = self.compose_progress.get("1.0", "end-1c")
            lines = content.split("\n")
            if lines and lines[-1].startswith("编码"):
                self.compose_progress.delete(f"{len(lines)}.0", "end-1c")
        self.compose_progress.insert("end", msg + "\n")
        self.compose_progress.see("end")
        self.compose_progress.configure(state="disabled")
        self.root.update_idletasks()

    def set_status(self, msg):
        self.status_var.set(msg)
        self.root.update_idletasks()

    def browse_annotate_output(self):
        folder = filedialog.askdirectory(initialdir=self.annotate_output_var.get())
        if folder:
            self.annotate_output_var.set(folder)

    # ========== 标注流程 ==========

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

            lat = float(self.lat_var.get())
            lng = float(self.lng_var.get())

            # --- V3.1: 从日历控件获取时间范围 ---
            time_start = None
            time_end = None
            if self.annotate_time_enable_var.get():
                time_start = self._get_datetime_from_pickers(
                    self.annotate_start_date, self.annotate_start_hour_var, self.annotate_start_min_var)
                time_end = self._get_datetime_from_pickers(
                    self.annotate_end_date, self.annotate_end_hour_var, self.annotate_end_min_var)
                if time_start:
                    self.log_annotate(f"时间范围起: {time_start.strftime(TIMESTAMP_FORMAT)}")
                else:
                    self.log_annotate("时间范围起: 不限")
                if time_end:
                    self.log_annotate(f"时间范围止: {time_end.strftime(TIMESTAMP_FORMAT)}")
                else:
                    self.log_annotate("时间范围止: 不限")

            # 收集原版照片
            originals = sorted(
                f for f in ORIGINAL_FOLDER.iterdir()
                if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
            )
            if not originals:
                self.log_annotate("[错误] 根文件夹没有找到照片")
                return

            # 过滤：未标注 / 全部
            range_val = self.annotate_range_var.get()
            to_annotate = []
            for f in originals:
                dest = output_dir / f.name
                if range_val == "未标注照片" and dest.exists():
                    continue
                to_annotate.append(f)

            if not to_annotate:
                self.log_annotate("[信息] 所有照片已标注，无需处理")
                self.set_status("就绪 — 无需标注")
                return

            self.log_annotate(f"待标注: {len(to_annotate)}/{len(originals)} 张")

            # 解析时间
            self.log_annotate("解析拍摄时间...")
            info = [(get_photo_time(f), f) for f in to_annotate]
            info.sort(key=lambda x: x[0])

            # --- V3.1: 按时间范围过滤 ---
            if self.annotate_time_enable_var.get() and (time_start is not None or time_end is not None):
                before_count = len(info)
                filtered = []
                for dt, fp in info:
                    if time_start is not None and dt < time_start:
                        continue
                    if time_end is not None and dt > time_end:
                        continue
                    filtered.append((dt, fp))
                info = filtered
                self.log_annotate(f"时间范围过滤: {len(info)}/{before_count} 张")

            if not info:
                self.log_annotate("[错误] 时间范围内无照片")
                self.set_status("标注失败 — 无符合条件的照片")
                return

            ss = info[0][0].strftime("%Y-%m-%d")
            es = info[-1][0].strftime("%Y-%m-%d")

            # 天气
            self.log_annotate(f"查询天气 ({ss}~{es})...")
            wdata = fetch_weather(lat, lng, ss, es)
            if wdata is None:
                self.log_annotate("[错误] 天气查询失败")
                return
            self.log_annotate(f"天气: {len(wdata)}h 记录")

            # 农历
            unique_dates = sorted(set(dt.strftime("%Y-%m-%d") for dt, _ in info))
            lunar_map = {}
            for d in unique_dates:
                lunar_map[d] = fetch_lunar_day(d)
            self.log_annotate(f"农历: {len(unique_dates)} 天已加载")

            # 参考尺寸
            with Image.open(info[0][1]) as im:
                im = auto_orient(im); w, h = im.size
            self.log_annotate(f"尺寸: {w}x{h}")

            # 绘制
            self.log_annotate("开始标注...")
            t0 = time.perf_counter()
            total = len(info)
            for idx, (dt, fp) in enumerate(info, 1):
                hk = dt.strftime("%Y-%m-%dT%H:00")
                wi = wdata.get(hk)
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
                    dest = output_dir / fp.name
                    im.save(dest, "JPEG", quality=95)

                if idx % 20 == 0 or idx == total:
                    el = time.perf_counter() - t0
                    pct = idx / total * 100
                    eta = (el / idx) * (total - idx) if idx else 0
                    self.log_annotate(f"  标注: {idx}/{total} ({pct:.0f}%) | 耗时:{fmt_time(el)} | 剩余:{fmt_time(eta)}")

            el = time.perf_counter() - t0
            self.log_annotate(f"[完成] {total} 张已标注 → {output_dir}")
            self.log_annotate(f"总耗时: {fmt_time(el)}")
            self.set_status(f"标注完成 — {total} 张 | 耗时 {fmt_time(el)}")

        except Exception as e:
            self.log_annotate(f"[异常] {e}")
            self.set_status(f"标注失败: {e}")
        finally:
            self.root.after(0, lambda: self.annotate_btn.configure(state="normal"))

    # ========== 合成流程 ==========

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
            self.log_compose("  视频合成开始")
            self.log_compose("=" * 50)

            # 参数
            use_annotated = (self.source_var.get() == "标注文件夹")
            daytime_only = (self.range_var.get() == "白天")
            output_name = self.output_name_var.get().strip()
            lat = float(self.vlat_var.get())
            lng = float(self.vlng_var.get())

            if not output_name:
                output_name = "output_v3_1.mp4"
            if not output_name.endswith(".mp4"):
                output_name += ".mp4"
            self.save_last_output_name(output_name)
            output_path = ROOT_FOLDER / output_name

            # 图片文件夹
            source_folder = ANNOTATED_FOLDER if use_annotated else ORIGINAL_FOLDER
            if not source_folder.exists() or not any(
                f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS for f in source_folder.iterdir()
            ):
                self.log_compose(f"[错误] {'标注' if use_annotated else '原版'}文件夹没有照片")
                self.log_compose("请先执行标注步骤")
                return

            # 收集照片
            files = sorted(
                f for f in source_folder.iterdir()
                if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS
            )
            self.log_compose(f"照片来源: {'标注文件夹' if use_annotated else '原版文件夹'} ({len(files)} 张)")

            # 解析时间
            self.log_compose("解析拍摄时间...")
            info = [(get_photo_time(f), f) for f in files]
            info.sort(key=lambda x: x[0])
            self.log_compose(f"时间: {info[0][0].strftime('%Y-%m-%d %H:%M')} ~ {info[-1][0].strftime('%Y-%m-%d %H:%M')}")

            # --- V3.1: 从日历控件获取时间范围并过滤（合成） ---
            if self.compose_time_enable_var.get():
                time_start = self._get_datetime_from_pickers(
                    self.compose_start_date, self.compose_start_hour_var, self.compose_start_min_var)
                time_end = self._get_datetime_from_pickers(
                    self.compose_end_date, self.compose_end_hour_var, self.compose_end_min_var)
                if time_start is not None or time_end is not None:
                    before_count = len(info)
                    filtered = []
                    for dt, fp in info:
                        if time_start is not None and dt < time_start:
                            continue
                        if time_end is not None and dt > time_end:
                            continue
                        filtered.append((dt, fp))
                    info = filtered
                    range_desc = []
                    if time_start:
                        range_desc.append(f"起:{time_start.strftime(TIMESTAMP_FORMAT)}")
                    if time_end:
                        range_desc.append(f"止:{time_end.strftime(TIMESTAMP_FORMAT)}")
                    self.log_compose(f"时间范围过滤 ({', '.join(range_desc)}): {len(info)}/{before_count} 张")
                else:
                    self.log_compose("[提示] 时间范围未设置，不进行时间过滤")

            if not info:
                self.log_compose("[错误] 时间范围内无照片")
                self.set_status("合成失败 — 无符合条件的照片")
                return

            # 日出日落过滤
            if daytime_only:
                unique_dates = sorted(set(dt.strftime("%Y-%m-%d") for dt, _ in info))
                date_objs = [datetime.strptime(d, "%Y-%m-%d") for d in unique_dates]
                sun_times = get_all_sun_times(lat, lng, date_objs)
                original_count = len(info)
                info = filter_daytime_photos(info, sun_times)
                self.log_compose(f"白天过滤: {len(info)}/{original_count} 张")

            if not info:
                self.log_compose("[错误] 过滤后无照片")
                return

            total = len(info)
            self.log_compose(f"总帧数: {total} | 预计时长: {total/FPS:.1f}s @{FPS}fps")

            # 查找 ffmpeg
            fexe = find_ffmpeg()
            if fexe is None:
                self.log_compose("[错误] 未找到 ffmpeg")
                return
            self.log_compose(f"ffmpeg: {fexe}")

            # 尺寸
            with Image.open(info[0][1]) as im:
                w, h = im.size
            self.log_compose(f"尺寸: {w}x{h}")

            # 准备序列
            tmp = Path(tempfile.mkdtemp(prefix="osnap_v3_1_"))
            try:
                self.log_compose("准备图片序列...")
                digits = max(4, len(str(total)))
                td0 = time.perf_counter()
                for idx, (dt, fp) in enumerate(info, 1):
                    seq_name = f"seq_{idx:0{digits}d}.jpg"
                    dst = tmp / seq_name
                    try:
                        os.link(fp, dst)
                    except (OSError, NotImplementedError):
                        shutil.copy2(fp, dst)
                    if idx % 40 == 0 or idx == total:
                        el = time.perf_counter() - td0
                        self.log_compose(f"  准备: {idx}/{total} ({idx*100//total}%)")
                t_prep = time.perf_counter() - td0
                self.log_compose(f"准备耗时: {fmt_time(t_prep)}")

                # ffmpeg
                self.log_compose("ffmpeg 编码中...")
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
                mb = output_path.stat().st_size / (1024 * 1024)
                self.log_compose("=" * 50)
                self.log_compose(f"  [完成] {output_path.name}")
                self.log_compose(f"  帧数:{total} | 时长:{total/FPS:.1f}s | 大小:{mb:.1f}MB")
                self.set_status(f"视频完成 — {output_path.name}")
            else:
                self.log_compose("[错误] 输出文件未生成")
                self.set_status("合成失败")

        except Exception as e:
            self.log_compose(f"[异常] {e}")
            self.set_status(f"合成失败: {e}")
        finally:
            self.root.after(0, lambda: self.compose_btn.configure(state="normal"))

# ========== 入口 ==========

def main():
    root = tk.Tk()
    app = App(root)
    root.mainloop()

if __name__ == "__main__":
    main()