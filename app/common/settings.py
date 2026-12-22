"""配置与日志

users.json 的读写、用户的增删改、运行日志 clockin.log。
"""
import json
import os
from datetime import datetime

# 本文件在 app/common/，项目根是上溯三级
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG_FILE = os.path.join(BASE_DIR, "users.json")
LOG_FILE = os.path.join(BASE_DIR, "clockin.log")

# 新增用户时的字段模板
USER_TEMPLATE = {
    "username": "",
    "password": "",
    "schoolid": "",
    "address": "",
    "location": "",
    "clock_in_time": "09:00",
    "remark": "",
    "enabled": True,
    "last_clockin_date": None,
    "clockin_version": "new",
    "pictureAry": [],
    "groups": [],
}


def load_config():
    """读取 users.json；不存在则创建空配置，损坏则备份后重建"""
    if not os.path.exists(CONFIG_FILE):
        config = {"users": []}
        save_config(config)
        print("\n[提示] 已创建配置文件 users.json")
        print("[提示] 请先到「3 更多功能 → 2 用户管理」添加账号")
        return config

    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
        config.setdefault("users", [])
        for user in config["users"]:
            user.setdefault("clockin_version", "new")
            user.setdefault("last_clockin_date", None)
            user.setdefault("enabled", False)
            user.setdefault("schoolid", "")
            user.setdefault("remark", "")
        return config
    except Exception as e:
        print("\n[错误] 配置文件读取失败：{}".format(e))
        backup = "{}.bak".format(CONFIG_FILE)
        os.replace(CONFIG_FILE, backup)
        print("[提示] 已备份为 {}".format(backup))
        return load_config()


def save_config(config):
    """写回 users.json"""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=4)
    except Exception as e:
        print("\n[错误] 配置文件保存失败：{}".format(e))


def _write_log(entry):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(entry)
    except Exception:
        pass


def log_message(message):
    """同时输出到屏幕和 clockin.log"""
    entry = "[{}] {}\n".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message)
    print(entry.strip())
    _write_log(entry)


def log_only(message):
    """只写 clockin.log，不回显（表格这类已经打印过的内容用它）"""
    entry = "[{}] {}\n".format(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message)
    _write_log(entry)


def _ask(prompt, default=""):
    """带默认值的输入，直接回车＝保持原值"""
    text = input("{}（{}）：".format(prompt, default) if default else "{}：".format(prompt))
    return text.strip() or default


def read_location(user):
    """用该账号的 App 凭证，从学习通签到页读回考勤点经纬度

    返回 (坐标 或 None, 说明)。坐标已统一成 6 位小数。
    """
    from app.clockin import clockin
    from app.common import core

    session, resp = core.login_session(user)
    if not resp.get("result"):
        return None, "登录失败：{}".format(resp.get("msg") or "凭证不可用")

    plan = core.pick_running_plan(session)
    if not plan:
        return None, "没有进行中的实习计划"

    params = clockin._signin_page_params(session, plan["planId"])
    if not params or not params.get("point"):
        return None, "读不到签到页的考勤点坐标"

    return (clockin._fmt_point(params["point"]),
            "{}（{}）".format(params.get("address") or "考勤点", plan.get("planName", "")).strip())


def _norm_location(text):
    """把 "经度,纬度" 规整成 6 位小数；格式不对返回 None"""
    try:
        lon, lat = [float(x) for x in str(text).replace("，", ",").split(",")]
    except Exception:
        return None
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        return None
    return "{:.6f},{:.6f}".format(lon, lat)


def _input(prompt=""):
    """安全输入：没有输入源时返回空串，不让程序崩掉"""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        return ""


def set_location_menu(config):
    """设置经纬度：默认直接读签到页下发的坐标，也可手动输入"""
    from app.common import core

    users = config.get("users") or []
    if not users:
        print("暂无用户，先添加账号")
        return

    print("\n要设置经纬度的账号（输入序号，输入 0 为全部）：")
    for i, user in enumerate(users, 1):
        print("  {}. {} {}   当前 {}".format(i, user.get("username", ""),
                                          user.get("remark", ""),
                                          user.get("location") or "未设置"))
    raw = _input("序号：").strip()
    if raw in ("", "0"):
        targets = list(enumerate(users, 1))
    else:
        try:
            idx = int(raw)
        except ValueError:
            print("请输入数字")
            return
        if not 1 <= idx <= len(users):
            print("无效的序号")
            return
        targets = [(idx, users[idx - 1])]

    for no, user in targets:
        print("\n[{}. {} {}]".format(no, user.get("username", ""), user.get("remark", "")))
        print("    当前经纬度：{}".format(user.get("location") or "未设置"))
        print("    正在读取打卡所需经纬度…")
        loc, note = read_location(user)
        if not loc:
            print("    读取失败：{}".format(note))
            print("    请先到「抓取 App 凭证」刷新该账号，或手动输入")
        else:
            print("    考勤点经纬度：{}".format(loc))
            print("    考勤点地址：{}".format(note))

        hint = "直接回车＝用读取到的 {}".format(loc) if loc else "手动输入 经度,纬度"
        text = _input("    经纬度（{}，输入 - 跳过）：".format(hint)).strip()

        if text == "-":
            print("    已跳过")
            continue
        if not text:
            if not loc:
                print("    没有可用的经纬度，已跳过")
                continue
            new_loc = loc
        else:
            new_loc = _norm_location(text)
            if not new_loc:
                print("    格式不对，应为 经度,纬度，例如 150.123456,10.654321，已跳过")
                continue

        for item in config.get("users", []):
            if item.get("username") == user.get("username"):
                item["location"] = new_loc
                break
        user["location"] = new_loc
        save_config(config)
        print("    已保存：{}".format(new_loc))


def manage_users():
    """用户管理：增、删、改、启停"""
    from app.common import core

    config = load_config()
    while True:
        print("\n=== 用户管理 ===")
        if not config["users"]:
            print("（暂无用户，先选 1 添加）")
        else:
            rows = [[str(i), user.get("username", ""), user.get("clock_in_time", ""),
                     "启用" if user.get("enabled") else "禁用",
                     user.get("location") or "未设置", user.get("remark", "")]
                    for i, user in enumerate(config["users"], 1)]
            core.table(["序号", "账号", "打卡时间", "状态", "经纬度", "备注"], rows)
        print("\n  1 添加   2 修改   3 删除   4 启用/禁用   5 设置经纬度   0 返回")
        choice = input("请选择操作：").strip()

        if choice == "1":
            user = dict(USER_TEMPLATE)
            user["username"] = _ask("用户名（手机号或学号）")
            user["password"] = _ask("密码")
            user["schoolid"] = _ask("学校ID（用手机号登录可留空）")
            user["address"] = _ask("打卡地址")
            user["location"] = _ask("经纬度（直接回车＝稍后自动读取）", "") \
                or user["location"]
            user["clock_in_time"] = _ask("打卡时间", "09:00")
            user["remark"] = _ask("备注")
            config["users"].append(user)
            save_config(config)
            print("已添加用户 {}".format(user["username"] or "（未命名）"))
            if not user["location"]:
                print("提示：经纬度留空，可到「5 设置经纬度」自动读取打卡所需坐标")

        elif choice in ("2", "3", "4"):
            if not config["users"]:
                print("暂无用户可操作")
                continue
            try:
                idx = int(input("请输入用户序号：")) - 1
            except ValueError:
                print("请输入数字")
                continue
            if not 0 <= idx < len(config["users"]):
                print("无效的用户序号")
                continue
            user = config["users"][idx]

            if choice == "2":
                print("\n修改 {}（回车保持不变）".format(user.get("username", "")))
                user["username"] = _ask("用户名", user.get("username", ""))
                user["password"] = _ask("密码", user.get("password", ""))
                user["schoolid"] = _ask("学校ID", user.get("schoolid", ""))
                user["address"] = _ask("打卡地址", user.get("address", ""))
                user["location"] = _ask("经纬度", user.get("location", ""))
                user["clock_in_time"] = _ask("打卡时间", user.get("clock_in_time", "09:00"))
                user["remark"] = _ask("备注", user.get("remark", ""))
                save_config(config)
                print("已保存")
            elif choice == "3":
                del config["users"][idx]
                save_config(config)
                print("已删除")
            else:
                user["enabled"] = not user.get("enabled")
                save_config(config)
                print("已{}".format("启用" if user["enabled"] else "禁用"))

        elif choice == "5":
            set_location_menu(config)
        elif choice == "0" or choice == "":
            return
