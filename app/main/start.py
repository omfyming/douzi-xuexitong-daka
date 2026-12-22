"""学习通实习打卡助手（入口）

主菜单只保留三条主线：一键跑全部、按用户单独处理、更多功能。
打卡、汇总、周报的实现分别在 app/clockin 与 app/report 下。

用法：双击 start.bat，或在项目目录执行 venv\\Scripts\\python.exe app\\入口\\start.py
"""
import os
import sys

# 代码收在 app/ 下：把项目根加进搜索路径，并把工作目录固定到项目根，
# users.json、weekly/、credentials/ 都按根目录找
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
os.chdir(BASE_DIR)

import traceback
from datetime import datetime
from time import sleep
from tkinter import filedialog

import filetype
import schedule

from app.common import app_session, core
from app.clockin import clockin as clockin_mod
from app.report import weekly
from app.common.core import HEADERS, login_session
from app.common.settings import (LOG_FILE, load_config, log_message, manage_users,
                                     save_config)

TASK_RUNNING = False
SUCCESS_KEYWORDS = ("打卡成功", "今日已打卡", "已经打过卡", "签到成功")
SKIP_KEYWORDS = ("已跳过", "不是应打卡日")


INPUT_EOF = {"hit": False}


def _safe_input(prompt=""):
    """没有输入源（管道读完、Ctrl+C）时返回空串，不让菜单崩掉"""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        INPUT_EOF["hit"] = True
        return ""

# 打卡/周报状态缓存：菜单每次重绘不重复联网，操作后再清空
SUMMARY_CACHE = {"data": None, "at": None}


def _is_settled(result):
    """打卡算完成：成功，或今天本来就不用打"""
    text = str(result)
    return any(k in text for k in SUCCESS_KEYWORDS + SKIP_KEYWORDS)


# ---------------- 状态 ----------------

def summaries_of(config=None, force=False):
    """所有账号的打卡/周报汇总（带缓存，避免每刷一次菜单就联网）"""
    if not force and SUMMARY_CACHE["data"] is not None:
        return SUMMARY_CACHE["data"]

    config = config or load_config()
    users = config.get("users") or []
    if not users:
        SUMMARY_CACHE["data"] = []
        SUMMARY_CACHE["at"] = datetime.now()
        return []

    print("  正在获取打卡与周报状态…")
    data = []
    for user in users:
        info = clockin_mod.fetch_user_summary(user)
        info["enabled"] = bool(user.get("enabled"))
        data.append(info)
    SUMMARY_CACHE["data"] = data
    SUMMARY_CACHE["at"] = datetime.now()
    return data


def clear_summary_cache():
    SUMMARY_CACHE["data"] = None
    SUMMARY_CACHE["at"] = None


def credential_state(user):
    """(凭证状态文字, 是否可用, 到期时间)"""
    cred = app_session.load_cred(user.get("username", ""), ignore_expire=True)
    if not cred:
        return "无凭证", False, "-"
    expired = app_session.is_expired(cred)
    kind = "App" if cred.get("sso_t") else "网页"
    return ("{}·失效".format(kind) if expired else "{}·可用".format(kind)), (not expired), (
        cred.get("expires_at") or "-")


def today_state(summary):
    """(今日打卡文字, 是否通过)"""
    if summary.get("error"):
        return "查询失败", False
    # 状态 10＝平台判的位置异常，哪怕有打卡时间也不算通过，标红提醒
    if summary.get("today_in_status") == 10:
        return "位置异常", False
    if summary.get("today_in"):
        return "已打卡 {}".format(summary["today_in"][11:16]), True
    # 平台有时只置 sclockinStatus=1 不写具体时间，这种情况也算签过
    if summary.get("today_in_status") == 1:
        return "已签", True
    if summary.get("today_has_task") is False:
        return "无需打卡", None
    return "未打卡", False


def week_state(summary):
    """(周报进度文字, 是否交齐)；None 表示查不到，不染色"""
    if not summary or summary.get("error"):
        return "-", None
    text = core.fmt_progress(summary.get("week_done"), summary.get("week_should"),
                             pending=summary.get("week_pending") or 0)
    if "差" in text:
        return text, False
    if "/" in text:
        return text, True
    return text, None


# ---------------- 主菜单 ----------------

def print_credential_status(config, summaries=None):
    summaries = summaries if summaries is not None else summaries_of(config)
    by_user = {str(s.get("username")): s for s in summaries}

    caption = "  凭证状态"
    if SUMMARY_CACHE["at"]:
        caption += "  （截至 {}）".format(SUMMARY_CACHE["at"].strftime("%H:%M"))
    print(caption)

    users = config.get("users") or []
    if not users:
        print("    （还没有账号）")
        return

    rows, marks = [], []
    for user in users:
        state, ok, end = credential_state(user)
        summary = by_user.get(str(user.get("username"))) or {}
        t_text, t_ok = today_state(summary)
        w_text, w_ok = week_state(summary)
        rows.append([user.get("remark") or "-", user.get("username", ""),
                     state, end, t_text, w_text])
        marks.append([None, None, ok, ok, t_ok, w_ok])

    core.table(["备注", "账号", "凭证", "到期时间", "今日打卡", "周报"], rows, marks, indent=4)


def show_menu(config):
    summaries = summaries_of(config)          # 首次会联网，提示留在菜单框之前
    users = config.get("users") or []
    enabled = [u for u in users if u.get("enabled")]
    usable = len([u for u in users if credential_state(u)[1]])

    clock = datetime.now().strftime("%Y-%m-%d %H:%M")
    print()
    print("=" * 72)
    print(core.pad("  豆梓的学习通打卡项目", 56) + clock)
    print("  账号 {} 个  ·  启用 {} 个  ·  凭证可用 {}/{}".format(
        len(users), len(enabled), usable, len(users)))
    print("-" * 72)
    print_credential_status(config, summaries)
    print("-" * 72)
    print("  功能菜单")
    print("    1  一键打卡 + 填写周报")
    print("    2  选择用户")
    print("    3  更多功能")
    print("    0  退出")
    print("-" * 72)


# ---------------- 一键 ----------------

def one_click():
    """全部启用账号打卡 → 交这周该交的周报 → 刷新汇总"""
    results = clockin_mod.punch_all()
    if results is None:
        return
    print("\n" + "-" * 64)
    print("  接着提交周报")
    print("-" * 64)
    weekly.auto_submit_weekly()
    print("\n正在刷新打卡与周报情况...")
    clockin_mod.show_status(results)
    clear_summary_cache()


# ---------------- 选择用户 ----------------

def select_user(config):
    users = config.get("users") or []
    if not users:
        print("\n[提示] 还没有用户，请先到「更多功能 → 用户管理」添加")
        return

    while True:
        summaries = summaries_of(config)
        by_user = {str(s.get("username")): s for s in summaries}

        print("\n  选择用户（输入编号，0 返回）")
        if SUMMARY_CACHE["at"]:
            print("  （状态截至 {}）".format(SUMMARY_CACHE["at"].strftime("%H:%M")))
        rows, marks = [], []
        for i, user in enumerate(users, 1):
            state, ok, _ = credential_state(user)
            summary = by_user.get(str(user.get("username"))) or {}
            t_text, t_ok = today_state(summary)
            w_text, w_ok = week_state(summary)
            rows.append([str(i), user.get("username", ""), user.get("remark") or "-",
                         state, t_text, w_text])
            marks.append([None, None, None, ok, t_ok, w_ok])
        core.table(["编号", "账号", "备注", "凭证", "今日打卡", "周报"], rows, marks, indent=4)

        choice = _safe_input("请输入编号：").strip()
        if choice in ("0", ""):
            return
        if not choice.isdigit() or not 1 <= int(choice) <= len(users):
            print("  没有这个编号")
            continue

        if user_menu(users[int(choice) - 1]):
            clear_summary_cache()


def user_menu(user):
    """单个用户的操作面板，返回是否真的执行过操作"""
    print("  正在获取该用户状态…")
    summary = clockin_mod.fetch_user_summary(user)
    summary["enabled"] = True
    changed = False

    while True:
        state, _, end = credential_state(user)
        t_text, _ = today_state(summary)
        print()
        print("  {}（{}）    凭证 {}  到期 {}  ·  {}  ·  周报 {}".format(
            user.get("remark") or "-", user.get("username", ""),
            state, end, t_text, week_state(summary)[0]))
        print("    1  打卡 + 交周报")
        print("    2  只打卡（上班）")
        print("    3  只打卡（下班）")
        print("    4  只交这周周报")
        print("    5  上传打卡图片")
        print("    0  返回")

        choice = _safe_input("请输入序号：").strip()
        if choice in ("0", ""):
            return changed

        if choice == "1":
            print("打卡结果: {}".format(clockin_mod.clockin(user, "0")))
            weekly.auto_submit_weekly(user.get("username"))
            changed = True
        elif choice == "2":
            print("打卡结果: {}".format(clockin_mod.clockin(user, "0")))
            changed = True
        elif choice == "3":
            print("打卡结果: {}".format(clockin_mod.clockin(user, "1")))
            changed = True
        elif choice == "4":
            weekly.auto_submit_weekly(user.get("username"))
            changed = True
        elif choice == "5":
            upload_picture(user)
            continue
        else:
            print("  没有这个序号")
            continue

        print("  正在刷新该用户状态…")
        summary = clockin_mod.fetch_user_summary(user)
        summary["enabled"] = True


# ---------------- 更多 ----------------

def upload_picture(user):
    """上传打卡图片，返回的 objectid 填到该用户的 pictureAry"""
    session, resp = login_session(user)
    if not resp.get("result"):
        print("  登录失败，请检查用户名密码是否正确")
        sleep(2)
        return

    filepath = filedialog.askopenfilename(
        title="选择拍照图片",
        filetypes=(("图片文件", "*.jpg;*.png;*.gif;*.webp;*.bmp"),))
    if not filepath:
        return
    guessed = filetype.guess(filepath)
    if guessed is None or guessed.extension not in ("jpg", "png", "gif", "webp", "bmp"):
        print("  您选择的文件不是图片文件")
        return

    url = "https://sx.chaoxing.com/internship/usts/file"
    with open(filepath, "rb") as f:
        res = session.post(url, headers=HEADERS, files={"file": f})
    if res.url != url:
        print("  登录失败，请检查用户名密码是否正确")
    else:
        body = res.json()
        if body.get("result") == 0:
            print("  上传成功，文件ID 为 {}，填到该用户的 pictureAry 里即可生效".format(
                body["data"]["objectid"]))
        else:
            print("  上传失败 {}".format(body.get("errorMsg")))
    sleep(2)


def _ask_user_for_uid(uid, users):
    """认不出账号时让用户手选，返回 user 或 None"""
    print("    没认出这台设备上的账号（cxid {}），请指定：".format(uid or "未知"))
    for i, item in enumerate(users, 1):
        print("      {}. {} {}".format(i, item.get("username", ""), item.get("remark", "")))
    print("      0. 跳过")
    try:
        idx = int(_safe_input("      序号：")) - 1
    except ValueError:
        idx = -1
    if 0 <= idx < len(users):
        return users[idx]
    return None


def grab_all_credentials():
    """从模拟器抓 App 凭证

    一台模拟器也能抓全部账号：抓完当前登录的账号，在 App 里换成下一个账号，
    回车继续，脚本会接着读同一台设备。多开实例时会一次性把各实例都读掉。
    """
    config = load_config()
    users = config.get("users") or []
    if not users:
        print("\n[提示] 还没有用户，请先到「更多功能 - 用户管理」添加账号")
        return

    adb = app_session.ADB_DEFAULT
    print("\n正在连接 MuMu 模拟器…")
    devices = app_session.connect_mumu(adb)
    if not devices:
        print("没有连上任何模拟器")
        print("请先启动 MuMu，并在学习通 App 里登录要抓的账号，再回来执行")
        print("adb 路径：{}".format(adb))
        return
    print("在线设备：{}".format("、".join(devices)))

    targets = [d for d in devices if app_session.has_app(adb, d)]
    if not targets:
        print("这些设备里都没有装学习通")
        print("请启动装了学习通的 MuMu 实例（App 需已登录），再回来执行")
        return

    # 用已有凭证里的 cxid 把设备上的账号对上号
    cxid_map = {}
    for user in users:
        if user.get("cxid"):
            cxid_map[str(user["cxid"])] = user
        cred = app_session.load_cred(user.get("username", ""), ignore_expire=True)
        if cred and cred.get("cxid"):
            cxid_map[str(cred["cxid"])] = user

    rows, marks, saved_count = [], [], 0
    captured = {}          # uid -> 备注，本轮已抓到的账号
    round_no = 0

    while True:
        round_no += 1
        if round_no > 1:
            left = [u for u in users if str(u.get("cxid") or "") not in captured]
            if not left:
                break
            print("\n  还没抓到：{}".format("、".join(
                u.get("remark") or u.get("username", "") for u in left)))
            print("  在 App 里退出当前账号，换下一个账号登录完成后回车继续；输入 q 结束")
            answer = _safe_input("  继续？").strip().lower()
            if answer in ("q", "quit", "exit") or INPUT_EOF["hit"]:
                break

        got_this_round = False
        for serial in targets:
            print("\n[{}] 读取中…".format(serial))
            if not app_session.adb_root(adb, serial):
                print("    提权失败，继续尝试读取（可能读不到）")
            try:
                cookies = app_session.crawl_from_device(adb, serial)
            except Exception as exc:
                print("    读取失败：{}".format(exc))
                rows.append([serial, "-", "-", "失败", str(exc)[:40]])
                marks.append([None, None, None, False, False])
                continue

            ok, note = app_session.cred_health(cookies)
            if not ok:
                print("    抓到的不是可用凭证：{}".format(note))
                rows.append([serial, "-", "-", "不可用", note[:40]])
                marks.append([None, None, None, False, False])
                continue

            uid = str(app_session.cred_uid(cookies) or "")
            if uid and uid in captured:
                print("    还是上一个账号（{}），没有换账号，跳过".format(captured[uid]))
                continue

            user = cxid_map.get(uid)
            if user is None:
                user = _ask_user_for_uid(uid, users)
                if user is None:
                    rows.append([serial, uid or "-", "-", "跳过", "未指定账号"])
                    marks.append([None, None, None, False, False])
                    continue
                if uid:
                    cxid_map[uid] = user

            path = app_session.save_cred(user.get("username", ""), user.get("remark", ""),
                                         cookies, source="模拟器 {} 自动抓取".format(serial))
            saved = app_session.load_cred_json(path)
            remark = user.get("remark", "") or user.get("username", "")
            print("    已保存 {}（{}，{} 到期）".format(
                remark, uid or "cxid 未知", saved.get("expires_at", "未知")))
            rows.append([serial, remark, uid or "-", "已保存", saved.get("expires_at", "-")])
            marks.append([None, None, None, True, True])
            saved_count += 1
            got_this_round = True
            if uid:
                captured[uid] = remark

            if uid and user.get("cxid") != uid:
                for item in config.get("users", []):
                    if item.get("username") == user.get("username"):
                        item["cxid"] = uid
                        break
                user["cxid"] = uid
                save_config(config)

        if not got_this_round and round_no > 1:
            print("  这一轮没读到新账号，可能在 App 里还没切换完成")
        if len(targets) > 1 or round_no >= 10:
            # 多实例一次性抓完；单实例最多轮 10 次，避免死循环
            if len(targets) > 1:
                break

    print()
    core.table(["设备", "对应账号", "cxid", "结果", "到期时间"], rows, marks, indent=2)
    if saved_count:
        print("共更新 {} 份凭证".format(saved_count))
    else:
        print("没有更新任何凭证，按上面的失败原因处理后再试")
    clear_summary_cache()
    print_credential_status(load_config())


def refresh_credentials_online():
    """不用模拟器：拿 users.json 里的账号密码直接换凭证"""
    config = load_config()
    users = config.get("users") or []
    if not users:
        print("\n[提示] 还没有用户，请先到「更多功能 - 用户管理」添加账号")
        return

    print("\n用账号密码在线换凭证（不需要模拟器）")
    print("注意：这条路拿不到 sso_t / sso_v，平台可能判「打卡异常」。")
    print("      已有 App 凭证（含 sso_t）的账号会被覆盖，覆盖后可再用模拟器抓回来。")
    answer = _safe_input("继续？回车＝换 / q＝取消：").strip().lower()
    if answer in ("q", "quit", "exit"):
        return

    rows, marks, ok_count = [], [], 0
    for user in users:
        remark = user.get("remark") or user.get("username", "")
        cred_now = app_session.load_cred(user.get("username", ""), ignore_expire=True)
        keep_app = bool(cred_now and cred_now.get("sso_t")) and not app_session.is_expired(cred_now)
        if keep_app:
            print("\n{}：已有可用 App 凭证，跳过（不覆盖）".format(remark))
            rows.append([remark, "App 凭证", "跳过", "保持原样"])
            marks.append([None, None, None, True])
            continue

        path, info = app_session.refresh_by_password(user)
        if not path:
            print("\n{}：失败 {}".format(remark, info))
            rows.append([remark, "-", "失败", str(info)[:40]])
            marks.append([None, None, None, False])
            continue
        print("\n{}：已保存（{} 到期，{}）".format(remark, info.get("expires_at", "未知"),
                                            "无 sso_t" if not info.get("sso_t") else "含 sso_t"))
        rows.append([remark, "网页凭证", "已保存", info.get("expires_at", "-")])
        marks.append([None, None, None, True])
        ok_count += 1

    print()
    core.table(["账号", "类型", "结果", "到期时间"], rows, marks, indent=2)
    print("共更新 {} 份凭证".format(ok_count))
    # 登录换来的 cxid 回写配置
    for user in config.get("users", []):
        cred = app_session.load_cred(user.get("username", ""), ignore_expire=True)
        if cred and cred.get("cxid") and user.get("cxid") != cred["cxid"]:
            user["cxid"] = cred["cxid"]
            save_config(config)
            break
    clear_summary_cache()
    print_credential_status(load_config())


def credential_menu():
    """凭证入口：模拟器抓 / 账号密码在线换"""
    while True:
        print("\n  获取凭证")
        print("    1  从模拟器抓（能拿到 sso_t，打卡最稳）")
        print("    2  用账号密码在线换（不需要模拟器，但没有 sso_t）")
        print("    0  返回")
        choice = _safe_input("请输入序号：").strip()
        if choice in ("0", ""):
            return
        if choice == "1":
            grab_all_credentials()
        elif choice == "2":
            refresh_credentials_online()
        else:
            print("  没有这个序号")


def more_menu():
    """更多功能：定时、用户管理、凭证、周报队列"""
    while True:
        print("\n  更多功能")
        print("    1  定时自动打卡")
        print("    2  用户管理")
        print("    3  获取凭证（模拟器 / 账号密码）")
        print("    4  周报队列与平台待交")
        print("    0  返回")
        choice = _safe_input("请输入序号：").strip()
        if choice in ("0", ""):
            return
        if choice == "1":
            start_scheduler()
        elif choice == "2":
            manage_users()
            clear_summary_cache()
        elif choice == "3":
            credential_menu()
        elif choice == "4":
            weekly.show_queue()
        else:
            print("  没有这个序号")


# ---------------- 定时 ----------------

def run_scheduled_clockin():
    """定时任务：到点给该打的用户打卡，失败重试一次"""
    global TASK_RUNNING
    if TASK_RUNNING:
        return
    TASK_RUNNING = True
    try:
        config = load_config()
        today = datetime.now().date().isoformat()
        now = datetime.now().strftime("%H:%M")

        # 跨天后清掉昨天的打卡标记
        for user in config["users"]:
            if user.get("last_clockin_date") and user["last_clockin_date"] != today:
                user["last_clockin_date"] = None
        save_config(config)

        targets = sorted(
            [u for u in config["users"]
             if u.get("enabled") and u.get("last_clockin_date") != today and u.get("clock_in_time") == now],
            key=lambda u: u.get("username", ""))
        if not targets:
            log_message("当前时间 {} 没有需要打卡的用户".format(now))
            return

        log_message("=== 开始执行 {} 的打卡任务 ===".format(now))
        log_message("待打卡用户：" + "、".join(
            "{}({})".format(u.get("username", ""), u.get("remark", "")) for u in targets))

        for i, user in enumerate(targets, 1):
            name = user.get("username", "")
            log_message("正在为第 {}/{} 个用户打卡".format(i, len(targets)))
            try:
                result = clockin_mod.clockin(user, "0")
                log_message("打卡返回结果: {}".format(result))
                if not _is_settled(result):
                    log_message("等待5秒后尝试重新打卡...")
                    sleep(5)
                    result = clockin_mod.clockin(user, "0")
                    log_message("重试返回结果: {}".format(result))

                if _is_settled(result):
                    user["last_clockin_date"] = today
                    save_config(config)
                    if any(k in str(result) for k in SKIP_KEYWORDS):
                        log_message("用户 {} 今天无需打卡：{}".format(name, result))
                    else:
                        log_message("用户 {} 自动打卡成功".format(name))
                else:
                    log_message("用户 {} 打卡失败，返回信息: {}".format(name, result))
            except Exception as e:
                log_message("用户 {} 打卡出现异常: {}".format(name, e))
                traceback.print_exc()
            if i < len(targets):
                log_message("等待5秒后开始下一个用户的打卡...")
                sleep(5)

        done = len([u for u in targets if u.get("last_clockin_date") == today])
        log_message("=== {} 打卡任务完成 ===".format(now))
        log_message("总计 {} 个用户，成功 {} 个".format(len(targets), done))
        clear_summary_cache()
    finally:
        TASK_RUNNING = False


def start_scheduler():
    """按每个用户的打卡时间挂定时任务并常驻"""
    config = load_config()
    enabled = [u for u in config["users"] if u.get("enabled")]
    if not enabled:
        print("没有启用的用户！")
        return
    enabled.sort(key=lambda u: u.get("clock_in_time", ""))

    schedule.clear()
    times = sorted(set(u.get("clock_in_time", "") for u in enabled))
    log_message("=== 打卡计划 ===")
    for moment in times:
        same_time = [u for u in enabled if u.get("clock_in_time") == moment]
        log_message("时间 {}:".format(moment))
        for i, user in enumerate(same_time, 1):
            log_message("  {}. {} ({})".format(i, user.get("username", ""), user.get("remark", "")))
        schedule.every().day.at(moment).do(run_scheduled_clockin)

    log_message("日志文件位置：{}".format(os.path.abspath(LOG_FILE)))
    print("按 Ctrl+C 可以终止自动打卡")
    try:
        while True:
            schedule.run_pending()
            sleep(30)
    except KeyboardInterrupt:
        log_message("自动打卡已停止")
        schedule.clear()


# ---------------- 入口 ----------------

def main():
    while True:
        config = load_config()
        show_menu(config)
        choice = _safe_input("请输入序号：").strip()
        if INPUT_EOF["hit"]:
            break

        if choice in ("", "r", "R"):
            continue                      # 空回车只重画菜单，不触发任何操作
        if choice == "1":
            one_click()
        elif choice == "2":
            select_user(load_config())
        elif choice == "3":
            more_menu()
        elif choice in ("0", "q", "Q"):
            print("已退出")
            break
        else:
            print("  没有这个序号，输入 0 退出")


if __name__ == "__main__":
    main()
