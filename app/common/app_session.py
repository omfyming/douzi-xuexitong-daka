"""App 会话凭证

学习通实习打卡只认 App 会话：网页登录拿到的 cookie 里没有 sso_puid /
sso_role / sso_schoolinfo / sso_t / sso_v，提交打卡会被判「打卡异常」。
这五件套由 App 登录时下发，一次登录 7 天有效，期间静态不变（发请求不会刷新）。

用法：
    凭证放在  credentials/<账号>_<备注>.json
    脚本用    app_session.load_cred(username) → app_session.build_session(cred)

凭证过期后，在手机上重新登录一次学习通，再执行：
    python app_session.py refresh <adb路径> <设备> <账号> <备注>
即可从模拟器里把新的 cookie 抓出来覆盖旧文件。
"""
import json
import os
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# 本文件在 app/common/，项目根是上溯三级
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CRED_DIR = os.path.join(BASE_DIR, "credentials")

# 抓凭证用的 adb，默认取 MuMu 自带的；换了模拟器在这里改或命令行传入
ADB_DEFAULT = r"H:\MuMuPlayer\nx_main\adb.exe"
MUMU_CLI = r"H:\MuMuPlayer\nx_main\mumu-cli.exe"

# App 版 UA：与签到页、提交接口要求的设备串一致
APP_UA = ("Mozilla/5.0 (Linux; Android 15; SM-N9006 Build/V417IR; wv) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Version/4.0 Chrome/110.0.5481.154 Mobile Safari/537.36 "
          "(schild:adf0b9e0ee6bd58efc9c057d8d0364fa) (device:SM-N9006) Language/zh_CN_#Hans "
          "com.chaoxing.mobile/ChaoXingStudy_3_7.0.4_android_phone_10995_342 (@Kalimdor)_"
          "78990766cfa444218a6ae0374afde271")

CRED_HEADERS = {
    "User-Agent": APP_UA,
    "X-Requested-With": "com.chaoxing.mobile",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 只取这两个域：.chaoxing.com 带 sso_* / p_auth_token，sx.chaoxing.com 带会话 JSESSIONID
COOKIE_DOMAINS = (".chaoxing.com", "sx.chaoxing.com")
TOKEN_COOKIE = "p_auth_token"


# ---------------- 读写凭证 ----------------

def cred_files():
    if not os.path.isdir(CRED_DIR):
        return []
    return [os.path.join(CRED_DIR, n) for n in sorted(os.listdir(CRED_DIR)) if n.endswith(".json")]


def cred_path(username, remark=""):
    name = "{}_{}".format(username, remark) if remark else str(username)
    return os.path.join(CRED_DIR, name + ".json")


def load_cred_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_cred(username, ignore_expire=False):
    """按账号取凭证；不存在或已过期返回 None"""
    for path in cred_files():
        try:
            cred = load_cred_json(path)
        except Exception:
            continue
        if str(cred.get("username")) != str(username):
            continue
        if not ignore_expire and is_expired(cred):
            return None
        return cred
    return None


def is_expired(cred, margin=0):
    text = cred.get("expires_at")
    if not text:
        return False
    try:
        end = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return False
    return time.time() + margin > end


def save_cred(username, remark, cookies, plan_id="", source=""):
    """把 cookie 列表落盘，返回写入路径"""
    os.makedirs(CRED_DIR, exist_ok=True)
    kv = {c["name"]: c["value"] for c in cookies}
    login_at, expire_at, uid = _token_window(kv.get(TOKEN_COOKIE, ""))
    cred = {
        "username": str(username),
        "remark": remark,
        "cxid": uid,
        "plan_id": str(plan_id),
        "captured_at": fmt_time(login_at),
        "expires_at": fmt_time(expire_at),
        "sso_t": kv.get("sso_t"),
        "sso_v": kv.get("sso_v"),
        "cred_type": "app" if kv.get("sso_t") else "web",
        "has_sso_t": bool(kv.get("sso_t")),
        "source": source,
        "cookies": cookies,
    }
    path = cred_path(username, remark)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cred, f, ensure_ascii=False, indent=2)
    return path


def _token_window(token):
    """从 p_auth_token(JWT) 里读出登录时间、到期时间、uid"""
    import base64
    try:
        body = token.split(".")[1]
        body += "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(body))
        return int(data["loginTime"]) / 1000.0, int(data["exp"]), str(data.get("uid", ""))
    except Exception:
        return time.time(), time.time() + 7 * 86400, ""


def fmt_time(seconds):
    return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M:%S")


# ---------------- 会话 ----------------

def apply_retry(session):
    """给会话挂上「连不上就重试」的适配器

    只重试连接层错误（DNS 一时解析不出、连接被重置），这类失败说明请求根本没到
    服务器，重发是安全的；不重试读超时（read=0）、也不重试状态码，避免 POST
    打卡被重复提交。
    """
    retry = Retry(total=2, connect=2, read=0, status=0,
                  backoff_factor=1.0, allowed_methods=None)
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def build_session(cred):
    """按凭证构造 requests 会话（带 App UA 与全部 cookie）"""
    session = apply_retry(requests.session())
    session.headers.update(CRED_HEADERS)
    for item in cred.get("cookies") or []:
        session.cookies.set(item["name"], item["value"],
                            domain=item.get("domain", ".chaoxing.com"),
                            path=item.get("path") or "/")
    return session


def session_for(username):
    """账号 → (session, cred)；没有可用凭证返回 (None, None)"""
    cred = load_cred(username)
    if not cred:
        return None, None
    return build_session(cred), cred


# ---------------- 不用模拟器：账号密码直接换会话 ----------------

LOGIN_API = "https://passport2.chaoxing.com/api/login"
SSO_PRIME_URL = "https://sso.chaoxing.com/apis/login/userLogin4Uname.do"


def login_by_password(username, password, schoolid=""):
    """用账号密码向 App 登录接口换会话，不需要模拟器

    返回 (cookies, info)；失败返回 (None, 原因)。

    拿到的是 p_auth_token + sso_puid/sso_role/sso_schoolinfo，
    但拿不到 sso_t / sso_v —— 这两个只有 App 原生登录会下发。
    """
    s = apply_retry(requests.session())
    s.headers.update(CRED_HEADERS)
    try:
        r = s.get(LOGIN_API,
                  params={"name": username, "pwd": password,
                          "schoolid": schoolid or "", "verify": "0"},
                  timeout=25, allow_redirects=False)
        data = r.json()
    except Exception as exc:
        return None, "登录请求失败：{}".format(exc)

    if not data.get("result"):
        return None, data.get("errorMsg") or "账号或密码错误"

    # 补 sso_puid / sso_role / sso_schoolinfo，实习系统读这几个判断身份
    try:
        s.get(SSO_PRIME_URL, timeout=20)
    except Exception:
        pass

    cookies = [{"name": c.name, "value": c.value,
                "domain": c.domain or ".chaoxing.com",
                "path": c.path or "/"} for c in s.cookies]
    return cookies, data


def refresh_by_password(user):
    """按 users.json 里的账号密码在线换一份凭证并落盘，返回 (path, cred) 或 (None, 原因)"""
    cookies, info = login_by_password(user.get("username", ""), user.get("password", ""),
                                      user.get("schoolid", ""))
    if not cookies:
        return None, info
    ok, note = cred_health(cookies)
    if not ok:
        return None, note
    path = save_cred(user.get("username", ""), user.get("remark", ""), cookies,
                     source="在线登录（无模拟器）")
    return path, load_cred_json(path)


# ---------------- 从模拟器抓凭证 ----------------

def list_devices(adb=ADB_DEFAULT):
    """列出 adb 当前在线的设备"""
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return []
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def adb_shell(adb, serial, cmd, timeout=60):
    """执行 adb shell，返回 (stdout, stderr, 返回码)"""
    try:
        out = subprocess.run([adb, "-s", serial, "shell", cmd],
                             capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace")
        return out.stdout or "", out.stderr or "", out.returncode
    except Exception as exc:
        return "", str(exc), -1


def wait_shell(adb, serial, timeout=12):
    """root 之后 adbd 会重启，等它回来再继续"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        out, _, _ = adb_shell(adb, serial, "echo ok", timeout=15)
        if "ok" in out:
            return True
        time.sleep(1.0)
    return False


def adb_root(adb, serial):
    """给设备 root（读 App 私有目录需要）。已经是 root 就不再重启 adbd。"""
    out, _, _ = adb_shell(adb, serial, "id")
    if "uid=0" in out:
        return True
    try:
        res = subprocess.run([adb, "-s", serial, "root"],
                             capture_output=True, text=True, timeout=30,
                             encoding="utf-8", errors="replace")
        text = ((res.stdout or "") + (res.stderr or "")).lower()
        if "cannot run as root" in text or "adbd cannot" in text:
            return False
    except Exception:
        return False
    if not wait_shell(adb, serial):
        return False
    out, _, _ = adb_shell(adb, serial, "id")
    return "uid=0" in out


def cred_uid(cookies):
    """从 cookie 里读出该账号的 cxid（p_auth_token 的 uid）"""
    kv = {c["name"]: c["value"] for c in cookies}
    return _token_window(kv.get(TOKEN_COOKIE, ""))[2]


def cred_health(cookies):
    """判断这份 cookie 是不是可用的 App 会话，返回 (可用, 原因)"""
    kv = {c["name"]: c["value"] for c in cookies}
    if not kv.get(TOKEN_COOKIE):
        return False, "缺少 p_auth_token，这不是有效登录态（账号密码错误或接口改版）"
    if not kv.get("sso_t"):
        return True, "可用（在线登录，没有 sso_t，平台可能判打卡异常）"
    if not kv.get("sso_puid"):
        return True, "可用（缺 sso_puid，通常不影响打卡）"
    return True, "可用"


def connect_mumu(adb=ADB_DEFAULT):
    """把 MuMu 各实例的 adb 端口连上

    不依赖 mumu-cli 的 is_android_started（启动过程中它经常还是 false），
    只要实例存在就尝试 connect，连上后以 adb devices 的 state=device 为准。
    返回可用设备序列号列表。
    """
    ports = set()
    for idx in range(8):
        try:
            out = subprocess.run([MUMU_CLI, "info", "-v", str(idx)],
                                 capture_output=True, text=True, timeout=15,
                                 encoding="utf-8", errors="replace").stdout
            data = json.loads(out)
        except Exception:
            continue
        port = data.get("adb_port")
        if port and int(port) > 0:
            ports.add(int(port))

    for port in sorted(ports):
        try:
            subprocess.run([adb, "connect", "127.0.0.1:{}".format(port)],
                           capture_output=True, text=True, timeout=20,
                           encoding="utf-8", errors="replace")
        except Exception:
            pass
    return list_devices(adb)


def has_app(adb, serial, keyword="chaoxing"):
    """设备上是否装了学习通（用关键词匹配，分身包名也能认出来）"""
    out, _, _ = adb_shell(adb, serial, "pm list packages | grep -i {}".format(keyword), timeout=40)
    return keyword in out.lower()


def _cookie_db_paths(adb, serial, package):
    """列出 App 里可能存放 WebView cookie 的路径，按 Chromium 版本差异都试一遍"""
    base = "/data/data/{}/app_webview".format(package)
    candidates = [
        "{}/Default/Cookies".format(base),
        "{}/Default/Network/Cookies".format(base),
        "{}/Profile 1/Cookies".format(base),
        "{}/Profile 1/Network/Cookies".format(base),
    ]
    out, _, _ = adb_shell(adb, serial, "ls {}".format(base), timeout=30)
    names = [line.strip().rstrip("/") for line in out.splitlines() if line.strip()]
    for name in names:
        if name.lower() == "default" or name.lower().startswith("profile"):
            candidates.append("{}/{}/Cookies".format(base, name))
            candidates.append("{}/{}/Network/Cookies".format(base, name))
    seen, result = set(), []
    for path in candidates:
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def crawl_from_device(adb, serial, package="com.chaoxing.mobile"):
    """读模拟器里 App 的 WebView cookie 库，返回 cookie 列表（需 adb root）"""
    remote = None
    for path in _cookie_db_paths(adb, serial, package):
        out, err, _ = adb_shell(adb, serial, "ls -l '{}'".format(path), timeout=30)
        if "No such file" not in (out + err) and "Permissions" not in (out + err) and path in out:
            remote = path
            break
    if not remote:
        raise RuntimeError("找不到 App 的 cookie 库：App 没登录过，或设备没有 root")

    tmp = tempfile.mktemp(suffix=".db")
    dst = "/sdcard/_cred_tmp.db"
    out, err, _ = adb_shell(adb, serial, "cp '{}' {}".format(remote, dst), timeout=60)
    if "No such file" in (out + err) or "Permission denied" in (out + err) or "cannot" in (out + err).lower():
        raise RuntimeError("复制 cookie 库失败：{}".format((out + err).strip()[:160]))

    pull = subprocess.run([adb, "-s", serial, "pull", dst, tmp],
                          capture_output=True, text=True, timeout=120,
                          encoding="utf-8", errors="replace")
    adb_shell(adb, serial, "rm -f {}".format(dst), timeout=20)
    if pull.returncode != 0 or not os.path.exists(tmp):
        raise RuntimeError("拉取 cookie 库失败：{}".format((pull.stderr or "").strip()[:160]))

    conn = sqlite3.connect(tmp)
    try:
        marks = ",".join("?" * len(COOKIE_DOMAINS))
        rows = conn.execute(
            "select host_key,name,value,path from cookies where host_key in ({})".format(marks),
            COOKIE_DOMAINS).fetchall()
    finally:
        conn.close()
        try:
            os.remove(tmp)
        except OSError:
            pass
    return [{"domain": h, "name": n, "value": v, "path": p or "/"} for h, n, v, p in rows]


# ---------------- 命令行 ----------------

def print_status():
    from app.common import core

    files = cred_files()
    if not files:
        print("credentials 目录里还没有凭证文件，请先在菜单「更多功能 - 抓取 App 凭证」里抓一份")
        return

    rows, marks = [], []
    for path in files:
        try:
            cred = load_cred_json(path)
        except Exception as exc:
            rows.append([os.path.basename(path), "-", "-", "-", "-", "读取失败：{}".format(exc)])
            marks.append([None, None, None, None, None, False])
            continue

        left, ok = "-", True
        end = cred.get("expires_at")
        if end:
            try:
                hours = (datetime.strptime(end, "%Y-%m-%d %H:%M:%S").timestamp() - time.time()) / 3600
                left = "剩余 {:.1f} 小时".format(hours) if hours > 0 else "已过期，需重新登录"
                ok = hours > 0
            except ValueError:
                pass
        rows.append([cred.get("username", ""), cred.get("remark", ""), cred.get("cxid", ""),
                     cred.get("captured_at", ""), end or "", left])
        marks.append([None, None, None, None, None, ok])

    core.table(["账号", "备注", "cxid", "登录时间", "到期时间", "状态"], rows, marks, indent=0)


def main(argv):
    if len(argv) >= 2 and argv[1] == "status":
        print_status()
        return 0
    if len(argv) >= 6 and argv[1] == "refresh":
        adb, serial, username, remark = argv[2], argv[3], argv[4], argv[5]
        cookies = crawl_from_device(adb, serial)
        if not cookies:
            print("没抓到 cookie，确认 App 已登录且 adb root 可用")
            return 1
        path = save_cred(username, remark, cookies,
                         source="模拟器 {} 抓取".format(serial))
        print("已写入 {}".format(path))
        print_status()
        return 0
    print(__doc__)
    print("命令：")
    print("  python app_session.py status")
    print("  python app_session.py refresh <adb> <设备> <账号> <备注>")
    return 0


if __name__ == "__main__":
    import sys
    # 单独运行时，把项目根加进搜索路径，才能 import app.common.core
    _root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if _root not in sys.path:
        sys.path.insert(0, _root)
    sys.exit(main(sys.argv))
