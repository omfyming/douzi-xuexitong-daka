# -*- coding: utf-8 -*-
"""
学习通实习周报——真实提交模块

超星实习的周报最终是走「超星表单（审批应用）」，表单数据的正文部分由前端加密
（formIdValueData）后再提交，纯 HTTP 无法复现。因此这里用本机浏览器 + CDP
驱动真实页面完成提交：
  1. 用 requests 登录拿到 cookie；
  2. 起一个无头 Edge/Chrome，把 cookie 注入 .chaoxing.com；
  3. 打开带 precast 参数的周报表单（计划/学生/教师/批次/篇次自动填好）；
  4. 用 UEditor 的 API 写入两段正文；
  5. 点提交，从页面提示判断结果。
"""
import json
import os
import random
import re
import subprocess
import time
import urllib.parse

import requests
import websocket

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

DEFAULT_PORT = 9337

SECTIONS = ["本周主要工作", "学习收获", "问题与改进", "下周工作计划"]


# ---------------- 文本处理 ----------------

def parse_week(title):
    """从标题里取周次，如「第10周」→ 10"""
    m = re.search(r"第\s*(\d+)\s*周", title or "")
    return int(m.group(1)) if m else None


def split_sections(body):
    """把正文按四个小标题切成字典"""
    out = {}
    cur = None
    buf = []
    for line in (body or "").replace("\r\n", "\n").split("\n"):
        s = line.strip()
        key = s.rstrip("：:")
        if key in SECTIONS:
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur = key
            buf = []
        else:
            if cur is None:
                continue
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def to_html(text):
    """纯文本 → 简单 HTML 段落"""
    text = (text or "").strip()
    if not text:
        return ""
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not parts:
        parts = [text]
    return "".join(
        "<p>{}</p>".format(p.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br>"))
        for p in parts
    )


def build_fields(body):
    """把一篇周报拆成表单要求的两个富文本框"""
    sec = split_sections(body)
    if not sec:
        # 没有小标题时，整篇放主要工作，收获留一句占位说明
        return to_html(body), "<p>见主要工作一栏。</p>"
    exp = "\n\n".join(x for x in [sec.get("学习收获"), sec.get("下周工作计划")] if x)
    rep = "\n\n".join(x for x in [sec.get("本周主要工作"), sec.get("问题与改进")] if x)
    exp_html = ""
    if sec.get("学习收获"):
        exp_html += "<p>学习收获</p>" + to_html(sec["学习收获"])
    if sec.get("下周工作计划"):
        exp_html += "<p>下周工作计划</p>" + to_html(sec["下周工作计划"])
    rep_html = ""
    if sec.get("本周主要工作"):
        rep_html += "<p>本周主要工作</p>" + to_html(sec["本周主要工作"])
    if sec.get("问题与改进"):
        rep_html += "<p>问题与改进</p>" + to_html(sec["问题与改进"])
    return exp_html or to_html(exp), rep_html or to_html(rep)


# ---------------- 实习模块接口 ----------------

def fetch_apply_info(session, plan_id, week, sub_id=1):
    """取该周次的表单纯数据；url 为空表示该批次还没开放，pre=1 表示已提交"""
    url = ("https://sx.chaoxing.com/internship/stu/stunews/get-form-apply-url"
           "?type=0&pcid={}&newspaperSubId={}&newspaperid={}".format(plan_id, sub_id, week))
    try:
        j = session.get(url, headers=HEADERS, timeout=20).json()
    except Exception as e:
        return {"_error": str(e)}
    return j.get("data") or {}


def build_form_url(plan, apply_info, week, sub_id=1, groups=None):
    """用接口数据拼出已经预填好大部分字段的表单地址"""
    base = apply_info.get("url") or ""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(base).query)
    form_id = (q.get("id") or [""])[0]
    aprv_app_id = (q.get("aprvAppId") or [""])[0]
    page_enc = (q.get("pageEnc") or [""])[0]
    fid_enc = (q.get("fidEnc") or [""])[0]
    if not (form_id and aprv_app_id and page_enc and fid_enc):
        return None, "表单地址解析失败"

    teachers = []
    for t in (apply_info.get("planUserTeachers") or []):
        puid = t.get("uid")
        if puid:
            teachers.append({"puid": puid, "uname": t.get("realName") or t.get("userName") or ""})
    if not teachers and plan.get("teacherNames"):
        pass

    precast = {"data": [
        {"alias": "planName", "val": [plan.get("planName") or ""], "compt": "editinput"},
        {"alias": "pcid", "val": [str(plan.get("planId"))], "compt": "editinput"},
        {"alias": "group1", "val": [(groups or [None, None, None])[0] or plan.get("group1Name") or ""],
         "compt": "editinput"},
        {"alias": "group2", "val": [(groups or [None, None, None])[1] or plan.get("group2Name") or ""],
         "compt": "editinput"},
        {"alias": "group3", "val": [(groups or [None, None, None])[2] or plan.get("group3Name") or ""],
         "compt": "editinput"},
        {"alias": "userName", "val": [plan.get("userName") or ""], "compt": "editinput"},
        {"alias": "newspaperid", "val": [str(week)], "compt": "editinput"},
        {"alias": "newspaperSubId", "val": [str(sub_id)], "compt": "editinput"},
    ]}
    if teachers:
        precast["data"].append({"alias": "teacher", "val": teachers, "compt": "contact"})
        precast["data"].append({"alias": "teacher_1", "val": teachers, "compt": "contact"})

    uuid = "".join(random.choice("0123456789abcdef") for _ in range(32))
    url = ("https://office.chaoxing.com/apps/forms/web/apply.html?formType=1"
           "&pageEnc={}&aprvAppId={}&id={}&fidEnc={}&uuid={}&precast={}").format(
        page_enc, aprv_app_id, form_id, fid_enc, uuid,
        urllib.parse.quote(json.dumps(precast, ensure_ascii=False, separators=(",", ":"))))
    return url, None


# ---------------- 浏览器驱动 ----------------

class Browser:
    """极简 CDP 客户端：只做导航、执行 JS、注入 cookie"""

    def __init__(self, port=DEFAULT_PORT, profile_dir=None, show=False):
        self.port = port
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.profile_dir = profile_dir or os.path.join(root, ".browser_profile")
        self.show = show
        self.proc = None
        self.ws = None
        self._mid = 0

    def _exe(self):
        for p in BROWSER_CANDIDATES:
            if os.path.exists(p):
                return p
        return None

    def start(self):
        exe = self._exe()
        if not exe:
            raise RuntimeError("没有找到 Edge 或 Chrome")
        args = [exe, "--remote-debugging-port={}".format(self.port),
                "--user-data-dir={}".format(self.profile_dir),
                "--no-first-run", "--no-default-browser-check",
                "--disable-gpu", "--disable-extensions"]
        if not self.show:
            args.insert(1, "--headless=new")
        args.append("about:blank")
        self.proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        for _ in range(60):
            try:
                requests.get("http://127.0.0.1:{}/json/version".format(self.port), timeout=1)
                break
            except Exception:
                time.sleep(0.5)
        else:
            raise RuntimeError("浏览器启动超时")

        tab = None
        for method in ("put", "post"):
            try:
                r = getattr(requests, method)(
                    "http://127.0.0.1:{}/json/new?about:blank".format(self.port), timeout=5)
                tab = r.json()
                break
            except Exception:
                continue
        if not tab:
            raise RuntimeError("无法创建标签页")

        self.ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=30)
        self.call("Page.enable")
        self.call("Network.enable")
        return self

    def call(self, method, params=None, timeout=30):
        self._mid += 1
        mid = self._mid
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            try:
                msg = json.loads(self.ws.recv())
            except Exception:
                continue
            if msg.get("id") == mid:
                return msg
        return {}

    def set_cookies(self, cookies):
        for k, v in cookies.items():
            self.call("Network.setCookie", {
                "name": k, "value": str(v), "domain": ".chaoxing.com", "path": "/"})

    def goto(self, url):
        self.call("Page.navigate", {"url": url})

    def js(self, expr, timeout=30):
        r = self.call("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": True}, timeout=timeout)
        return ((r.get("result") or {}).get("result") or {}).get("value")

    def wait_js(self, expr, timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            if self.js(expr):
                return True
            time.sleep(0.6)
        return False

    def close(self):
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass
        try:
            if self.proc:
                self.proc.terminate()
        except Exception:
            pass


# ---------------- 主流程 ----------------

def submit_weekly_report(session, plan, week, exp_html, rep_html, sub_id=1, show=False, log=None,
                         allow_resubmit=False, groups=None):
    """
    提交某一周周报。返回 (status, message)
    status: success / duplicate / not_open / already / error
    """
    log = log or (lambda *a: None)
    apply_info = fetch_apply_info(session, plan["planId"], week, sub_id)
    if apply_info.get("_error"):
        return "error", "取表单信息失败：{}".format(apply_info["_error"])
    if apply_info.get("pre") == 1 and not allow_resubmit:
        return "already", "该周次已经提交过了"
    if not apply_info.get("url"):
        return "not_open", "第{}周批次还没开放提交".format(week)

    url, err = build_form_url(plan, apply_info, week, sub_id, groups=groups)
    if not url:
        return "error", err

    cookies = requests.utils.dict_from_cookiejar(session.cookies)
    return browser_submit(url, exp_html, rep_html, cookies, show=show, log=log)


def browser_submit(url, exp_html, rep_html, cookies, show=False, log=None):
    """打开表单地址，写入两段正文并点提交，返回 (status, message)"""
    log = log or (lambda *a: None)
    br = Browser(show=show)
    try:
        br.start()
        br.set_cookies(cookies)
        br.goto(url)
        if not br.wait_js("!!(window.UE && UE.instants && UE.instants['ueditorInstant0'] && "
                          "UE.instants['ueditorInstant1'])", timeout=40):
            return "error", "表单加载失败（正文编辑器没出现）"

        def _fill(exp, rep):
            return br.js("(function(){var a=UE.instants['ueditorInstant0'],b=UE.instants['ueditorInstant1'];"
                         "if(!a||!b) return 'no';a.setContent(%s);b.setContent(%s);"
                         "return a.getContentLength()+'/'+b.getContentLength();})()"
                         % (json.dumps(exp), json.dumps(rep)))

        def _lengths():
            v = br.js("(function(){var a=UE.instants['ueditorInstant0'],b=UE.instants['ueditorInstant1'];"
                      "if(!a||!b) return '';return a.getContentLength()+'/'+b.getContentLength();})()")
            try:
                la, lb = [int(x) for x in str(v or "").split("/")]
                return la, lb
            except Exception:
                return 0, 0

        filled = _fill(exp_html, rep_html)
        log("正文写入：{}".format(filled))

        # UEditor 的 setContent 是异步渲染，偶尔首填不生效，提交时被前端判
        # 「请填写 收获与感受」。这里按字数自检，缺谁补谁，最多补两次。
        la = lb = 0
        for attempt in range(3):
            time.sleep(0.6 if attempt == 0 else 1.0)
            la, lb = _lengths()
            if la > 0 and lb > 0:
                break
            if attempt < 2:
                log("正文自检 {} 字/{} 字，补写第 {} 次".format(la, lb, attempt + 1))
                _fill(exp_html, rep_html)
        if not (la > 0 and lb > 0):
            return "error", "正文没写进编辑器（收获与感受 {} 字 / 主要工作 {} 字），已中止提交".format(la, lb)

        clicked = br.js("(function(){var bs=[].slice.call(document.querySelectorAll('button'));"
                        "var t=bs.filter(function(b){return (b.innerText||'').trim()==='提交';});"
                        "if(!t.length) return 'nobtn';t[0].click();return 'clicked';})()")
        if clicked != "clicked":
            return "error", "没找到提交按钮"

        end = time.time() + 25
        text = ""
        while time.time() < end:
            text = br.js("document.body.innerText") or ""
            if "提交成功" in text:
                return "success", "提交成功"
            if "数据重复提交" in text:
                return "duplicate", "平台提示重复提交（该篇次已存在）"
            if "提示" in text and ("请填写" in text or "失败" in text or "有误" in text):
                m = re.search(r"提示\s*\n\s*(.+)", text)
                return "error", (m.group(1).strip() if m else "表单校验未通过")
            time.sleep(0.8)
        return "error", "等待提交结果超时"
    except Exception as e:
        return "error", "浏览器提交异常：{}".format(e)
    finally:
        br.close()
