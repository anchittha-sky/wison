# ดึงฝนวัดจริง + ระดับทะเลสาบสงขลา และเก็บประวัติย้อนหลัง (ใช้คู่กับ fetch_water.py)
import json
import math
import os
import ssl
import urllib.request
from datetime import datetime, timezone, timedelta

BASE = "https://api-v3.thaiwater.net/api/v1/thaiwater30/public/"
LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 6.45, 7.20, 100.15, 100.65
AMPHOE = "หาดใหญ่"                          # ฝนในเมือง = สถานีใน อ.หาดใหญ่
UP_ST = {"X.173A": "ม่วงก็อง", "X.90": "บางศาลา"}   # ฝนต้นน้ำ = 2 สถานีนี้ (ใช้ค่าที่มากกว่า)
CITY_C, CITY_KM = (7.005, 100.47), 10      # สำรอง: ถ้าไม่มีชื่ออำเภอ ใช้รัศมี 10 กม. จากใจกลางหาดใหญ่
LAKE_CODES = ["SLA005", "TA200306", "G09006-TA200306", "ONE038"]
LAKE_NAMES = ["ปากรอ", "ปากทะเลสาบสงขลา"]
KEEP_HOURS = 96
TH = timezone(timedelta(hours=7))


def get(name):
    req = urllib.request.Request(
        BASE + name, headers={"User-Agent": "Mozilla/5.0 (hatyai-flood-monitor)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def walk(o, key):
    if isinstance(o, dict):
        if key in o and "station" in o:
            yield o
        else:
            for v in o.values():
                yield from walk(v, key)
    elif isinstance(o, list):
        for e in o:
            yield from walk(e, key)


def zone(s):
    name = s.get("name") or ""
    for code, key in UP_ST.items():
        if s.get("code") == code or key in name or ("สถานี " + code) == name.strip():   # ThaiWater ตั้งชื่อว่า "สถานี X.90"
            return "up"
    if s.get("amphoe"):
        return "city" if AMPHOE in s["amphoe"] else None
    d = math.hypot((s["lat"] - CITY_C[0]) * 111.0, (s["lon"] - CITY_C[1]) * 110.4)
    return "city" if d <= CITY_KM else None


def parse_th(s):
    try:
        return datetime.strptime(str(s)[:16], "%Y-%m-%d %H:%M").replace(tzinfo=TH)
    except Exception:
        return None


def rain_stations():
    out = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "source": BASE + "rain_24h"}
    try:
        stations = []
        for it in walk(get("rain_24h"), "rain_24h"):
            st = it.get("station") or {}
            geo = it.get("geocode") or {}
            lat, lon = st.get("tele_station_lat"), st.get("tele_station_long")
            if lat is None or lon is None or str(geo.get("province_code")) != "90":
                continue
            if not (LAT_MIN <= lat <= LAT_MAX and LON_MIN <= lon <= LON_MAX):
                continue
            stations.append({
                "code": st.get("tele_station_oldcode"),
                "name": (st.get("tele_station_name") or {}).get("th"),
                "lat": lat, "lon": lon,
                "rain24": it.get("rain_24h"), "rain1": it.get("rain_1h"),
                "time": it.get("rainfall_datetime"),
                "agency": ((it.get("agency") or {}).get("agency_shortname") or {}).get("th"),
                "amphoe": (geo.get("amphoe_name") or {}).get("th"),
            })
            stations[-1]["zone"] = zone(stations[-1])
        stations.sort(key=lambda s: -(s["rain24"] or 0))
        out["count"] = len(stations)
        out["stations"] = stations
    except Exception as e:
        out["error"] = str(e)[:200]
    with open("rain_stations.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def lake_level():
    try:
        data = get("waterlevel_load")
    except Exception:
        return None
    found = {}
    for it in walk(data, "waterlevel_msl"):
        st = it.get("station") or {}
        code = str(st.get("tele_station_oldcode") or "")
        name = (st.get("tele_station_name") or {}).get("th") or ""
        if code in LAKE_CODES or any(n in name for n in LAKE_NAMES):
            try:
                v = float(it.get("waterlevel_msl"))
            except Exception:
                continue
            found[code] = {"code": code, "name": name, "v": v,
                           "time": it.get("waterlevel_datetime")}
    for c in LAKE_CODES:
        if c in found:
            return found[c]
    return next(iter(found.values()), None)


def zone_max(rs, now):
    # ในเมือง = ค่าเฉลี่ยของอันดับ 1 และ 2 · ต้นน้ำ = ค่าที่มากกว่าของ X.173A / X.90
    vals = {"city": [], "up": []}
    for s in rs.get("stations") or []:
        t = parse_th(s.get("time"))
        if s.get("rain24") is None or t is None or (now - t).total_seconds() > 6 * 3600:
            continue
        z = zone(s)
        if z:
            vals[z].append(s["rain24"])
    c = sorted(vals["city"], reverse=True)
    return {"city": round((c[0] + c[1]) / 2, 1) if len(c) >= 2 else (c[0] if c else None),   # ในเมือง: เฉลี่ยอันดับ 1, 2
            "up": max(vals["up"]) if vals["up"] else None}            # ต้นน้ำ: ค่ามากสุดของ 2 สถานี


def main():
    now = datetime.now(TH)
    rs = rain_stations()
    lake = lake_level()
    wl = {}
    try:
        with open("water.json", encoding="utf-8") as f:
            for r in json.load(f).get("records") or []:
                code = (r.get("station") or {}).get("tele_station_oldcode")
                try:
                    wl[code] = float(r.get("waterlevel_msl"))
                except Exception:
                    pass
    except Exception:
        pass
    hist = {"points": []}
    if os.path.exists("history.json"):
        try:
            with open("history.json", encoding="utf-8") as f:
                hist = json.load(f)
        except Exception:
            hist = {"points": []}
    zm = zone_max(rs, now)
    # ฝนรายชั่วโมงของแต่ละสถานีในเมือง (ใช้ทำแท่ง "วัดจริง" ย้อนหลัง และตรวจความแม่นพยากรณ์) เก็บไว้ 54 ชม.
    hr = hist.get("hr") or {}
    for st in rs.get("stations") or []:
        if st.get("zone") != "city" or st.get("rain1") is None or not st.get("time"):
            continue
        hr.setdefault(st.get("code") or st.get("name"), {})[str(st["time"])[:16]] = st["rain1"]
    for code in list(hr):
        hr[code] = {t: v for t, v in hr[code].items()
                    if parse_th(t) and (now - parse_th(t)).total_seconds() < 54 * 3600}
        if not hr[code]:
            del hr[code]
    point = {"t": now.isoformat(timespec="minutes"), "wl": wl,
             "rc": zm["city"], "ru": zm["up"], "lake": lake["v"] if lake else None}
    pts = [p for p in hist.get("points", [])
           if (now - datetime.fromisoformat(p["t"])).total_seconds() < KEEP_HOURS * 3600]
    if pts and (now - datetime.fromisoformat(pts[-1]["t"])).total_seconds() < 5 * 60:   # เขียนทับเฉพาะรอบที่ซ้อนกัน (ห่างไม่ถึง 5 นาที)
        pts[-1] = point
    else:
        pts.append(point)
    out = {"updated": now.isoformat(timespec="minutes"),
           "lake": lake or hist.get("lake"), "points": pts, "hr": hr}
    with open("history.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))



AIR_URLS = ["http://air4thai.pcd.go.th/services/getNewAQI_JSON.php",
            "https://air4thai.pcd.go.th/services/getNewAQI_JSON.php"]
AIR_KEY = "หาดใหญ่"


def air_quality():
    # คุณภาพอากาศจากสถานีกรมควบคุมมลพิษ (Air4Thai) ใน อ.หาดใหญ่ -> aqi.json
    out = {"updated": datetime.now(TH).isoformat(timespec="minutes"), "source": "Air4Thai"}
    data = None
    for u in AIR_URLS:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0 (hatyai-flood-monitor)"})
            # เว็บ Air4Thai ส่งใบรับรอง SSL ไม่ครบชุด เครื่องของ GitHub จึงตรวจไม่ผ่าน
            # ข้อมูลนี้เป็นค่าฝุ่นสาธารณะแบบอ่านอย่างเดียว จึงยอมข้ามการตรวจใบรับรองเฉพาะแหล่งนี้
            ctx = ssl._create_unverified_context()
            with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
                data = json.loads(r.read().decode("utf-8-sig"))
            break
        except Exception as e:
            out["error"] = str(e)[:200]
    if data is None:
        with open("aqi.json", "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        return
    cands = []
    for st in data.get("stations") or []:
        text = (st.get("nameTH") or "") + " " + (st.get("areaTH") or "")
        if AIR_KEY not in text:
            continue
        last = st.get("AQILast") or {}
        pm = last.get("PM25") or {}
        aqi = last.get("AQI") or {}
        cands.append({"id": st.get("stationID"), "name": st.get("nameTH"), "area": st.get("areaTH"),
                      "date": last.get("date"), "time": last.get("time"),
                      "pm25": pm.get("value"), "pm25_color": pm.get("color_id"),
                      "aqi": aqi.get("aqi"), "aqi_color": aqi.get("color_id")})
    cands.sort(key=lambda c: 0 if "เทศบาลนคร" in (c["name"] or "") + (c["area"] or "") else 1)
    out.pop("error", None)
    out["station"] = cands[0] if cands else None
    out["all"] = cands
    with open("aqi.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)



# ===== ตรวจความแม่นของพยากรณ์ (verify.json) =====
# ทุกวัน: ก่อน 06:00 น. บันทึกฝนพยากรณ์ "ทั้งวันนี้" ของแต่ละแบบจำลอง (จุดกลางเมืองหาดใหญ่)
#        หลังเที่ยงคืน: รวมฝนวัดจริงของเมื่อวานจากเครื่องวัดใน อ.หาดใหญ่ (เฉลี่ยของ 2 สถานีที่ฝนตกมากที่สุด)
VER_MODELS = {"ecmwf_ifs025": "ECMWF", "gfs_seamless": "GFS", "icon_seamless": "ICON", "jma_seamless": "JMA"}
VER_LAT, VER_LON = 7.01, 100.47
VER_KEEP_DAYS = 90


def forecast_today():
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&daily=precipitation_sum"
           "&models=%s&forecast_days=1&timezone=Asia%%2FBangkok" % (VER_LAT, VER_LON, ",".join(VER_MODELS)))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (hatyai-flood-monitor)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        d = json.loads(r.read().decode("utf-8"))
    daily = d.get("daily") or {}
    out = {}
    for m, label in VER_MODELS.items():
        v = (daily.get("precipitation_sum_" + m) or [None])[0]
        if v is not None:
            out[label] = round(float(v), 1)
    if not out and (daily.get("precipitation_sum") or [None])[0] is not None:
        out["ECMWF"] = round(float(daily["precipitation_sum"][0]), 1)
    return out


def observed_day(hr, day):
    # ฝนรวมของวัน (00:00–24:00) ต่อสถานี จากฝนรายชั่วโมง ใช้เฉพาะสถานีที่มีข้อมูลอย่างน้อย 18 ชม.
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TH)
    end = start + timedelta(days=1)
    sums = []
    for code, rows in hr.items():
        vals = [v for t, v in rows.items() if v is not None and parse_th(t) and start < parse_th(t) <= end]
        if len(vals) >= 18:
            sums.append(sum(vals))
    if not sums:
        return None, 0
    sums.sort(reverse=True)
    v = (sums[0] + sums[1]) / 2 if len(sums) >= 2 else sums[0]
    return round(v, 1), len(sums)


def verify():
    now = datetime.now(TH)
    today = now.strftime("%Y-%m-%d")
    ver = {"days": {}}
    if os.path.exists("verify.json"):
        try:
            with open("verify.json", encoding="utf-8") as f:
                ver = json.load(f)
        except Exception:
            ver = {"days": {}}
    days = ver.setdefault("days", {})
    rec = days.setdefault(today, {})
    if not rec.get("fc") and now.hour < 9:   # ปกติบันทึกก่อน 06:00 ถ้ารอบเช้าพลาด ยอมบันทึกได้ถึง 09:00
        try:
            fc = forecast_today()
            if fc:
                rec["fc"] = fc
                rec["fc_at"] = now.isoformat(timespec="minutes")
        except Exception as e:
            ver["error"] = str(e)[:200]
    try:
        with open("history.json", encoding="utf-8") as f:
            hr = json.load(f).get("hr") or {}
    except Exception:
        hr = {}
    for day, r in days.items():
        if day < today and r.get("obs") is None:
            obs, n = observed_day(hr, day)
            if obs is not None:
                r["obs"] = obs
                r["obs_n"] = n
    cut = (now - timedelta(days=VER_KEEP_DAYS)).strftime("%Y-%m-%d")
    ver["days"] = {d: r for d, r in sorted(days.items()) if d >= cut and r}
    ver["updated"] = now.isoformat(timespec="minutes")
    ver["models"] = list(VER_MODELS.values())
    with open("verify.json", "w", encoding="utf-8") as f:
        json.dump(ver, f, ensure_ascii=False, indent=1)


main()
try:
    air_quality()
except Exception:
    pass
try:
    verify()
except Exception:
    pass
