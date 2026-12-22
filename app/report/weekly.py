"""实习周报

每个用户一份队列文件：weekly/用户名_备注.txt，篇与篇之间用单独一行的 --- 分隔，
第一行以 # 开头写标题（标题里带「第N周」以便定位批次）。

提交交给 report_browser.py：周报表单正文由超星前端加密，纯接口提交不了，
只能在本机开一个无头浏览器把表单填好再点提交。
"""
import os
import re
from datetime import datetime

from app.common import core
from app.common.core import get_json, login_session, pick_running_plan
from app.common.settings import load_config, log_message

try:
    from app.report import report_browser
    BROWSER_OK = True
except Exception:
    report_browser = None
    BROWSER_OK = False

# 本文件在 app/report/，项目根是上溯三级
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REPORT_DIR = os.path.join(BASE_DIR, "weekly")
REPORT_ARCHIVE = os.path.join(BASE_DIR, "weekly_archive")


# ---------------- 队列文件 ----------------

def _safe_filename(text):
    return re.sub(r'[\\/:*?"<>|]', "_", str(text or "")).strip()


def user_report_path(user, create=False):
    """weekly/<用户名>_<备注>.txt"""
    if create:
        os.makedirs(REPORT_DIR, exist_ok=True)
    name = _safe_filename(user.get("username", "")) or "user"
    remark = _safe_filename(user.get("remark", ""))
    if remark:
        name = "{}_{}".format(name, remark)
    return os.path.join(REPORT_DIR, name + ".txt")


def load_weekly_reports(path):
    """读一篇篇周报，返回 [{title, body, raw}]"""
    if not path or not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        text = f.read().replace("\r\n", "\n")
    blocks = re.split(r"\n[ \t]*(?:-{3,}|={3,})[ \t]*\n", "\n" + text)
    reports = []
    for block in blocks:
        block = block.strip()
        if not block:
            continue
        lines = block.split("\n")
        if lines[0].lstrip().startswith("#"):
            title = lines[0].lstrip().lstrip("#").strip()
            body = "\n".join(lines[1:]).strip()
        else:
            title, body = "", block
        if body:
            reports.append({"title": title, "body": body, "raw": block})
    return reports


def save_weekly_reports(reports, path):
    """写回队列文件（提交成功一篇就删一篇）"""
    if not path:
        return
    text = "\n\n---\n".join(r["raw"] for r in reports)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text + ("\n" if text else ""))


def archive_report(report):
    """用过的周报留一份到 weekly_archive/"""
    try:
        os.makedirs(REPORT_ARCHIVE, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = re.sub(r'[\\/:*?"<>|]', "_", report.get("title") or "周报")[:40]
        path = os.path.join(REPORT_ARCHIVE, "{}_{}.txt".format(stamp, name))
        with open(path, "w", encoding="utf-8") as f:
            f.write((report["title"] + "\n\n" if report["title"] else "") + report["body"])
        return path
    except Exception as e:
        return "归档失败：{}".format(e)


def copy_to_clipboard(text):
    """提交失败时把正文丢到剪贴板，方便手动粘贴"""
    try:
        import tkinter
        root = tkinter.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
        return True
    except Exception:
        return False


# ---------------- 提交 ----------------

def _groups_of(user):
    groups = user.get("groups") or []
    if not isinstance(groups, list):
        groups = []
    return (groups + [None, None, None])[:3]


def submit_with_session(session, plan, user, report):
    """已登录、已选好计划时直接提交，返回 (是否算已提交, 提示)"""
    week = report_browser.parse_week(report.get("title", ""))
    if not week:
        return False, "标题里没有「第N周」，无法确定提交到哪个批次"
    exp_html, rep_html = report_browser.build_fields(report["body"])
    status, msg = report_browser.submit_weekly_report(
        session, plan, week, exp_html, rep_html, sub_id=1, groups=_groups_of(user))
    return status in ("success", "duplicate", "already"), "{}｜{}".format(status, msg)


def submit_one(user, report):
    """单独提交一篇（不进队列判断）"""
    if not BROWSER_OK:
        return False, "缺少依赖 websocket-client，请先运行：venv\\Scripts\\pip install websocket-client"
    session, resp = login_session(user)
    if not resp.get("result"):
        return False, "登录失败：{}".format(resp.get("errorMsg") or "账号或密码错误")
    plan = pick_running_plan(session)
    if not plan:
        return False, "没有可用的实习计划"
    return submit_with_session(session, plan, user, report)


def find_pending_week(session, plan, max_week=15):
    """该用户当前「应交、批次已开放、还没提交」的周次；没有则 None"""
    plan_id = plan.get("planId") or plan.get("id")
    due = None
    detail = get_json(session, "{}?planId={}&planUserId={}".format(
        core.PLAN_DETAIL_URL, plan_id, plan.get("id"))) or {}
    detail = detail.get("data") or {}
    if detail.get("weekReportShouldSubmitByToday"):
        due = int(detail["weekReportShouldSubmitByToday"])

    weeks = [w for w in (due, due - 1, due + 1) if due and w >= 1] if due else []
    if not weeks:
        weeks = list(range(max_week, 0, -1))
    for week in weeks:
        info = report_browser.fetch_apply_info(session, plan_id, week)
        if not info or info.get("_error"):
            continue
        if info.get("url") and info.get("pre") != 1:
            return week
    return None


def show_queue():
    """周报队列：只看不动——每个账号的周报队列 + 平台待交周次"""
    config = load_config()
    users = config.get("users") or []
    if not users:
        print("\n[提示] 还没有配置用户，请先到「更多功能 - 用户管理」添加")
        return

    print("\n周报目录：{}".format(os.path.abspath(REPORT_DIR)))
    for user in users:
        name = "{}（{}）".format(user.get("username", ""), user.get("remark", ""))
        enabled = bool(user.get("enabled"))
        print("\n· {}{}".format(name, "" if enabled else "  ← 已禁用，不参与自动提交"))

        path = user_report_path(user)
        reports = load_weekly_reports(path)
        print("  文件：{}".format(path if os.path.exists(path) else path + "（尚未创建）"))
        if reports:
            print("  队列 {} 篇：".format(len(reports)))
            for i, r in enumerate(reports, 1):
                title = r.get("title") or "（无标题，建议写成「# 实习周报（第N周 …）」）"
                print("    {}. {}".format(i, title))
        else:
            print("  队列为空")

        if not enabled:
            continue
        try:
            session, resp = login_session(user)
            if not resp.get("result"):
                print("  平台待交：登录失败（{}）".format(resp.get("errorMsg") or "账号或密码错误"))
                continue
            plan = pick_running_plan(session)
            if not plan:
                print("  平台待交：没有进行中的实习计划")
                continue
            week = find_pending_week(session, plan) if BROWSER_OK else None
            if not week:
                print("  平台待交：暂无（已交齐或批次未开放）")
                continue
            has = any(report_browser.parse_week(r.get("title", "")) == week for r in reports)
            print("  平台待交：第{}周 → {}".format(
                week, "队列里有对应稿子，可执行一键提交" if has else "队列里没有对应稿子，先补一篇"))
        except Exception as e:
            print("  平台待交：查询异常（{}）".format(e))
    print()


def auto_submit_weekly(only=None):
    """按用户各取各的周报，先查平台待交周次，再提交同周次那篇

    only 传账号时只处理这个用户；不传则处理全部启用用户。
    """
    config = load_config()
    users = [u for u in config.get("users", []) if u.get("enabled")]
    if only is not None:
        users = [u for u in users if str(u.get("username")) == str(only)]
    if not users:
        print("\n[提示] 没有启用的用户，请先到「7.用户管理」启用")
        return
    if not BROWSER_OK:
        print("\n[提示] 缺少依赖 websocket-client，请先运行：venv\\Scripts\\pip install websocket-client")
        return

    os.makedirs(REPORT_DIR, exist_ok=True)
    print("\n周报目录：{}".format(os.path.abspath(REPORT_DIR)))
    print("每个用户一份 txt（文件名＝用户名_备注.txt），每篇之间用单独一行的 --- 分隔")
    used_total = 0

    for idx, user in enumerate(users, 1):
        uname = user.get("username", "")
        path = user_report_path(user, create=True)
        print("\n[{}/{}] 用户 {}（{}）".format(idx, len(users), uname, user.get("remark", "")))
        print("    周报文件：{}".format(path))

        if not os.path.exists(path):
            open(path, "w", encoding="utf-8").close()
            print("    已创建空文件，先往里放周报再跑")
            continue

        session, resp = login_session(user)
        if not resp.get("result"):
            print("    登录失败：{}".format(resp.get("errorMsg") or "账号或密码错误"))
            continue
        plan = pick_running_plan(session)
        if not plan:
            print("    没有可用的实习计划，跳过")
            continue

        week = find_pending_week(session, plan)
        if not week:
            print("    当前没有待交的周报（已交齐或批次未开放），跳过")
            continue
        print("    平台待交：第{}周".format(week))

        reports = load_weekly_reports(path)
        if not reports:
            print("    文件里没有周报，请补一篇标题含「第{}周」的稿子".format(week))
            continue

        pos = next((i for i, r in enumerate(reports)
                    if report_browser.parse_week(r.get("title", "")) == week), None)
        if pos is None:
            have = "、".join((r.get("title") or "（无标题）") for r in reports)
            print("    文件里没有第{}周的稿（现有：{}），本次跳过".format(week, have))
            print("    可加一篇标题形如「# 实习周报（第{}周 日期区间）」的周报".format(week))
            continue

        report = reports[pos]
        print("    选用：{}（{} 字）".format(report.get("title") or "（无标题）", len(report["body"])))
        ok, msg = submit_with_session(session, plan, user, report)
        print("    结果：{}".format(msg))
        log_message("用户 {} 自动提交周报：{}（{}）".format(uname, msg, report.get("title")))

        if ok:
            print("    已归档：{}".format(archive_report(report)))
        else:
            copied = copy_to_clipboard(report["body"])
            print("    自动提交没成功，正文已{}".format(
                "复制到剪贴板，可手动粘贴到学习通" if copied else "无法复制，请手动处理"))
            print("    本篇保留在 {}，下次可重试".format(path))
            try:
                choice = input("    如果你已在别处手动提交，输入 y 回车＝从文件移除；其他＝保留：").strip().lower()
            except EOFError:
                choice = ""
            if choice != "y":
                continue
            archive_report(report)
            print("    已按手动提交处理，从文件移除")

        reports.pop(pos)
        save_weekly_reports(reports, path)
        used_total += 1
        print("    该用户文件剩 {} 篇".format(len(reports)))

    print("\n本次共消耗 {} 篇周报".format(used_total))
    log_message("周报队列：本次共消耗 {} 篇（按用户分文件）".format(used_total))
