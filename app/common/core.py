"""学习通接口的公共部分

登录、选实习计划、终端表格对齐工具。业务逻辑在 clockin.py 和 weekly.py。
"""
import os

import requests

# 学习通移动端 UA
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 12; Redmi K30 Pro Zoom Edition Build/SKQ1.211006.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/95.0.4638.74 "
        "Mobile Safari/537.36 (device:Redmi K30 Pro Zoom Edition) Language/zh_CN "
        "com.chaoxing.mobile/ChaoXingStudy_3_6.2.8_android_phone_1050_234 (@Kalimdor)_"
        "8c0587fc07ee4c25bdbbb5d7a90d8152"
    )
}

LOGIN_URL = "https://passport2.chaoxing.com/api/login"
PLAN_LIST_URL = "https://sx.chaoxing.com/internship/planUser/myPlanList"
PLAN_DETAIL_URL = "https://sx.chaoxing.com/internship/planUser/getDataById"
PLAN_CONF_URL = "https://sx.chaoxing.com/internship/dgsxpc"
DATE_RECORD_URL = "https://sx.chaoxing.com/internship/clockin-user/get/stu/{plan_id}/date"

MSG_SESSION_EXPIRED = "登录失败，请检查用户名密码后重试"


# ---------------- 请求封装 ----------------

def login_session(user):
    """登录，返回 (session, 登录接口的 json)

    有 App 会话凭证（credentials/）时优先用它：网页登录拿不到 sso_puid、sso_t、
    sso_v 那套字段，打卡会被服务端判「打卡异常」。凭证带的 App UA 同步写回
    HEADERS，避免后续请求又退回网页端身份。
    """
    try:
        from app.common import app_session
        session, cred = app_session.session_for(user.get("username", ""))
    except Exception:
        session, cred = None, None
    if session is not None:
        HEADERS.clear()
        HEADERS.update(app_session.CRED_HEADERS)
        return session, {"result": True, "cred": True,
                         "msg": "App 凭证，{} 到期".format(cred.get("expires_at", ""))}

    session = requests.session()
    try:
        from app.common import app_session
        app_session.apply_retry(session)
    except Exception:
        pass
    resp = session.post(
        "{}?name={}&pwd={}&schoolid={}&verify=0".format(
            LOGIN_URL, user.get("username", ""), user.get("password", ""), user.get("schoolid", "")),
        headers=HEADERS, timeout=20,
    ).json()
    return session, resp


def get_json(session, url):
    """GET 一个接口；被重定向到登录页时返回 None"""
    res = session.get(url, headers=HEADERS, timeout=20)
    if res.url != url:
        return None
    try:
        return res.json()
    except Exception:
        return {"result": -1, "errorMsg": res.text[:200]}


def pick_running_plan(session):
    """取进行中的实习计划，没有则取第一条；登录失效返回 None"""
    data = get_json(session, PLAN_LIST_URL)
    if not data:
        return None
    plans = data.get("data") or []
    running = [p for p in plans if p.get("planStatus") == 1]
    if running:
        return running[0]
    return plans[0] if plans else None


# ---------------- 终端表格 ----------------

def disp_width(text):
    """中文按 2 列宽计算"""
    width = 0
    for ch in str(text):
        width += 2 if "\u4e00" <= ch <= "\u9fff" or ch in "（）：，。" else 1
    return width


def pad(text, width):
    text = str(text)
    return text + " " * max(0, width - disp_width(text))


# ---------------- 终端颜色 ----------------
# 通过＝绿色，没通过＝红色。只作用于屏幕输出，写日志时用不带色的原文。

GREEN = "\033[32m"
RED = "\033[31m"
RESET = "\033[0m"

_ANSI_READY = False


def _enable_ansi():
    """Windows 控制台默认不解析 ANSI，先空跑一次命令打开 VT 支持"""
    global _ANSI_READY
    if _ANSI_READY:
        return
    _ANSI_READY = True
    if os.name == "nt":
        try:
            os.system("")
        except Exception:
            pass


def color(text, ok):
    """ok=True 绿，False 红，None 原样"""
    if ok is None:
        return str(text)
    _enable_ansi()
    return "{}{}{}".format(GREEN if ok else RED, text, RESET)


def pad_color(text, width, ok):
    """先按显示宽度补齐再上色，保证列对齐"""
    return color(pad(text, width), ok)


def table(headers, rows, marks=None, indent=2, logger=None):
    """打印对齐的表格

    列宽按中文占 2 列自动取最大值，不用手写宽度。
    marks 与 rows 同形状，元素 True 绿 / False 红 / None 原色。
    logger 收到的是不带颜色码的纯文本，用来写日志。
    """
    cols = len(headers)
    rows = [[str(c) for c in row] for row in rows]

    widths = []
    for i in range(cols):
        width = disp_width(headers[i])
        for row in rows:
            if i < len(row):
                width = max(width, disp_width(row[i]))
        widths.append(width)

    prefix = " " * indent

    def plain(row):
        cells = [pad(row[i] if i < len(row) else "", widths[i]) for i in range(cols)]
        return (prefix + "  ".join(cells)).rstrip()

    head = plain(headers)
    lines = [head] + [plain(row) for row in rows]
    width = max(disp_width(x) for x in lines) if lines else disp_width(head)
    print(head)
    print(prefix + "-" * max(0, width - indent))
    if logger:
        logger(head.strip())

    for ri, row in enumerate(rows):
        flags = marks[ri] if marks and ri < len(marks) else None
        cells = []
        for i in range(cols):
            text = row[i] if i < len(row) else ""
            flag = flags[i] if flags and i < len(flags) else None
            cells.append(pad_color(text, widths[i], flag))
        print((prefix + "  ".join(cells)).rstrip())
        if logger:
            logger(plain(row))


def fmt_progress(done, should, unit="篇", pending=0):
    """已交/应交 → 9/10（90%） 差1篇；pending＝已提交待批阅的篇数，不算缺交"""
    try:
        done = int(done or 0)
        should = int(should or 0)
        pending = int(pending or 0)
    except (TypeError, ValueError):
        return "-"
    if should <= 0:
        return "无需提交"
    text = "{}/{}（{:.0f}%）".format(done, should, done * 100.0 / should)
    if pending > 0:
        text += " 待批阅{}篇".format(pending)
    left = should - done - pending
    if left > 0:
        text += " 差{}{}".format(left, unit)
    return text
