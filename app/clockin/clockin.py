"""打卡

新版实习打卡（学习通已停用旧版接口），以及批量打卡与状态汇总。
"""
import json
import math
import os
import random
import re
import traceback
from datetime import datetime
from time import sleep

from app.common import core
from app.common.core import HEADERS, get_json, login_session, pick_running_plan, MSG_SESSION_EXPIRED
from app.common.settings import load_config, log_message, log_only

ADD_CLOCKIN_URL = "https://sx.chaoxing.com/internship/clockin-user/stu/addclockin/{}"
ADD_CLOCKIN_ONCE_URL = "https://sx.chaoxing.com/internship/clockin-user/stu/addclockinOnceInDay/{}"

# App 版签到页：网页版（pc/stu-signIn）只能看日历，真正能提交的是 app/stu-clockin
SIGNIN_PAGE_URL = "https://sx.chaoxing.com/internship/clockin-user/app/stu-clockin/{}"

APP_UA = ("Mozilla/5.0 (Linux; Android 15; SM-N9006 Build/V417IR; wv) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Version/4.0 Chrome/110.0.5481.154 Mobile Safari/537.36 "
          "(schild:adf0b9e0ee6bd58efc9c057d8d0364fa) (device:SM-N9006) Language/zh_CN_#Hans "
          "com.chaoxing.mobile/ChaoXingStudy_3_7.0.4_android_phone_10995_342 (@Kalimdor)_"
          "78990766cfa444218a6ae0374afde271")

PAGE_HEADERS = dict(HEADERS, **{
    "User-Agent": APP_UA,
    "X-Requested-With": "com.chaoxing.mobile",
})

POST_HEADERS = dict(HEADERS, **{
    "User-Agent": APP_UA,
    "X-Requested-With": "XMLHttpRequest",
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "Origin": "https://sx.chaoxing.com",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
})

# 服务端会拿它做反作弊判定：空值直接返回「打卡异常」。
# 页面脚本在非原生定位环境下用的是 {"navigator.userAgent": 当前 UA}，照抄即可通过。
MOCK_DATA = json.dumps({"navigator.userAgent": APP_UA}, ensure_ascii=False)

# 打卡结果代号
OK, FAIL, SKIP, NO_LOGIN = 1, 2, 3, 0

PLAN_STATUS = {1: "进行中", 2: "已结束", 3: "未开始"}
SX_STATUS = {0: "未实习", 1: "实习中", 2: "免实习", 3: "终止实习"}


# ---------------- 新版打卡 ----------------

def _print_plan_table(plans):
    rows = [[str(i), p["planName"], p["planStatus"], p["sxStatus"],
             "{}-{}".format(p["planStartTime"], p["planEndTime"]), p["recruitNames"]]
            for i, p in enumerate(plans, 1)]
    core.table(["ID", "实习计划名称", "计划状态", "实习状态", "实习时间", "实习岗位"], rows)


def _choose_plan(plans, auto):
    """auto=True 时自动选进行中的计划，否则让用户输 ID"""
    if auto:
        running = [p for p in plans if p["planStatus"] == "进行中"]
        plan = running[0] if running else plans[0]
        print("自动选择实习计划：{}（{}）".format(plan["planName"], plan["planStatus"]))
        return plan
    while True:
        text = input("输入要进行实习打卡的ID：").strip()
        if text.isdigit() and 0 < int(text) <= len(plans):
            return plans[int(text) - 1]
        print("ID输入错误，请重新输入")


def _ask_clock_type():
    """返回 ('0'|'1', '上班'|'下班')"""
    while True:
        value = input("请输入上下班打卡状态，输入0为上班打卡，输入1为下班打卡：").strip()
        if value in ("0", "1"):
            return value, ("上班" if value == "0" else "下班")
        print("输入错误，请重新输入")


def _fmt_point(point):
    """经度,纬度 统一成 6 位小数

    服务端按真实 App（百度定位）的精度解析定位串，位数不够会解析成 (0,0)，
    记录里就会出现距离异常大的位置问题。统一成 6 位小数即可。
    """
    try:
        lon, lat = [float(x) for x in str(point).split(",")]
        return "{:.6f},{:.6f}".format(lon, lat)
    except Exception:
        return point


def _distance_m(a, b):
    """两个 "经度,纬度" 之间的大圆距离（米），取不到坐标返回 0"""
    try:
        lon1, lat1 = [float(x) for x in str(a).split(",")]
        lon2, lat2 = [float(x) for x in str(b).split(",")]
    except Exception:
        return 0
    rad = math.radians
    dp = rad(lat2 - lat1)
    dl = rad(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(rad(lat1)) * math.cos(rad(lat2)) * math.sin(dl / 2) ** 2
    return int(2 * 6371000 * math.asin(math.sqrt(h)))


def _clockin_radius(user, allow_offset):
    """打卡取点半径（米）

    平台允许的偏差是 allow_offset（通常是 2000 米），但真落在两公里外的另一个片区
    反而更像假的：地址反查会跳到别的路名。默认取允许范围的四分之一、且不超过 500 米，
    需要更大范围时在 users.json 里给账号写 "clockin_radius": 1200。
    """
    limit = float(allow_offset or 2000)
    try:
        custom = float(user.get("clockin_radius") or 0)
    except (TypeError, ValueError):
        custom = 0
    if custom > 0:
        return max(1.0, min(custom, limit))
    return max(1.0, min(limit * 0.25, 500.0))


def _random_point_in_radius(center, radius_m):
    """以考勤点为圆心，在 radius_m 米半径内随机取一个点（面积均匀分布）

    真实 App 的定位一定和考勤点有几个到几百米的偏差，距离恒为 0 反而是异常特征；
    这里按 sqrt(u) 采样，保证点在圆内均匀散开，不会全挤在圆心附近。
    """
    try:
        lon, lat = [float(x) for x in str(center).split(",")]
    except (TypeError, ValueError):
        return _fmt_point(center)
    r = radius_m * math.sqrt(random.random())
    theta = random.uniform(0, 2 * math.pi)
    dlat = (r * math.cos(theta)) / 111320.0
    dlng = (r * math.sin(theta)) / (111320.0 * max(0.2, math.cos(math.radians(lat))))
    return "{:.6f},{:.6f}".format(lon + dlng, lat + dlat)


def _json_array_after(html, key):
    """从页面里按括号配对抠出 key: [...] 的 JSON 数组"""
    m = re.search(re.escape(key) + r"\s*:\s*\[", html)
    if not m:
        return None
    start = html.index("[", m.start())
    depth = 0
    for i in range(start, len(html)):
        ch = html[i]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start:i + 1])
                except Exception:
                    return None
    return None


def _signin_page_params(session, plan_id):
    """从 App 版签到页取出提交必需的 salt / addrId / 考勤点信息"""
    try:
        res = session.get(SIGNIN_PAGE_URL.format(plan_id), headers=PAGE_HEADERS, timeout=25)
    except Exception:
        return None
    if res.status_code != 200 or "stuClockin" not in res.text:
        return None
    html = res.text

    def pick(pattern):
        matched = re.search(pattern, html)
        return matched.group(1) if matched else ""

    params = {
        "salt": pick(r'salt\s*:\s*"([0-9a-fA-F]{16,})"'),
        "addr_id": pick(r'addrId\s*:\s*(\d+)'),
        "point": pick(r'location\s*:\s*"(-?\d+\.?\d*,-?\d+\.?\d*)"'),
        "address": "",
        "work_start": "",
        "work_end": "",
    }
    if not params["salt"] or not params["addr_id"]:
        return None

    # 页面里的地址表按 addrId 取当前考勤点（地址文本、上下班时间要和它一致，否则服务端判异常）
    for item in _json_array_after(html, "dbRecruitAddressList") or []:
        if str(item.get("id")) == params["addr_id"]:
            params["address"] = item.get("address") or ""
            params["point"] = item.get("signOutLocation") or params["point"]
            params["work_start"] = item.get("workStart") or ""
            params["work_end"] = item.get("workEnd") or ""
            break

    # 页面地图上的定位点就是 App 发打卡请求时带的经纬度，有就优先用它
    map_lng = pick(r'id="baiduMap"[^>]*?lng="(-?\d+\.?\d*)"')
    map_lat = pick(r'id="baiduMap"[^>]*?lat="(-?\d+\.?\d*)"')
    if map_lng and map_lat:
        params["point"] = "{},{}".format(map_lng, map_lat)
    return params


def new_clockin(session, user, clock_type=None):
    """新版打卡，返回 (代号, 提示)"""
    address = user.get("address", "")
    remark = user.get("remark", "")
    pictures = user.get("pictureAry") or []

    data = get_json(session, core.PLAN_LIST_URL)
    if data is None:
        return NO_LOGIN, MSG_SESSION_EXPIRED
    if data.get("result") != 0 or not data.get("data"):
        return FAIL, "未找到新版实习打卡任务"

    plans = []
    for d in data["data"]:
        plans.append({
            "planName": d["planName"],
            "planId": d["planId"],
            "planUserId": d["id"],
            "planStatus": PLAN_STATUS.get(d["planStatus"], ""),
            "sxStatus": SX_STATUS.get(d["sxStatus"], ""),
            "planStartTime": d["planStartTime"],
            "planEndTime": d["planEndTime"],
            "recruitNames": d["recruitNames"],
        })
    _print_plan_table(plans)
    plan = _choose_plan(plans, auto=clock_type is not None)

    detail = get_json(session, "{}?planId={}&planUserId={}".format(
        core.PLAN_DETAIL_URL, plan["planId"], plan["planUserId"]))
    if detail is None:
        return NO_LOGIN, MSG_SESSION_EXPIRED
    if detail.get("result") != 0 or detail.get("data") is None:
        return FAIL, detail.get("errorMsg")

    periods = detail["data"].get("userPeriods") or []
    if periods:
        recruit = periods[0]["planUserRecruit"]["recruitVo"]
        work_start, work_end = recruit["workStart"], recruit["workEnd"]
    else:
        work_start = work_end = ""

    conf = get_json(session, "{}/{}".format(core.PLAN_CONF_URL, plan["planId"]))
    if conf is None:
        return NO_LOGIN, MSG_SESSION_EXPIRED
    if conf.get("result") != 0 or conf.get("data") is None:
        return FAIL, conf.get("errorMsg")
    on_time_sign = conf["data"]["isontimesign"]
    allow_offset = conf["data"]["offset"] or 2000

    today_url = "{}?date={}".format(
        core.DATE_RECORD_URL.format(plan_id=plan["planId"]), datetime.now().strftime("%Y-%m-%d"))
    today = get_json(session, today_url)
    if today is None:
        return NO_LOGIN, MSG_SESSION_EXPIRED
    if today.get("result") != 0 or today.get("data") is None:
        # 新计划当天没有安排签到时，date 接口返回 result=1、data=null、errorMsg="未签到"
        if today.get("data") is None and "未签到" in str(today.get("errorMsg") or ""):
            return SKIP, "平台还没有生成今天的签到记录，已跳过"
        return FAIL, today.get("errorMsg") or "查询今日签到记录失败"

    record = today["data"]
    # 判据：有 id 记录＝今天安排了签到（周末也算）；sclockinStatus 1＝已签，0＝未签
    # 注意 sshouldSignTime / eshouldSignTime 在部分学校恒为 null，不能用来判断
    if not record.get("id"):
        return SKIP, "平台没生成今天的签到记录，已跳过"
    if record.get("sclockinStatus") == 1:
        return SKIP, "今日已打卡"
    # 状态 10＝平台判的位置异常，可以重签覆盖（重提会刷新距离和状态）
    if record.get("sclockinTime") and record.get("sclockinStatus") != 10:
        return SKIP, "今日已打卡"

    if clock_type is None:
        clock_type, status_name = _ask_clock_type()
    else:
        status_name = "上班" if clock_type == "0" else "下班"

    params = _signin_page_params(session, plan["planId"])
    if not params:
        return FAIL, "打卡失败：拿不到签到页的 salt 参数（签到页可能改版）"

    # 每次打卡都重新从签到页读一次经纬度（不用 users.json 里缓存的值），
    # 提交的 geolocation / changeLocation 与平台页面完全一致，不会出现距离异常。
    point = params["point"]
    if not point:
        return FAIL, "打卡失败：签到页没有下发考勤点坐标，请确认账号有可用的打卡地址"
    point = _fmt_point(point)

    # 定位仿真：以考勤点为圆心，在平台允许的半径内随机取一个点。
    # 真实 App 的定位永远有几十到几百米偏差，距离恒为 0 反而是异常特征。
    radius = _clockin_radius(user, allow_offset)
    geo = _random_point_in_radius(point, radius)
    distance = _distance_m(geo, point)
    in_range = 0 if distance <= int(allow_offset or 2000) else 1
    geo_desc = "坐标 {}（距考勤点 {} 米，取点半径 {} 米）".format(geo, distance, int(radius))

    # 注意：经纬度只能放在 URL 的 geolocation / changeLocation 查询参数里，
    # body 里再带一份会让服务端把定位解析成 (0,0)，直接判位置异常（状态码 10）。
    payload = {
        "isOnTimeSign": on_time_sign,
        "cfaid": "",
        "mockData": MOCK_DATA,
        "id": record["id"],
        "type": clock_type,
        "recruitId": record["recruitId"],
        "pcid": record["pcid"],
        "pcmajorid": record.get("pcmajorid") or "",
        "address": params["address"] or address,
        "remark": remark,
        "workStart": params["work_start"] or work_start,
        "workEnd": params["work_end"] or work_end,
        "images": json.dumps(pictures) if pictures else "",
        "allowOffset": allow_offset,
        "offset": distance,
        "offduty": 0,
        "codecolor": "",
        "havestar": "",
        "worktype": "",
        "statusName": status_name,
        "shouldSignAddress": record.get("sshouldSignAddress") or "",
    }

    # 地址文本按考勤点那条填（去掉 - 分隔符只是为了和 App 上报的一致，和距离无关）。
    # 万一某条文本被服务端嫌弃导致超范围，会换下一条重试。
    addresses = []
    for cand in (params.get("address"), record.get("sshouldSignAddress"), address):
        cand = _clean_address(cand)
        if cand and cand not in addresses:
            addresses.append(cand)
    if not addresses:
        addresses = [""]
    payload["address"] = addresses[0]

    plan_id = plan["planId"]

    def build_url(base):
        u = base.format(record["cxid"])
        return u + "?salt={}&inir={}&geolocation={}&changeLocation={}&addrId={}".format(
            params["salt"], in_range, geo, geo, params["addr_id"])

    # 平台页面 JS 的规则：isOnTimeSign == 1 走 addclockin，否则走 addclockinOnceInDay。
    # isontimesign=0 的计划调 addclockin 会回「请刷新后再试」，所以直接走 onceInDay。
    first_url = ADD_CLOCKIN_URL if int(on_time_sign or 0) == 1 else ADD_CLOCKIN_ONCE_URL
    first_name = "addclockin" if first_url == ADD_CLOCKIN_URL else "addclockinOnceInDay"

    if os.environ.get("CLOCKIN_DRY_RUN"):
        log_message("[演练] 接口 {}｜{}".format(first_name, geo_desc))
        return OK, "演练模式未提交｜{}｜地址 {}".format(geo_desc, payload["address"])

    last_msg = ""
    for addr in addresses:
        payload["address"] = addr
        log_message("打卡提交：{}｜{}｜地址 {}".format(first_name, geo_desc, addr or "(空)"))
        ok, msg = _submit_clockin(session, build_url(first_url), payload, plan_id)
        last_msg = msg
        if not ok:
            continue
        sleep(1.5)
        cur = _today_record(session, plan_id)
        dist = cur.get("sdistance")
        if _position_ok(cur, allow_offset) is False:
            log_message("地址「{}」提交后距离 {} 米，超出 {} 米，换地址文本重试".format(
                addr, dist, allow_offset))
            continue
        return OK, "{}｜平台距离 {} 米｜{}".format(
            msg, dist, _detail_state(session, plan_id, clock_type))

    # 第一档没成功，先确认平台有没有其实已经记为正常签到，避免二次提交
    sleep(1.5)
    cur = _today_record(session, plan_id)
    if cur.get("sclockinStatus") == 1 or cur.get("eclockinStatus") == 1:
        return OK, "{}（平台已记为签到）｜距离 {} 米｜{}".format(
            last_msg, cur.get("sdistance"), _detail_state(session, plan_id, clock_type))
    # 状态 10（位置异常）不算成功，继续往下重签

    # 第二档：回退另一个接口，保证这天不算漏签
    other_url = ADD_CLOCKIN_ONCE_URL if first_url == ADD_CLOCKIN_URL else ADD_CLOCKIN_URL
    other_name = "addclockinOnceInDay" if other_url == ADD_CLOCKIN_ONCE_URL else "addclockin"
    log_message("{} 未成功（{}），回退 {}".format(first_name, last_msg, other_name))
    ok2, msg2 = _submit_clockin(session, build_url(other_url), payload, plan_id)
    if ok2:
        return OK, "{}｜{}".format(msg2, _detail_state(session, plan_id, clock_type))
    return FAIL, "打卡失败：{} {}；{} {}".format(first_name, last_msg, other_name, msg2)


def _submit_clockin(session, url, payload, plan_id):
    """发一次打卡请求，返回 (是否已落地, 提示)"""
    try:
        res = session.post(url, headers=dict(
            POST_HEADERS, Referer=SIGNIN_PAGE_URL.format(plan_id)), data=payload, timeout=30)
    except Exception as e:
        return False, "网络异常：{}".format(e)
    if res.url != url:
        return False, MSG_SESSION_EXPIRED

    try:
        body = res.json()
    except Exception:
        body = None

    # 学习通失败时也可能返回 result=0，必须同时检查 errorMsg
    if isinstance(body, dict):
        if res.status_code == 200 and body.get("result") == 0 and not body.get("errorMsg"):
            data = body.get("data") if isinstance(body.get("data"), dict) else {}
            if str(data.get("status")) == "10":
                return False, "平台判为位置异常（签到距离过远）"
            return True, "打卡成功"
        message = body.get("errorMsg") or body.get("msg") or body.get("error") or res.text
        if "无权限" in str(message):
            return False, "接口返回无权限（签到页已改版，需重新抓参数）"
        if "打卡异常" in str(message):
            return False, "服务端判定打卡异常"
        return False, str(message)[:160]
    if "成功" in res.text:
        return True, "打卡成功"
    return False, res.text[:160]


def _today_record(session, plan_id):
    """读当天打卡记录（直连，不走 get_json，避免被登录态判断吞掉）"""
    url = "{}?date={}".format(core.DATE_RECORD_URL.format(plan_id=plan_id),
                              datetime.now().strftime("%Y-%m-%d"))
    try:
        res = session.get(url, headers=PAGE_HEADERS, timeout=25)
        return (res.json().get("data") or {})
    except Exception:
        return {}


def _clean_address(text):
    """平台自带的地址文本是「省-市-区-街道-门牌」，提交时去掉分隔符，
    和 App 实际上报的写法一致（是否带分隔符不影响距离计算）。"""
    if not text:
        return ""
    text = str(text).strip()
    if text.count("-") >= 2:
        text = text.replace("-", "")
    return text


def _position_ok(record, allow_offset):
    """判断平台算出来的签到距离是否落在允许半径内"""
    if not record:
        return None
    dist = record.get("sdistance")
    if dist in (None, ""):
        return None
    try:
        return float(dist) <= float(allow_offset or 2000)
    except Exception:
        return None


def _detail_state(session, plan_id, clock_type):
    """提交后回查记录，确认平台有没有写入时间和定位地址"""
    r = _today_record(session, plan_id)
    if clock_type == "1":
        t, a, st = r.get("eclockinTime"), r.get("eclockinAddress"), r.get("eclockinStatus")
    else:
        t, a, st = r.get("sclockinTime"), r.get("sclockinAddress"), r.get("sclockinStatus")
    if t:
        return "记录明细 {}｜定位 {}".format(t[11:19], a or "地址未回填")
    if st == 1:
        return "平台只落了状态位，没写时间和定位地址"
    return "记录里暂时还查不到本次打卡"


def clockin(user, clock_type=None):
    """登录并打卡，返回给用户看的结论文字"""
    session, resp = login_session(user)
    if not resp.get("result"):
        print("用户 {} 登录失败，请检查用户名密码".format(user.get("username", "")))
        return "登录失败"
    print("用户 {} 登录成功".format(user.get("username", "")))
    print("使用新版打卡")
    return new_clockin(session, user, clock_type)[1]


# ---------------- 状态汇总 ----------------

def _pending_week_count(session, plan_id, detail):
    """已提交但老师还没批阅的周报篇数。

    平台详情里的 weekReport 只统计已批阅通过的，刚交上去那几天会一直显示差 1 篇；
    这里逐周查表单纯数据里的 pre 标记（1＝已提交），扣掉已通过的得到待批阅数。
    """
    try:
        due = int(detail.get("weekReportShouldSubmitByToday") or 0)
        done = int(detail.get("weekReport") or 0)
    except (TypeError, ValueError):
        return 0
    if due <= 0:
        return 0
    try:
        from app.report import report_browser
    except Exception:
        return 0
    submitted = 0
    for week in range(1, min(due, 30) + 1):
        apply_info = report_browser.fetch_apply_info(session, plan_id, week)
        if apply_info and apply_info.get("pre") == 1:
            submitted += 1
    return max(0, submitted - done)


def fetch_user_summary(user):
    """单个用户：今日打卡、累计打卡、weekly/月报进度"""
    info = {
        "username": user.get("username", ""),
        "remark": user.get("remark", ""),
        "enabled": bool(user.get("enabled")),
        "plan_name": "",
        "today_in": None, "today_out": None,
        "today_in_status": None, "today_out_status": None,
        "today_has_task": None,
        "sign_done": None, "sign_should": None,
        "week_done": None, "week_should": None,
        "week_pending": 0,
        "month_done": None, "month_should": None,
        "error": None,
    }
    try:
        session, resp = login_session(user)
        if not resp.get("result"):
            info["error"] = "登录失败：{}".format(resp.get("errorMsg") or "账号或密码错误")
            return info
        plan = pick_running_plan(session)
        if not plan:
            info["error"] = "没有可用的实习计划"
            return info

        info["plan_name"] = plan.get("planName", "")
        detail = get_json(session, "{}?planId={}&planUserId={}".format(
            core.PLAN_DETAIL_URL, plan["planId"], plan["id"])) or {}
        detail = detail.get("data") or {}
        info["sign_done"] = detail.get("signNum")
        info["sign_should"] = detail.get("signShouldSubmitByToday")
        info["week_done"] = detail.get("weekReport")
        info["week_should"] = detail.get("weekReportShouldSubmitByToday")
        info["week_pending"] = _pending_week_count(session, plan["planId"], detail)
        info["month_done"] = detail.get("monthReport")
        info["month_should"] = detail.get("monthReportShouldSubmitByToday")

        today = get_json(session, "{}?date={}".format(
            core.DATE_RECORD_URL.format(plan_id=plan["planId"]),
            datetime.now().strftime("%Y-%m-%d"))) or {}
        today = today.get("data") or {}
        info["today_in"] = today.get("sclockinTime")
        info["today_out"] = today.get("eclockinTime")
        # 平台有时只置状态不写时间（一次打卡接口写入的记录常见），单独留标记给界面
        info["today_in_status"] = today.get("sclockinStatus")
        info["today_out_status"] = today.get("eclockinStatus")
        # 平台今天没有下发签到记录（未到实习周期/非打卡日）时为 False，界面显示「无需打卡」
        info["today_has_task"] = bool(today.get("id"))
        info["should_sign"] = bool(today.get("id")) and today.get("sclockinStatus") != 1
    except Exception as e:
        info["error"] = str(e)
    return info


def _result_ok(text):
    """打卡结果算不算通过：成功、已打、跳过都算；含失败/异常字样算没通过"""
    text = str(text)
    return not any(k in text for k in ("失败", "异常", "错误", "未成功"))


def print_summary_table(summaries):
    """打印打卡/周报汇总表（通过绿色、没通过红色；日志里存无色原文）"""
    headers = ["状态", "用户", "备注", "今日上班", "今日下班", "累计打卡", "周报", "月报"]
    rows, marks, errors = [], [], []

    for s in summaries:
        state = "启用" if s.get("enabled") else "未启用"
        if s["error"]:
            rows.append([state, s["username"], s["remark"], "--", "--", "--", "--", "--"])
            marks.append([False, None, None, False, False, False, False, False])
            errors.append((s["username"], s["error"]))
            continue

        sign = "{}/{}".format(s["sign_done"] or 0, s["sign_should"] or 0)
        if s["sign_should"]:
            sign += "（{:.0f}%）".format((s["sign_done"] or 0) * 100.0 / s["sign_should"])
        week_text = core.fmt_progress(s["week_done"], s["week_should"], pending=s.get("week_pending") or 0)
        month_text = core.fmt_progress(s["month_done"], s["month_should"])
        in_text = s["today_in"][11:19] if s["today_in"] else (
            "已签" if s.get("today_in_status") == 1 else "--")
        out_text = s["today_out"][11:19] if s["today_out"] else (
            "已签" if s.get("today_out_status") == 1 else "--")
        # status=10 是平台判的位置异常，时间照显示但打红标记，避免看不出来
        if s.get("today_in_status") == 10 and s["today_in"]:
            in_text += " ⚠"
        if s.get("today_out_status") == 10 and s["today_out"]:
            out_text += " ⚠"
        rows.append([
            state,
            s["username"],
            s["remark"],
            in_text,
            out_text,
            sign,
            week_text,
            month_text,
        ])
        sign_ok = bool(s["sign_done"]) and (
            not s["sign_should"] or (s["sign_done"] or 0) >= s["sign_should"])
        # status=10 被判位置异常的日子一律标红，哪怕记录里有时间
        in_ok = s.get("today_in_status") != 10 and (
            bool(s["today_in"]) or s.get("today_in_status") == 1)
        out_ok = s.get("today_out_status") != 10 and (
            bool(s["today_out"]) or s.get("today_out_status") == 1)
        marks.append([
            True, None, None, in_ok, out_ok, sign_ok,
            "差" not in week_text,
            "差" not in month_text,
        ])

    print()
    log_message("=== 打卡与周报汇总 ===")
    core.table(headers, rows, marks, logger=log_only)

    for username, message in errors:
        print(core.color("  ! {}：{}".format(username, message), False))

    for s in summaries:
        if not s["error"] and not s["today_in"] and s.get("today_in_status") == 1:
            print(core.color(
                "  * {}：平台已记为签到，但没回填具体时间（不影响完成度）".format(s["username"]), True))


def punch_all():
    """所有启用账号依次打卡，返回 {账号: 结果}；没有可用账号时返回 None"""
    config = load_config()
    users = config.get("users") or []
    if not users:
        print("\n[提示] 还没有配置用户，请先到「3 更多功能 → 2 用户管理」添加")
        return None

    enabled = [u for u in users if u.get("enabled")]
    print("\n共 {} 个用户，其中启用 {} 个".format(len(users), len(enabled)))
    if not enabled:
        print("[提示] 没有启用的用户，请先到「7.用户管理」启用")
        return None

    log_message("=== 一键全部打卡开始 ===")
    results = {}
    for idx, user in enumerate(enabled, 1):
        name = user.get("username") or "(未填写)"
        print("\n[{}/{}] 正在为用户 {}（{}）打卡...".format(idx, len(enabled), name, user.get("remark", "")))
        log_message("开始为用户 {}（{}）执行打卡".format(name, user.get("remark", "")))
        try:
            result = clockin(user, "0")
        except Exception as e:
            result = "打卡异常：{}".format(e)
            traceback.print_exc()
        results[name] = result
        print("    结果：{}".format(core.color(result, _result_ok(result))))
        log_message("用户 {} 打卡结果：{}".format(name, result))
        if idx < len(enabled):
            print("    等待 5 秒后处理下一个用户...")
            sleep(5)
    return results


def show_status(results=None):
    """拉取所有账号的打卡/周报进度并打印汇总，最后给结论提示"""
    results = results or {}
    users = load_config().get("users") or []
    summaries = []
    for user in users:
        info = fetch_user_summary(user)
        info["enabled"] = bool(user.get("enabled"))
        summaries.append(info)

    print_summary_table(summaries)

    print()
    for s in summaries:
        if not s.get("enabled") or s["error"]:
            continue
        name = s["username"]
        message = results.get(name, "")
        if "已跳过" in message or "不是应打卡日" in message:
            print(core.color("· {}：今天无需打卡（{}）".format(name, message), True))
        elif "今日已打卡" in message:
            print(core.color("· {}：今天已经打过卡了".format(name), True))
        elif "打卡成功" in message:
            print(core.color("· {}：今天上班打卡已完成".format(name), True))
        elif message:
            print(core.color("· {}：今天打卡未成功（{}）".format(name, message), False))
        elif s.get("today_in_status") == 10:
            print(core.color(
                "· {}：今日打卡被平台判为位置异常（状态 10），重跑一次会自动重签覆盖".format(name), False))
        pending = s.get("week_pending") or 0
        left = (s["week_should"] or 0) - (s["week_done"] or 0) - pending
        if s["week_should"] and s["week_done"] is not None and left > 0:
            print(core.color("  周报还差 {} 篇未提交，记得补交".format(left), False))
        elif pending > 0:
            print(core.color("  周报已提交，{} 篇待老师批阅".format(pending), True))
    print()


def batch_clockin_all():
    """只打卡 + 汇总（主菜单直接回车也会走这里）"""
    results = punch_all()
    if results is None:
        return
    print("\n正在拉取打卡与周报情况...")
    show_status(results)
