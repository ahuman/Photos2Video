"""
V2 - Photos to Video (ffmpeg)
功能：按拍摄时间排序，仅保留每天"日出前最后一张"到"日落后第一张"之间的照片
帧率：24 fps（每张照片 1 帧）
增强：
  - 右下角叠加：手绘彩色天气图标 + 历史天气(Open-Meteo) 
  - 农历(API) + 节气 + 星期 + 公历时间
  - 自动获取日出日落时间，筛选夜间+晨昏照片
依赖：ffmpeg, pillow, requests
用法：python v2_photos_to_video.py [lat] [lng]
"""

import os, sys, re, json, subprocess, shutil, tempfile, time, threading, math
from pathlib import Path
from datetime import datetime, timedelta, timezone
from PIL import Image, ImageDraw, ImageFont, ImageOps
from PIL.ExifTags import TAGS
import requests

# ===== 配置 =====
FOLDER_PATH = Path(__file__).parent
FPS = 24
OUTPUT_VIDEO = FOLDER_PATH / "output_v2.mp4"
SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif"}
FILENAME_TIME_PATTERN = re.compile(r"(\d{8})_(\d{6})")

DEFAULT_LAT = 36.586125; DEFAULT_LNG = 116.9662
WEATHER_CACHE_FILE = FOLDER_PATH / ".weather_cache.json"
LUNAR_CACHE_FILE = FOLDER_PATH / ".lunar_cache.json"
SUN_CACHE_FILE = FOLDER_PATH / ".sun_cache.json"
TIMEZONE_OFFSET = 8

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"
FONT_SIZE_RATIO = 1 / 60
MARGIN_RATIO = 0.03
TEXT_COLOR = (255, 255, 255); SHADOW_COLOR = (0, 0, 0)

KNOWN_FFMPEG_PATHS = [
    Path("H:/APP_Lite/ffmpeg-master-latest-win64-gpl-shared/bin/ffmpeg.exe"),
    Path.home() / "AppData/Local/Programs/xiezuo/resources/ffmpeg/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/ffmpeg.exe",
    Path.home() / "AppData/Roaming/BambuStudio/cameratools/backup/ffmpeg.exe",
]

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

# ========== EXIF / 时间 ==========

def auto_orient(img):
    try: return ImageOps.exif_transpose(img)
    except Exception: return img

def get_exif_datetime(image_path: Path):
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

def get_filename_datetime(filepath: Path):
    m = FILENAME_TIME_PATTERN.search(filepath.stem)
    if m:
        ds, ts = m.groups()
        try: return datetime.strptime(f"{ds}_{ts}", "%Y%m%d_%H%M%S")
        except ValueError: pass
    return None

def get_file_mtime(filepath: Path):
    return datetime.fromtimestamp(os.path.getmtime(filepath))

def get_photo_time(filepath: Path):
    dt = get_exif_datetime(filepath)
    if dt: return dt
    dt = get_filename_datetime(filepath)
    if dt: return dt
    return get_file_mtime(filepath)

# ========== ffmpeg ==========

def find_ffmpeg():
    for p in KNOWN_FFMPEG_PATHS:
        if p.is_file(): return str(p)
    if shutil.which("ffmpeg"): return "ffmpeg"
    for root in [Path.home()/"AppData", Path("C:/Program Files"), Path("C:/Program Files (x86)")]:
        if not root.exists(): continue
        for f in root.rglob("ffmpeg.exe"): return str(f)
    return None

def check_ffmpeg():
    path = find_ffmpeg()
    if path is None: return None
    try:
        r = subprocess.run([path, "-version"], capture_output=True,
                           encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        if r.returncode == 0: return path
    except Exception: pass
    return None

# ========== Open-Meteo 天气 ==========

def fetch_weather(lat, lng, start, end):
    ck = f"om_{lat:.2f}_{lng:.2f}_{start}_{end}"
    if WEATHER_CACHE_FILE.exists():
        try:
            cache = json.loads(WEATHER_CACHE_FILE.read_text(encoding="utf-8"))
            e = cache.get(ck)
            if e and time.time()-e["ts"]<86400:
                print(f"  天气缓存 ({time.time()-e['ts']:.0f}s 前)"); return e["data"]
        except Exception: pass

    print(f"  查询 Open-Meteo ({start}~{end})...")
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
        WEATHER_CACHE_FILE.write_text(json.dumps(c, ensure_ascii=False),encoding="utf-8")
        return result
    except Exception as e:
        print(f"  [错误] {e}")
    return None

# ========== 农历 API ==========

def fetch_lunar_day(date_str: str) -> dict:
    if LUNAR_CACHE_FILE.exists():
        try:
            cache = json.loads(LUNAR_CACHE_FILE.read_text(encoding="utf-8"))
            if date_str in cache: return cache[date_str]
        except Exception: pass

    try:
        resp = requests.get(f"https://api.suol.cc/v1/nongli.php?date={date_str}", timeout=10)
        resp.raise_for_status()
        d = resp.json()
        lm = d.get("lunar_month",""); ld = d.get("lunar_day","")
        lunar = f"{lm}{ld}"
        jq = d.get("jie_qi","null")
        jie_qi = jq if jq and jq != "null" else ""
        week_day = d.get("week_day","")
        holiday = d.get("holiday","")
        if isinstance(holiday, dict): holiday = holiday.get("name","")
        result = {"lunar":lunar, "jie_qi":jie_qi, "week":week_day, "holiday":str(holiday) if holiday else ""}

        c = {}
        if LUNAR_CACHE_FILE.exists():
            try: c = json.loads(LUNAR_CACHE_FILE.read_text(encoding="utf-8"))
            except Exception: pass
        c[date_str] = result
        LUNAR_CACHE_FILE.write_text(json.dumps(c, ensure_ascii=False),encoding="utf-8")
        return result
    except Exception as e:
        print(f"  [警告] 农历查询失败({date_str}): {e}")
        return {"lunar":"?", "jie_qi":"", "week":"?", "holiday":""}

def build_lunar_line(lunar_info: dict) -> str:
    parts = [lunar_info["lunar"]]
    if lunar_info["jie_qi"]: parts.append(lunar_info["jie_qi"])
    if lunar_info["holiday"]: parts.append(lunar_info["holiday"])
    parts.append(lunar_info["week"])
    return "，".join(parts)

# ========== 日出日落 ==========

def query_sun_times(lat, lng, date_str):
    try:
        resp = requests.get("https://api.sunrise-sunset.org/json",
                           params={"lat":lat,"lng":lng,"date":date_str,"formatted":0}, timeout=10)
        resp.raise_for_status()
        d = resp.json()
        if d.get("status") != "OK": return None
        r = d["results"]
        sr_utc = datetime.fromisoformat(r["sunrise"].replace("Z","+00:00"))
        ss_utc = datetime.fromisoformat(r["sunset"].replace("Z","+00:00"))
        tz = timezone(timedelta(hours=TIMEZONE_OFFSET))
        return {"sunrise":sr_utc.astimezone(tz).replace(tzinfo=None),
                "sunset":ss_utc.astimezone(tz).replace(tzinfo=None)}
    except Exception: pass
    return None

def get_all_sun_times(lat, lng, dates):
    cache = {}
    if SUN_CACHE_FILE.exists():
        try: cache = json.loads(SUN_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception: pass
    result = {}; need_fetch = []
    for d in dates:
        key = d.strftime("%Y-%m-%d")
        if key in cache: result[key] = cache[key]
        else: need_fetch.append(d)
    if need_fetch:
        print(f"  查询 {len(need_fetch)} 天日出日落...")
        for i, d in enumerate(need_fetch, 1):
            key = d.strftime("%Y-%m-%d")
            st = query_sun_times(lat, lng, key)
            v = {"sunrise":st["sunrise"].isoformat(),"sunset":st["sunset"].isoformat()} if st else \
                {"sunrise":d.replace(hour=5,minute=30).isoformat(),"sunset":d.replace(hour=18,minute=30).isoformat()}
            cache[key]=v; result[key]=v
            if i%5==0 or i==len(need_fetch): print(f"    日出日落:{i}/{len(need_fetch)}")
        try: SUN_CACHE_FILE.write_text(json.dumps(cache,ensure_ascii=False),encoding="utf-8")
        except Exception: pass
    return result

# ========== 天气图标绘制 ==========

def _draw_sun(dr, cx, cy, r):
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
    for i in range(4):
        dx=cx-r+int(sp*(i+.5)); dr.line([dx,cy-h,dx,cy+h],fill=color,width=w)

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
    if wtype == WEATHER_SUN: _draw_sun(dr,cx,cy,r)
    elif wtype == WEATHER_PARTLY:
        _draw_sun(dr,cx-r//3,cy-r//4,r*2//3); _draw_cloud(dr,cx+r//3,cy+r//4,r*2//3)
    elif wtype == WEATHER_CLOUD: _draw_cloud(dr,cx,cy,r)
    elif wtype == WEATHER_FOG: _draw_cloud(dr,cx,cy-r//4,r,(185,190,195)); _draw_fog(dr,cx,cy+r//2,r)
    elif wtype == WEATHER_RAIN: _draw_cloud(dr,cx,cy-r//3,r); _draw_rain(dr,cx,cy+r//3,r)
    elif wtype == WEATHER_SNOW: _draw_cloud(dr,cx,cy-r//3,r); _draw_snow(dr,cx,cy+r//3,r)
    elif wtype == WEATHER_THUNDER: _draw_cloud(dr,cx,cy-r//3,r,(150,150,160)); _draw_lightning(dr,cx,cy+r//3,r)
    return size

# ========== 叠加绘制 ==========

def _load_font(size):
    for fp in["C:/Windows/Fonts/msyh.ttc","C:/Windows/Fonts/simsun.ttc","C:/Windows/Fonts/arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf","/System/Library/Fonts/PingFang.ttc"]:
        if os.path.isfile(fp):
            try: return ImageFont.truetype(fp,size)
            except Exception: continue
    return ImageFont.load_default()

def draw_overlay(img, wtype, wdesc, temp, lunar_line, dt_str, width, height):
    dr = ImageDraw.Draw(img)
    fs = max(12, int(width*FONT_SIZE_RATIO)); font=_load_font(fs)
    icon_sz = int(fs*1.2)
    wline = f"{wdesc} {temp}°C"

    lines = [wline, lunar_line, dt_str]
    metrics = []
    for ln in lines:
        bb = dr.textbbox((0,0),ln,font=font); metrics.append((bb[2]-bb[0],bb[3]-bb[1]))
    lh = max(h for _,h in metrics); gap=lh//4
    th = sum(h for _,h in metrics)+gap*(len(lines)-1)
    mx,my = int(width*MARGIN_RATIO), int(height*MARGIN_RATIO)
    so = max(1,fs//24); y0 = height-th-my

    icon_extra = icon_sz+gap
    base_x = width-(icon_extra+metrics[0][0])-mx; base_y=y0
    draw_weather_icon(img, wtype, base_x, base_y+(lh-icon_sz)//2, icon_sz)
    tx,ty = base_x+icon_extra, base_y
    dr.text((tx+so,ty+so),lines[0],fill=SHADOW_COLOR,font=font)
    dr.text((tx,ty),lines[0],fill=TEXT_COLOR,font=font)

    for i in range(1,3):
        w2 = metrics[i][0]; x2=width-w2-mx; y2=y0+i*(lh+gap)
        dr.text((x2+so,y2+so),lines[i],fill=SHADOW_COLOR,font=font)
        dr.text((x2,y2),lines[i],fill=TEXT_COLOR,font=font)
    return img

# ========== 进度 ==========

def fmt_time(sec):
    m,s=divmod(int(sec),60); return f"{m:02d}:{s:02d}"

def run_ffmpeg(fexe, args, total_frames):
    cmd=[fexe]+args
    proc=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          stdin=subprocess.DEVNULL,encoding="utf-8",errors="replace")
    last=-1; t0=time.perf_counter()
    def reader():
        nonlocal last
        try:
            for line in proc.stderr:
                m=re.search(r"frame=\s*(\d+)",line)
                if m: last=int(m.group(1))
        except Exception: pass
    threading.Thread(target=reader,daemon=True).start()
    while proc.poll() is None:
        el=time.perf_counter()-t0
        if last>0:
            pct=min(last/total_frames*100,100); eta=(el/last)*(total_frames-last) if last else 0
            print(f"\r  编码:{last}/{total_frames} ({pct:.0f}%) | 耗时:{fmt_time(el)} | 剩余:{fmt_time(eta)}",end="")
        else:
            print(f"\r  编码:初始化中... | 耗时:{fmt_time(el)}",end="")
        time.sleep(0.5)
    proc.wait(); el=time.perf_counter()-t0
    print(f"\r  编码完成:{total_frames}/{total_frames} (100%) | 耗时:{fmt_time(el)}   ")
    if proc.returncode != 0:
        try:
            for line in (proc.stderr.read() or "").strip().split("\n")[-10:]: print(f"  {line}")
        except Exception: pass
        sys.exit(1)
    return el

def filter_night_photos(photo_info, sun_times):
    st = {}
    for k,v in sun_times.items():
        st[k] = {"sunrise":datetime.fromisoformat(v["sunrise"]),
                 "sunset":datetime.fromisoformat(v["sunset"])}
    all_dates=sorted(set(dt.strftime("%Y-%m-%d") for dt,_ in photo_info))
    keep=set()
    for ds in all_dates:
        if ds not in st: continue
        sr,ss=st[ds]["sunrise"],st[ds]["sunset"]
        day=[(dt,fp) for dt,fp in photo_info if dt.strftime("%Y-%m-%d")==ds]
        if not day: continue
        before=[(dt,fp) for dt,fp in day if dt<sr]
        lb=before[-1] if before else day[0]
        after=[(dt,fp) for dt,fp in day if dt>ss]
        fa=after[0] if after else day[-1]
        start,end=min(lb[0],fa[0]),max(lb[0],fa[0])
        for dt,fp in day:
            if start<=dt<=end: keep.add(fp)
    return [(dt,fp) for dt,fp in photo_info if fp in keep]

# ========== 主流程 ==========

def main():
    t_all = time.perf_counter()
    print("="*60); print("  V2 - 照片转视频 (天气 + 农历 + 日出日落筛选)"); print("="*60)

    lat = float(sys.argv[1]) if len(sys.argv)>1 else DEFAULT_LAT
    lng = float(sys.argv[2]) if len(sys.argv)>2 else DEFAULT_LNG

    t0=time.perf_counter()
    fexe=check_ffmpeg()
    if fexe is None: sys.exit("[错误] 未找到 ffmpeg")
    t_ff=time.perf_counter()-t0
    print(f"ffmpeg:{fexe} ({t_ff:.1f}s) | 坐标:{lat},{lng}")

    t1=time.perf_counter()
    files=sorted(f for f in FOLDER_PATH.iterdir() if f.is_file() and f.suffix.lower() in SUPPORTED_EXTENSIONS)
    if not files: sys.exit("[错误] 未找到图片")
    t_c=time.perf_counter()-t1
    print(f"图片:{len(files)}张 (扫描:{t_c:.1f}s)")

    t2=time.perf_counter()
    print("解析拍摄时间...")
    info=[(get_photo_time(f),f) for f in files]; info.sort(key=lambda x:x[0])
    t_p=time.perf_counter()-t2
    ss=info[0][0].strftime("%Y-%m-%d"); es=info[-1][0].strftime("%Y-%m-%d")
    print(f"时间:{ss}~{es} | 解析:{t_p:.1f}s | 共{len(info)}张")

    tw0=time.perf_counter()
    wdata=fetch_weather(lat,lng,ss,es)
    t_w=time.perf_counter()-tw0
    if wdata is None: sys.exit("[错误] 无法获取天气数据")
    print(f"天气:{len(wdata)}h记录 | 耗时:{fmt_time(t_w)}")

    tl0=time.perf_counter()
    print("预加载农历数据...")
    unique_dates=sorted(set(dt.strftime("%Y-%m-%d") for dt,_ in info))
    lunar_map={}
    for i,d in enumerate(unique_dates):
        lunar_map[d]=fetch_lunar_day(d)
        if (i+1)%10==0 or i+1==len(unique_dates):
            print(f"  农历查询:{i+1}/{len(unique_dates)}")
    t_l=time.perf_counter()-tl0
    print(f"农历查询耗时:{fmt_time(t_l)}")

    ts0=time.perf_counter()
    date_objs=[datetime.strptime(d,"%Y-%m-%d") for d in unique_dates]
    sun_times=get_all_sun_times(lat,lng,date_objs)
    t_sun=time.perf_counter()-ts0
    for d in unique_dates[:3]:
        if d in sun_times:
            sr=datetime.fromisoformat(sun_times[d]["sunrise"]); ss=datetime.fromisoformat(sun_times[d]["sunset"])
            print(f"  {d}: 日出{sr.strftime('%H:%M')}  日落{ss.strftime('%H:%M')}")
    if len(unique_dates)>3:
        d=unique_dates[-1]
        if d in sun_times:
            sr=datetime.fromisoformat(sun_times[d]["sunrise"]); ss=datetime.fromisoformat(sun_times[d]["sunset"])
            print(f"  ...\n  {d}: 日出{sr.strftime('%H:%M')}  日落{ss.strftime('%H:%M')}")

    print(f"\n按「日出前最后一张 ~ 日落后第一张」过滤...")
    filtered=filter_night_photos(info,sun_times)
    total=len(filtered); removed=len(info)-total
    print(f"保留:{total}张 | 移除:{removed}张 ({removed/len(info)*100:.0f}%)")
    if total==0: sys.exit("[错误] 过滤后无照片")

    with Image.open(filtered[0][1]) as im:
        im=auto_orient(im); w,h=im.size
    print(f"尺寸:{w}x{h} | 预计视频:{total/FPS:.1f}s @{FPS}fps")

    tmp=Path(tempfile.mkdtemp(prefix="osnap_v2_"))
    try:
        print(f"\n{'─'*60}\n绘制叠加层...")
        digits=max(4,len(str(total))); td0=time.perf_counter()
        for idx,(dt,fp) in enumerate(filtered,1):
            hk=dt.strftime("%Y-%m-%dT%H:00"); wi=wdata.get(hk)
            if wi is None:
                prev=(dt-timedelta(hours=1)).strftime("%Y-%m-%dT%H:00")
                wi=wdata.get(prev,(WEATHER_CLOUD,"未知",999))
            wtype,wdesc,wtmp=wi
            ds=dt.strftime("%Y-%m-%d")
            li=lunar_map.get(ds,{"lunar":"?","jie_qi":"","week":"?","holiday":""})
            lunar_line=build_lunar_line(li)
            with Image.open(fp) as im:
                im=auto_orient(im)
                if im.size!=(w,h): im=im.resize((w,h),Image.LANCZOS)
                im=im.convert("RGB")
                im=draw_overlay(im,wtype,wdesc,wtmp,lunar_line,dt.strftime(TIMESTAMP_FORMAT),w,h)
                im.save(tmp/f"seq_{idx:0{digits}d}.jpg","JPEG",quality=95)
            if idx%20==0 or idx==total:
                el=time.perf_counter()-td0; pct=idx/total*100
                eta=(el/idx)*(total-idx) if idx else 0
                print(f"  绘制:{idx}/{total} ({pct:.0f}%) | 耗时:{fmt_time(el)} | 剩余:{fmt_time(eta)}")
        t_d=time.perf_counter()-td0
        print(f"绘制耗时:{fmt_time(t_d)}")

        print(f"\n{'─'*60}\nffmpeg 编码...")
        pat=str(tmp/f"seq_%0{digits}d.jpg")
        args=["-y","-framerate",str(FPS),"-i",pat,"-c:v","libx264","-preset","medium","-crf","23",
              "-pix_fmt","yuv420p",str(OUTPUT_VIDEO)]
        t_e=run_ffmpeg(fexe,args,total)
    finally:
        shutil.rmtree(tmp,ignore_errors=True)

    t_tot=time.perf_counter()-t_all; out=OUTPUT_VIDEO
    print(f"\n{'='*60}")
    if out.exists():
        mb=out.stat().st_size/(1024*1024)
        print(f"  [完成] {out.name} {total}帧/{total/FPS:.1f}s/{mb:.1f}MB (原{len(info)}→{total})")
        print(f"  耗时: 查找:{t_ff:.1f}s 扫描:{t_c:.1f}s 解析:{t_p:.1f}s 天气:{fmt_time(t_w)} 农历:{fmt_time(t_l)} 日出日落:{fmt_time(t_sun)} 绘制:{fmt_time(t_d)} 编码:{fmt_time(t_e)} 总计:{fmt_time(t_tot)}")
    else:
        sys.exit("[错误] 输出文件未生成")

if __name__ == "__main__":
    main()